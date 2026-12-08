"""Exact-file parser reuse; every upload still gets fresh source identities."""
import hashlib
from dataclasses import asdict
import base64
from sqlalchemy import select
from workbench.domain.contracts import fingerprint
from workbench.ingestion.documents import parse_document, parser_version
from workbench.ingestion.text import Block, parse_text
from workbench.storage.schema import BuildArtifact, DocumentVersion, Job, KnowledgeBase


def parse(database, job_id, token, path, media_type, enabled=False):
    from workbench.domain.media import ParsedDocument
    from workbench.ingestion.media_parser import ParseConfig, ParseContext, parse_media
    from workbench.ingestion.office import OFFICE_TYPES, parse_office
    from workbench.models.providers import Provider, ProviderConfig, ModelError
    media_mode = media_type == 'application/pdf' or media_type in OFFICE_TYPES or media_type.startswith('image/')
    config = ParseConfig.from_env()
    provider = None
    def guard():
        with database.transaction() as db:
            current=db.get(Job,job_id)
            if not current or current.lease_token!=token or current.status!='running' or current.cancel_requested:
                raise ModelError('ingestion_not_active')
        return config.timeout_seconds
    guard()
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    with database.transaction() as db:
        job = db.get(Job, job_id)
        version = db.get(DocumentVersion, job.document_version_id)
        if digest != version.sha256:
            raise ValueError("original_hash_mismatch")
        kb_id = job.kb_id
        generation = db.get(KnowledgeBase, kb_id).generation
        if media_mode and config.vision_enabled:
            provider=Provider(ProviderConfig.from_env('vision'),database,ingestion_job_id=job_id,ingestion_token=token,guard=guard)
        context=ParseContext(document_version_id=version.id,kb_id=kb_id,ingestion_job_id=job_id,lease_token=token,
            config=config,provider=provider,guard=guard)
        key = fingerprint(["parse-v2" if media_mode else "parse-v1", kb_id, digest, media_type,
                           context.fingerprint if media_mode else parser_version(media_type)])
        row = db.get(BuildArtifact, (kb_id, key)) if enabled else None
        if row:
            if row.kind != "parse" or fingerprint(row.payload) != row.payload_hash:
                raise ValueError("parse_cache_hash_mismatch")
            if media_mode:
                parsed=ParsedDocument.model_validate(row.payload['parsed'])
                return parsed.model_copy(update={'asset_data':{k:base64.b64decode(v) for k,v in row.payload['asset_data'].items()}}),True
            return [Block(**b) for b in row.payload["blocks"]], True
    try:
        blocks = (parse_office(data,media_type,context) if media_type in OFFICE_TYPES else parse_media(data,media_type,context)) if media_mode else (
            parse_text(data,markdown=media_type=='text/markdown') if media_type in {'text/plain','text/markdown'} else parse_document(data,media_type))
    finally:
        if provider: provider.close()
    guard()
    if enabled and (not media_mode or blocks.status == "complete"):
        payload = ({'parsed':blocks.model_dump(mode='json'),
                    'asset_data':{k:base64.b64encode(v).decode() for k,v in blocks.asset_data.items()}}
                   if media_mode else {"blocks": [asdict(b) for b in blocks]})
        with database.transaction() as db:
            kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update())
            job = db.get(Job, job_id, populate_existing=True)
            if (job.lease_token != token or job.status != "running" or job.cancel_requested
                    or kb.generation != generation):
                raise ValueError("parse_cache_writer_fenced")
            if not db.get(BuildArtifact, (kb_id, key)):
                db.add(BuildArtifact(kb_id=kb_id, cache_key=key, kind="parse", payload=payload,
                                     payload_hash=fingerprint(payload)))
    return blocks, False
