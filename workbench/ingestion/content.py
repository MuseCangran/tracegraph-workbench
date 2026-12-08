"""Append-only normalized content; retrying a parse never destroys old references."""

from sqlalchemy import select

from workbench.domain.contracts import fingerprint
from workbench.ingestion.chunking import ChunkingConfig, build_chunk_families
from workbench.ingestion.documents import parser_version
from workbench.ingestion.text import build_chunks
from workbench.storage.schema import (
    Chunk,
    ChunkBlockLink,
    ContentBlock,
    ContentRevision,
    uid,
)


def persist_content(db, version, blocks, limit=None):
    from workbench.domain.media import ParsedDocument
    parsed = blocks if isinstance(blocks, ParsedDocument) else None
    blocks = parsed.blocks if parsed else blocks
    chunking = ChunkingConfig.from_env() if limit is None else None
    config = {
        "parser": parser_version(version.media_type),
        **(
            chunking.public()
            if chunking
            else {"chunker": "structure-spans-v3", "limit": limit}
        ),
    }
    if parsed:
        config["media_parser"] = parsed.parser_fingerprint
        config["parse_status"] = parsed.status
    key = fingerprint(config)
    existing = db.scalar(
        select(ContentRevision).where(
            ContentRevision.document_version_id == version.id,
            ContentRevision.config_fingerprint == key,
        )
    )
    if existing:
        if existing.status != "ready" and not (parsed and existing.status == "partial"):
            raise ValueError("Content revision is no longer readable")
        version.content_revision_id = existing.id
        return existing
    if chunking:
        families = build_chunk_families(blocks, chunking)
        drafts = []
        for family in families:
            parent_id = uid() if len(family.children) > 1 else None
            if parent_id:
                drafts.append((family.parent, "parent", parent_id, None))
            drafts.extend(
                (child, "leaf", uid(), parent_id) for child in family.children
            )
    else:
        drafts = [(draft, "leaf", uid(), None) for draft in build_chunks(blocks, limit)]
    revision = ContentRevision(
        id=uid(),
        status="partial" if parsed and parsed.status != "complete" else "ready",
        document_version_id=version.id,
        config_fingerprint=key,
        parser_config=config,
        content_hash=fingerprint([
            {
                "text": b.text,
                "lines": [b.line_start, b.line_end],
                "locator": b.source_locator,
                "method": b.extraction_method,
            }
            for b in blocks
        ]),
    )
    db.add(revision)
    db.flush()
    if parsed:
        blocks = persist_media(db, version, revision, parsed)
    ids = []
    for ordinal, block in enumerate(blocks):
        block_id = uid()
        ids.append(block_id)
        db.add(
            ContentBlock(
                id=block_id,
                document_version_id=version.id,
                content_revision_id=revision.id,
                ordinal=ordinal,
                kind=block.kind,
                text=block.text,
                heading_path=block.heading_path,
                locator=block.source_locator
                or {"line_start": block.line_start, "line_end": block.line_end},
                extraction_method=block.extraction_method,
                quality_status=block.quality_status
                or (
                    "structure_unverified"
                    if block.kind == "table"
                    else "image_unresolved"
                    if "![" in block.text
                    else "unclosed_fence"
                    if block.kind == "code"
                    and not block.text.rstrip().endswith(("```", "~~~"))
                    else "parsed"
                ),
            )
        )
    db.flush()
    leaf_ordinal = parent_ordinal = 0
    for draft, role, chunk_id, parent_id in drafts:
        if role == "parent":
            parent_ordinal -= 1
            ordinal = parent_ordinal
        else:
            ordinal = leaf_ordinal
            leaf_ordinal += 1
        spans = [
            {"block_id": ids[i], "start": start, "end": end}
            for i, start, end in draft.spans
        ]
        chunk = Chunk(
            id=chunk_id,
            role=role,
            parent_id=parent_id,
            document_version_id=version.id,
            content_revision_id=revision.id,
            ordinal=ordinal,
            text=draft.text,
            retrieval_text=draft.retrieval_text,
            source_spans=spans,
        )
        db.add(chunk)
        db.flush()
        db.add_all(
            ChunkBlockLink(chunk_id=chunk.id, block_id=bid)
            for bid in sorted({s["block_id"] for s in spans})
        )
    version.content_revision_id = revision.id
    return revision


