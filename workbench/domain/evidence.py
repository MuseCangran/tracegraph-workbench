"""Hydrate candidate IDs from SQL, never trust text returned by an index."""

from workbench.domain.contracts import Evidence, SourceSpan
from workbench.domain.scope import ScopeError, check_scope
from workbench.storage.schema import (
    Chunk,
    ContentBlock,
    ContentRevision,
    Document,
    DocumentVersion,
    RevisionChunk,
    RevisionDocument,
)


def source_parts(db, chunk):
    spans, excerpts = [], []
    for span in chunk.source_spans:
        block = db.get(ContentBlock, span["block_id"])
        a, b = span["start"], span["end"]
        if (
            not block
            or block.content_revision_id != chunk.content_revision_id
            or not 0 <= a < b <= len(block.text)
        ):
            raise ScopeError("source_unavailable")
        text = block.text[a:b]
        locator = dict(block.locator)
        if locator.get("line_start") is not None:
            locator["line_start"] += block.text[:a].count("\n")
            locator["line_end"] = locator["line_start"] + text.rstrip("\n").count("\n")
        spans.append(
            SourceSpan(
                block_id=block.id,
                start=a,
                end=b,
                locator=locator,
                kind=block.kind,
                extraction_method=block.extraction_method,
            )
        )
        excerpts.append(text)
    if not excerpts or "\n\n".join(excerpts) != chunk.text:
        raise ScopeError("source_unavailable")
    return spans, "\n\n".join(excerpts)


def hydrate(db, scope, chunk_id, kb_id, channels, paths=None):
    check_scope(db, scope)
    rid = scope.revisions.get(kb_id)
    if not rid or not db.get(RevisionChunk, (rid, chunk_id)):
        raise ScopeError("source_outside_scope")
    chunk = db.get(Chunk, chunk_id)
    if not chunk:
        raise ScopeError("source_unavailable")
    if scope.document_ids and chunk_id not in scope.allowed_chunk_ids:
        raise ScopeError("source_outside_scope")
    version = db.get(DocumentVersion, chunk.document_version_id)
    document = db.get(Document, version.document_id)
    mapping = db.get(RevisionDocument, (rid, document.id))
    content = db.get(ContentRevision, chunk.content_revision_id)
    if (
        document.deleted_at
        or document.kb_id != kb_id
        or not mapping
        or mapping.document_version_id != version.id
        or mapping.content_revision_id != chunk.content_revision_id
        or not content
        or content.status != "ready"
    ):
        raise ScopeError("source_unavailable")
    spans, excerpt = source_parts(db, chunk)
    assets, observations = media_references(db, scope, kb_id, spans)
    from workbench.storage.schema import MediaObservation
    observation_values=[db.get(MediaObservation,oid).payload for oid in observations]
    from workbench.domain.source_identity import bound_metadata
    return Evidence(
        source_metadata=bound_metadata(scope, document, version),
        observations=observation_values,
        evidence_id="E" + chunk.id,
        asset_refs=assets,
        observation_refs=observations,
        kb_id=kb_id,
        index_revision=rid,
        document_id=document.id,
        document_version_id=version.id,
        content_revision_id=chunk.content_revision_id,
        document_name=document.name,
        document_sha256=version.sha256,
        chunk_id=chunk.id,
        excerpt=excerpt,
        spans=spans,
        retrieval_text=chunk.retrieval_text,
        retrieved_by=sorted(set(channels)),
        graph_paths=paths or [],
    )


def media_references(db, scope, kb_id, spans):
    """Only explicit block→asset links; never attach an entire page by proximity."""
    from sqlalchemy import select
    from workbench.domain.media import KnowledgeAssetScope
    from workbench.media.store import get_asset
    from workbench.storage.schema import MediaObservation
    asset_ids=sorted({span.locator["asset_id"] for span in spans if span.locator.get("asset_id")})
    if not asset_ids:
        return [], []
    media_scope=KnowledgeAssetScope(user_id=scope.user_id,kb_id=kb_id,
        revision_id=scope.revisions.get(kb_id),permission_epoch=scope.permission_epochs[kb_id])
    for asset_id in asset_ids:
        get_asset(db,media_scope,asset_id)
    observations=list(db.scalars(select(MediaObservation.id).where(
        MediaObservation.asset_id.in_(asset_ids),MediaObservation.run_id.is_(None)).order_by(MediaObservation.id)))
    return asset_ids,observations


def resolve_run_source(db, scope, payload):
    """Reauthorize saved multimodal sources without promoting observations to text."""
    from workbench.agent.media_tools import asset_scope, load_table
    from workbench.media.store import get_asset, read_asset_bytes
    check_scope(db, scope)
    kind = payload.get('source_kind', 'text')
    if kind == 'text':
        current = hydrate(db, scope, payload['chunk_id'], payload['kb_id'], payload['retrieved_by'], payload['graph_paths'])
        if current.excerpt != payload['excerpt'] or current.source_metadata != payload.get('source_metadata', {}):
            raise ScopeError('source_unavailable')
        return current.model_dump()
    if kind == 'image':
        if not payload.get('asset_refs'): raise ScopeError('source_unavailable')
        for asset_id in payload['asset_refs']:
            scoped = asset_scope(db, scope, asset_id)
            ref = get_asset(db, scoped, asset_id)
            read_asset_bytes(db, scoped, asset_id)
            if ref.document_version_id != payload.get('document_version_id') or ref.content_revision_id != payload.get('content_revision_id'):
                raise ScopeError('source_unavailable')
        return payload
    if kind == 'table':
        result = payload['table_result']
        table, identity = load_table(db, scope, result['table_id'])
        if any(payload.get(k) != v for k,v in identity.items()): raise ScopeError('source_unavailable')
        cells = {c.address:c.model_dump() for c in table.cells}
        if any(cells.get(c['address']) != c for c in result['cells']+result.get('filter_cells', [])):
            raise ScopeError('source_unavailable')
        return payload
    raise ScopeError('source_unavailable')