def rechunk_knowledge_base(database, settings, kb_id):
    """Admin-only offline reparse: append content revisions, retain published sources."""
    import hashlib

    from workbench.ingestion.documents import parse_document
    from workbench.storage.schema import (
        Document,
        DocumentVersion,
        Job,
        KnowledgeBase,
        RevisionDocument,
    )

    changed = 0
    needs_build = False
    with database.transaction() as db:
        kb = db.scalar(
            select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update()
        )
        if not kb:
            raise ValueError("knowledge_base_not_found")
        if db.scalar(
            select(Job.id)
            .where(Job.kb_id == kb_id, Job.status.in_(["queued", "running"]))
            .limit(1)
        ):
            raise ValueError("knowledge_base_has_pending_jobs")
        documents = db.scalars(
            select(Document)
            .where(Document.kb_id == kb_id, Document.deleted_at.is_(None))
            .order_by(Document.id)
        ).all()
        for document in documents:
            version = db.scalar(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == document.id)
                .order_by(DocumentVersion.number.desc())
                .limit(1)
            )
            if not version or version.status != "parsed":
                raise ValueError("latest_document_not_parsed")
            path = (settings.asset_root / version.asset_path).resolve()
            if not path.is_relative_to(settings.asset_root.resolve()):
                raise ValueError("invalid_asset_path")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != version.sha256:
                raise ValueError("original_hash_mismatch")
            previous = version.content_revision_id
            from workbench.ingestion.media_parser import ParseConfig, ParseContext, parse_media
            from workbench.ingestion.office import OFFICE_TYPES, parse_office
            if version.media_type in OFFICE_TYPES or version.media_type == 'application/pdf' or version.media_type.startswith('image/'):
                context=ParseContext(document_version_id=version.id,kb_id=kb_id,config=ParseConfig.from_env())
                parsed=(parse_office(data,version.media_type,context) if version.media_type in OFFICE_TYPES else parse_media(data,version.media_type,context))
                if parsed.status!='complete':
                    raise ValueError('media_rechunk_requires_complete_parse')
                db.info['asset_root']=settings.asset_root
                persist_content(db,version,parsed)
            else:
                persist_content(db, version, parse_document(data, version.media_type))
            if version.content_revision_id != previous:
                changed += 1
                version.parser_version = parser_version(version.media_type)
            mapping = (
                db.get(RevisionDocument, (kb.active_index_revision_id, document.id))
                if kb.active_index_revision_id
                else None
            )
            needs_build = (
                needs_build
                or not mapping
                or mapping.content_revision_id != version.content_revision_id
            )
        if changed:
            kb.generation += 1
    return {
        "documents": len(documents),
        "rechunked": changed,
        "model_calls": 0,
        "index_rebuild_required": needs_build,
    }


def persist_media(db, version, revision, parsed):
    """Rebind parsed/cache-local identities to this version inside its transaction."""
    from dataclasses import replace
    from workbench.domain.media import KnowledgeAssetScope
    from workbench.media.store import put_asset
    from workbench.storage.schema import KnowledgeBase, MediaObservation, TableRecord
    kb=db.get(KnowledgeBase,version.kb_id)
    scope=KnowledgeAssetScope(user_id=kb.created_by,kb_id=kb.id,permission_epoch=kb.permission_epoch)
    mapping={};table_mapping={}
    for asset in parsed.assets:
        ref=put_asset(db,scope,parsed.asset_data[asset.asset_id],{
            'document_version_id':version.id,'content_revision_id':revision.id,
            'media_type':asset.media_type,'width':asset.width,'height':asset.height,
            'locator':asset.locator.model_dump(mode='json'),'parser_fingerprint':asset.parser_fingerprint,
            'parent_asset_id':mapping.get(asset.parent_asset_id),'parent_transform':asset.parent_transform})
        mapping[asset.asset_id]=ref.asset_id
    for observation in parsed.observations:
        identifier=uid()
        value=observation.model_copy(update={'observation_id':identifier,'asset_id':mapping[observation.asset_id]})
        db.add(MediaObservation(id=identifier,asset_id=value.asset_id,payload=value.model_dump(mode='json')))
    for table in parsed.tables:
        identifier=uid();table_mapping[table.table_id]=identifier
        value=table.model_copy(update={'table_id':identifier,'document_version_id':version.id,'content_revision_id':revision.id})
        db.add(TableRecord(id=identifier,document_version_id=version.id,content_revision_id=revision.id,payload=value.model_dump(mode='json')))
    blocks=[]
    for block in parsed.blocks:
        locator=dict(block.source_locator or {})
        if locator.get('asset_id'): locator['asset_id']=mapping[locator['asset_id']]
        if locator.get('table_id'): locator['table_id']=table_mapping[locator['table_id']]
        blocks.append(replace(block,source_locator=locator))
    return blocks
