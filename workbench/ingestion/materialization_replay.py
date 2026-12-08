"""Explicit cross-job import of known source-bound computations.

This is not Provider recovery: no ModelCall is created or marked received. Export
uses SELECTs only; import is an explicit, fenced write to a new building revision.
Raw provider responses may contain private reasoning that was deliberately not
persisted. We verify the saved replay hash and retain (not re-verify) the original
full response hash. Old prompts retain their own provenance after materialization.
"""
import copy
import json
import math
import os
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from workbench.domain.contracts import fingerprint
from workbench.domain.evidence import source_parts
from workbench.domain.knowledge import KnowledgeArtifact, Ontology, merge_entities
from workbench.ingestion.support import POLICY
from workbench.storage.schema import (
    BuildArtifact, Chunk, ContentBlock, ContentRevision, DocumentVersion,
    IndexRevision, Job, KnowledgeBase, ModelCall, RevisionChunk, RevisionDocument,
    RevisionKnowledge, OutboxEvent,
)

FORMAT = 'source-receipt-migration-v1'
MATERIALIZATION = 'isolated-paragraph-materialization-v1'


def model_semantic(config):
    return {k: v for k, v in config.items() if k not in {
        'timeout', 'batch_size', 'connect_retries', 'rate_limit_retries',
        'max_input_bytes', 'batch_tokens', 'tokenizer_path',
    }}


def _request(payload, config, model):
    from workbench.ingestion.specialized import PROMPT
    from workbench.ingestion.extraction_v2 import PROMPT as V2_PROMPT
    compact = config.get('protocol', 'legacy_v1') == 'compact_v2'
    prompt = V2_PROMPT if compact else PROMPT
    if config.get('prompt_hash') != fingerprint(prompt):
        raise ValueError('migration_extraction_protocol_unavailable')
    if compact:
        payload = {**payload, 'draft_schema': config['draft_schema'],
                   'repair_policy': {'attempts': config['local_repairs'],
                                     'prompt_hash': config['repair_prompt_hash']}}
    messages = [{'role': 'system', 'content': prompt},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
    body = {'model': model['model'], 'messages': messages,
            model.get('token_parameter', 'max_tokens'): model.get('max_output_tokens', 1200)}
    if model.get('temperature', 0.0) is not None:
        body['temperature'] = model.get('temperature', 0.0)
    if model.get('enable_thinking') is not None:
        body['enable_thinking'] = model['enable_thinking']
    if model.get('json_mode', 'json_object') == 'json_object':
        body['response_format'] = {'type': 'json_object'}
    else:
        body['messages'] = [{'role': 'system', 'content':
            'Return only a valid JSON object. Do not use Markdown fences or add explanations.'}, *messages]
    return body, payload


def _chunk_row(chunk):
    return {k: getattr(chunk, k) for k in ('id', 'document_version_id',
        'content_revision_id', 'ordinal', 'text', 'role', 'parent_id', 'retrieval_text', 'source_spans')}


def _sources(db, revision, chunk_id):
    if not db.get(RevisionChunk, (revision.id, chunk_id)):
        raise ValueError('migration_source_outside_revision')
    chunk = db.get(Chunk, chunk_id)
    source_parts(db, chunk)
    version = db.get(DocumentVersion, chunk.document_version_id)
    content = db.get(ContentRevision, chunk.content_revision_id)
    mapping = db.get(RevisionDocument, (revision.id, version.document_id))
    if (not mapping or mapping.document_version_id != version.id
            or mapping.content_revision_id != content.id or content.status != 'ready'):
        raise ValueError('migration_source_outside_revision')
    document = next((d for d in revision.manifest['documents'] if d['document_id'] == version.document_id), None)
    if (not document or version.sha256 != document['original_sha256']
            or content.content_hash != document['content_hash']):
        raise ValueError('migration_original_source_hash_mismatch')
    leaves = db.scalars(select(Chunk).where(Chunk.parent_id == chunk.id).order_by(Chunk.ordinal)).all() or [chunk]
    ids = set()
    for item in [chunk, *leaves]:
        if not db.get(RevisionChunk, (revision.id, item.id)):
            raise ValueError('migration_source_outside_revision')
        source_parts(db, item)
        ids.update(s['block_id'] for s in item.source_spans)
    blocks = [{k: getattr(b, k) for k in ('id', 'text', 'kind', 'heading_path', 'content_revision_id', 'document_version_id')}
              for b in db.scalars(select(ContentBlock).where(ContentBlock.id.in_(ids)).order_by(ContentBlock.id))]
    return {'kb_id': revision.kb_id, 'document_id': version.document_id,
            'original_sha256': version.sha256, 'content_hash': content.content_hash,
            'chunk': _chunk_row(chunk), 'leaves': [_chunk_row(c) for c in leaves], 'blocks': blocks}


def _objects(sources):
    chunk = SimpleNamespace(**sources['chunk'])
    leaves = [SimpleNamespace(**c) for c in sources['leaves']]
    blocks = {b['id']: SimpleNamespace(**b) for b in sources['blocks']}
    for item in [chunk, *leaves]:
        texts = []
        for span in item.source_spans:
            block = blocks.get(span['block_id'])
            if (not block or block.content_revision_id != item.content_revision_id
                    or block.document_version_id != item.document_version_id
                    or not 0 <= span['start'] < span['end'] <= len(block.text)):
                raise ValueError('migration_source_span_mismatch')
            texts.append(block.text[span['start']:span['end']])
        if not texts or '\n\n'.join(texts) != item.text:
            raise ValueError('migration_source_text_mismatch')
    return chunk, leaves, blocks


def _known_response(call):
    response = call.details.get('replay_response')
    if response is None:
        return None
    if fingerprint(response) != call.details.get('replay_hash'):
        raise ValueError('migration_response_hash_mismatch')
    return response


def export_receipts(database, source_revision, output=None):
    """Read-only export. Missing/unknown calls remain explicitly unavailable."""
    from workbench.ingestion.specialized import extraction_payload
    with database.session() as db:
        revision = db.get(IndexRevision, source_revision)
        if revision is None or revision.status not in {'ready', 'superseded'}:
            raise ValueError('migration_source_revision_not_ready')
        config = revision.manifest['config']
        if fingerprint(config) != revision.config_fingerprint:
            raise ValueError('migration_config_hash_mismatch')
        extraction = config['specialized']
        ontology = Ontology.model_validate(extraction['ontology'])
        if ontology.digest != extraction['ontology_hash']:
            raise ValueError('migration_ontology_hash_mismatch')
        model = config['chat']
        calls = list(db.scalars(select(ModelCall).join(IndexRevision, ModelCall.revision_id == IndexRevision.id)
            .where(IndexRevision.kb_id == revision.kb_id).order_by(ModelCall.created_at)))
        receipts, unavailable = [], []
        light = set(revision.manifest.get('index_policy', {}).get('light_ids', []))
        selected = sorted(set(revision.manifest['extraction_chunk_ids']) - light)
        for cid in selected:
            sources = _sources(db, revision, cid)
            chunk, _, blocks = _objects(sources)
            payload = extraction_payload(chunk, blocks, ontology, extraction)
            request, payload = _request(payload, extraction, model)
            purpose = 'specialized_extraction_v2' if extraction.get('protocol') == 'compact_v2' else 'specialized_extraction'
            matching = [c for c in calls if c.purpose == purpose and c.request_hash == fingerprint(request)
                        and c.config_fingerprint == fingerprint(model)]
            unknown = next((c for c in matching if c.status in {'started', 'response_unknown'}), None)
            call = next((c for c in reversed(matching) if c.status == 'received'), None)
            response = _known_response(call) if call else None
            if unknown or response is None:
                unavailable.append({'chunk_id': cid, 'reason': unknown.status if unknown else 'receipt_missing',
                                    'new_extraction_required': False, 'fallback': 'source_only',
                                    'sources': sources, 'sources_hash': fingerprint(sources)})
                continue
            origin = db.get(IndexRevision, call.revision_id)
            origin_config = origin.manifest['config']['specialized']
            origin_model = origin.manifest['config']['chat']
            origin_request, origin_payload = _request(
                extraction_payload(chunk, blocks, ontology, origin_config), origin_config, origin_model)
            if origin_request != request or fingerprint(origin_model) != call.config_fingerprint:
                raise ValueError('migration_origin_config_mismatch')
            receipts.append({'source_revision': call.revision_id, 'source_job_id': origin.job_id,
                'source_call_id': call.id, 'status': call.status, 'purpose': purpose,
                'request': request, 'request_hash': call.request_hash, 'payload': payload,
                'response': response, 'response_hash': call.details['replay_hash'],
                'original_response_hash': call.details.get('response_hash'),
                'model_config': model, 'model_hash': call.config_fingerprint,
                'model_semantic': model_semantic(model), 'extraction_config': origin_config,
                'extraction_config_hash': fingerprint(origin_config), 'sources': sources,
                'sources_hash': fingerprint(sources)})
        vectors, vector_unavailable = _export_vectors(db, revision, [c for c in calls if c.revision_id == revision.id])
        bundle = {'format': FORMAT, 'source_revision': revision.id, 'source_job_id': revision.job_id,
            'kb_id': revision.kb_id, 'config': config, 'config_hash': fingerprint(config),
            'documents': revision.manifest['documents'], 'selected_chunk_ids': selected,
            'receipts': receipts, 'unavailable': unavailable, 'vectors': vectors,
            'embedding_semantic': config.get('embedding_semantic', model_semantic(config['embedding'])),
            'inventory': {'source_documents': len(revision.manifest['documents']),
                'known_extraction_receipts': len(receipts), 'unavailable_extractions': len(unavailable),
                'reusable_embedding_inputs': len(vectors), 'unavailable_embedding_batches': vector_unavailable,
                'new_extraction_calls': 0, 'remaining_paid_work':
                    'Only unmatched embedding inputs; unavailable extraction receipts block import, never auto-extract.'}}
    bundle['bundle_hash'] = fingerprint(bundle)
    if output is not None:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Refuse accidental overwrite of an audit receipt.
        with path.open('x', encoding='utf-8') as stream:
            json.dump(bundle, stream, ensure_ascii=False, indent=2)
    return bundle


def materialize_receipt(receipt, validated_sources, target_policy):
    """Pure offline transformation: validates old input, emits only new bindings."""
    from workbench.ingestion.specialized import extraction_payload, materialize_isolated
    from workbench.ingestion.extraction_v2 import decode_isolated, ExtractionError
    if receipt.get('status') != 'received':
        raise ValueError('migration_receipt_unavailable')
    checks = [('request', 'request_hash'), ('response', 'response_hash'),
              ('model_config', 'model_hash'), ('extraction_config', 'extraction_config_hash'), ('sources', 'sources_hash')]
    if any(fingerprint(receipt[key]) != receipt[digest] for key, digest in checks):
        raise ValueError('migration_receipt_hash_mismatch')
    if fingerprint(validated_sources) != receipt['sources_hash']:
        raise ValueError('migration_source_hash_mismatch')
    if target_policy.get('support_policy') != POLICY:
        raise ValueError('migration_materialization_policy_unsupported')
    if (model_semantic(receipt['model_config']) != receipt['model_semantic']
            or target_policy['model_semantic'] != receipt['model_semantic']):
        raise ValueError('migration_model_semantic_mismatch')
    config = receipt['extraction_config']
    ontology = Ontology.model_validate(config['ontology'])
    if ontology.digest != config['ontology_hash']:
        raise ValueError('migration_ontology_hash_mismatch')
    chunk, leaves, blocks = _objects(validated_sources)
    payload = extraction_payload(chunk, blocks, ontology, config)
    request, payload = _request(payload, config, receipt['model_config'])
    if request != receipt['request'] or payload != receipt['payload']:
        raise ValueError('migration_input_hash_mismatch')
    try:
        choice = receipt['response']['choices'][0]
        raw = choice['message']['content']
        if choice.get('finish_reason') == 'length' or not isinstance(raw, str) or not raw.strip():
            raise ValueError()
    except (KeyError, IndexError, TypeError, ValueError):
        return _source_only(validated_sources, 'migration_response_unusable_source_only')
    try:
        draft = decode_isolated(raw, payload, ontology, config.get('protocol', 'legacy_v1'))
    except ExtractionError as exc:
        if exc.category == 'coverage_error':
            raise
        return _source_only(validated_sources, 'migration_' + exc.code + '_source_only')
    key = fingerprint([receipt['source_call_id'], receipt['request_hash'], receipt['response_hash'],
                       MATERIALIZATION, target_policy])
    return materialize_isolated(draft, chunk, leaves, blocks, validated_sources['document_id'], ontology, key)


def _verify_bundle(bundle, allow_source_only=False):
    if (bundle.get('format') != FORMAT or fingerprint({k: v for k, v in bundle.items() if k != 'bundle_hash'})
            != bundle.get('bundle_hash') or fingerprint(bundle['config']) != bundle['config_hash']):
        raise ValueError('migration_bundle_hash_mismatch')
    if any(row.get('reason') == 'response_unknown' for row in bundle['inventory']['unavailable_embedding_batches']):
        raise ValueError('migration_embedding_outcome_unknown')
    if bundle['unavailable'] and not allow_source_only:
        raise ValueError('migration_receipts_unavailable')
    if sorted(r['sources']['chunk']['id'] for r in [*bundle['receipts'], *bundle['unavailable']]) != bundle['selected_chunk_ids']:
        raise ValueError('migration_incomplete_receipt_coverage')


def _import(db, bundle, revision, allow_source_only=False):
    _verify_bundle(bundle, allow_source_only)
    config = revision.manifest['config']
    if config.get('build', {}).get('extraction') != 'unified':
        raise ValueError('migration_requires_unified_build')
    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == revision.kb_id).with_for_update())
    if (revision.status != 'building' or revision.id == bundle['source_revision']
            or revision.job_id == bundle['source_job_id'] or revision.kb_id != bundle['kb_id']
            or kb.generation != revision.source_generation):
        raise ValueError('migration_target_not_new_build')
    if fingerprint(config) != revision.config_fingerprint:
        raise ValueError('migration_target_config_hash_mismatch')
    if revision.manifest['documents'] != bundle['documents']:
        raise ValueError('migration_target_sources_changed')
    policy = {'support_policy': config['specialized'].get('support_policy'),
              'model_semantic': model_semantic(config['chat'])}
    if config['specialized']['ontology_hash'] != bundle['config']['specialized']['ontology_hash']:
        raise ValueError('migration_target_ontology_changed')
    embedding = config.get('embedding_semantic', model_semantic(config['embedding']))
    if embedding != bundle['embedding_semantic']:
        raise ValueError('migration_embedding_semantic_mismatch')
    artifacts = [materialize_receipt(r, _sources(db, revision, r['sources']['chunk']['id']), policy)
                 for r in bundle['receipts']]
    for unavailable in bundle['unavailable']:
        sources = _sources(db, revision, unavailable['sources']['chunk']['id'])
        if fingerprint(sources) != unavailable['sources_hash']:
            raise ValueError('migration_source_hash_mismatch')
        artifacts.append(_source_only(sources, 'migration_' + unavailable['reason'] + '_source_only'))
    artifact = _combine(artifacts)
    payload = {'artifact': artifact.model_dump(), 'bundle': bundle,
               'target_revision': revision.id, 'target_config_hash': revision.config_fingerprint,
               'materialization_policy': MATERIALIZATION, 'allow_source_only': allow_source_only}
    key = fingerprint(payload)
    previous = db.get(BuildArtifact, (revision.kb_id, key))
    if previous is not None and (previous.kind != 'materialization_import' or previous.payload_hash != fingerprint(previous.payload)):
        raise ValueError('migration_stored_import_hash_mismatch')
    if previous is None:
        db.add(BuildArtifact(kb_id=revision.kb_id, cache_key=key, kind='materialization_import',
                             payload=payload, payload_hash=fingerprint(payload)))
    revision.manifest = {**revision.manifest, 'materialization_import': {
        'cache_key': key, 'payload_hash': fingerprint(payload), 'source_revision': bundle['source_revision'],
        'source_job_id': bundle['source_job_id'], 'source_call_ids': [r['source_call_id'] for r in bundle['receipts']],
        'source_extraction_config_hash': fingerprint(bundle['config']['specialized']),
        'materialization_policy': MATERIALIZATION, 'selected_chunk_ids': bundle['selected_chunk_ids'],
        'inventory': bundle['inventory']}}
    return artifact, [key]


def import_receipts(database, bundle, target_revision, guard=None, *, allow_source_only=False):
    """Import into an existing unpublished revision; transaction rolls back on any mismatch."""
    if guard:
        guard()
    with database.transaction() as db:
        revision = db.scalar(select(IndexRevision).where(IndexRevision.id == target_revision).with_for_update())
        return _import(db, bundle, revision, allow_source_only)


def load_import(database, revision_id, kb_id, chunks=None):
    """Validate the imported artifact and current sources again before build consumes it."""
    with database.session() as db:
        revision = db.get(IndexRevision, revision_id)
        metadata = revision.manifest.get('materialization_import')
        if not metadata:
            return None
        if revision.kb_id != kb_id:
            raise ValueError('migration_scope_mismatch')
        row = db.get(BuildArtifact, (kb_id, metadata['cache_key']))
        if (not row or row.kind != 'materialization_import' or row.payload_hash != metadata['payload_hash']
                or fingerprint(row.payload) != row.payload_hash):
            raise ValueError('migration_stored_import_hash_mismatch')
        payload = row.payload
        if payload['target_revision'] != revision_id or payload['target_config_hash'] != fingerprint(revision.manifest['config']):
            raise ValueError('migration_target_config_changed')
        bundle = payload['bundle']
        _verify_bundle(bundle, payload.get('allow_source_only', False))
        if chunks is not None and sorted(c['id'] for c in chunks) != bundle['selected_chunk_ids']:
            raise ValueError('migration_selection_changed')
        for receipt in [*bundle['receipts'], *bundle['unavailable']]:
            if fingerprint(_sources(db, revision, receipt['sources']['chunk']['id'])) != receipt['sources_hash']:
                raise ValueError('migration_source_hash_mismatch')
        return KnowledgeArtifact.model_validate(payload['artifact']), [metadata['cache_key']], bundle


def queue_materialization(database, kb_id, actor_id, bundle, config, *, allow_source_only=False):
    """Atomically create a queued build and import it before any worker can claim it.

    Uses the caller's already-resolved effective build config, never environment
    configuration services. Does not dispatch or publish; the normal worker does.
    """
    from workbench.domain.scope import membership
    from workbench.ingestion.publication import snapshot
    with database.transaction() as db:
        kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update())
        membership(db, actor_id, kb_id, write=True)
        kind = 'index_' + fingerprint([bundle['bundle_hash'], config, kb.generation, allow_source_only])[:12]
        previous = db.scalar(select(Job).where(Job.kb_id == kb_id, Job.kind == kind))
        if previous:
            revision = db.scalar(select(IndexRevision).where(IndexRevision.job_id == previous.id).order_by(IndexRevision.created_at.desc()))
            if not revision or not revision.manifest.get('materialization_import'):
                raise ValueError('migration_existing_job_incomplete')
            return {'job_id': previous.id, 'revision_id': revision.id,
                    'source_revision': bundle['source_revision'], 'inventory': bundle['inventory']}
        if db.scalar(select(Job.id).where(Job.kb_id == kb_id, Job.status.in_(['queued', 'running']))):
            raise ValueError('migration_build_already_pending')
        job = Job(id=uuid4().hex, kb_id=kb_id,
                  document_version_id=bundle['documents'][0]['document_version_id'],
                  kind=kind, status='queued')
        db.add(job); db.flush()
        revision = snapshot(db, kb, actor_id, job.id, config)
        _import(db, bundle, revision, allow_source_only)
        db.add(OutboxEvent(job_id=job.id))
        return {'job_id': job.id, 'revision_id': revision.id,
                'source_revision': bundle['source_revision'], 'inventory': bundle['inventory']}


def _source_only(sources, code):
    from workbench.ingestion.specialized import Extraction, DraftProposition, materialize
    chunk, leaves, blocks = _objects(sources)
    quotes = [blocks[s['block_id']].text[s['start']:s['end']] for s in chunk.source_spans]
    draft = Extraction(propositions=[DraftProposition(text='\n\n'.join(quotes[i:i+20]),
            quotes=quotes[i:i+20], entities=[]) for i in range(0, len(quotes), 20)])
    artifact = materialize(draft, chunk, leaves, blocks, sources['document_id'], Ontology(),
                           fingerprint([MATERIALIZATION, sources, code]))
    return artifact.model_copy(update={'quality': {'status': 'degraded', 'fallback_chunks': [chunk.id],
                                    'errors': [{'chunk_id': chunk.id, 'code': code}]}})


def _export_vectors(db, revision, calls):
    """Recover exact input→vector mappings from known embedding batch receipts."""
    from workbench.retrieval.knowledge_index import rows_for
    model = revision.manifest['config']['embedding']
    if model.get('batch_tokens'):
        return [], [{'reason': 'token_batched_input_order_requires_explicit_export'}]
    ids = revision.manifest.get('retrieval_chunk_ids', revision.manifest['chunk_ids'])
    chunks = db.scalars(select(Chunk).where(Chunk.id.in_(ids)).order_by(Chunk.id)).all()
    inputs = [[c.retrieval_text for c in chunks]]
    knowledge = db.get(RevisionKnowledge, revision.id)
    if knowledge:
        if (fingerprint(knowledge.payload) != knowledge.payload_hash
                or knowledge.payload_hash != revision.manifest.get('knowledge_hash')):
            raise ValueError('migration_knowledge_hash_mismatch')
        inputs.append([r['text'] for r in rows_for(KnowledgeArtifact.model_validate(knowledge.payload))])
    vectors, unavailable = {}, []
    for texts in inputs:
        # Cached builds may have only partial requests; never guess their inputs.
        if revision.manifest['config'].get('build', {}).get('cache'):
            texts = list(dict.fromkeys(texts))
        size = model.get('batch_size', 16)
        for start in range(0, len(texts), size):
            batch = texts[start:start+size]
            request = {'model': model['model'], 'input': batch, 'encoding_format': 'float'}
            if model.get('send_dimensions'):
                request['dimensions'] = model['dimensions']
            matches = [c for c in calls if c.purpose == 'embedding' and c.request_hash == fingerprint(request)
                       and c.config_fingerprint == fingerprint(model)]
            if any(c.status in {'started', 'response_unknown'} for c in matches):
                unavailable.append({'request_hash': fingerprint(request), 'reason': 'response_unknown'})
                continue
            call = next((c for c in reversed(matches) if c.status == 'received'), None)
            response = _known_response(call) if call else None
            if response is None:
                unavailable.append({'request_hash': fingerprint(request), 'reason': 'receipt_missing'})
                continue
            rows = response.get('data', [])
            if (not isinstance(rows, list) or any(not isinstance(r, dict) or type(r.get('index')) is not int for r in rows)
                    or sorted(r['index'] for r in rows) != list(range(len(batch)))):
                raise ValueError('migration_embedding_batch_mismatch')
            for row in rows:
                vector = row.get('embedding')
                _validate_vector(vector, model['dimensions'])
                text = batch[row['index']]
                entry = {'text': text, 'vector': vector, 'source_call_id': call.id,
                         'request_hash': call.request_hash, 'response_hash': call.details['replay_hash']}
                # First verified receipt wins for nondeterministic unversioned endpoints.
                vectors.setdefault(text, entry)
    return list(vectors.values()), unavailable


def _validate_vector(vector, dimensions):
    if (not isinstance(vector, list) or len(vector) != dimensions or not any(vector)
            or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in vector)):
        raise ValueError('migration_invalid_embedding')


class ReplayedEmbeddings:
    """Explicit migration-only exact-text reuse; delegate only unseen inputs."""
    def __init__(self, delegate, bundle):
        if any(row.get('reason') == 'response_unknown' for row in bundle.get('inventory', {}).get('unavailable_embedding_batches', [])):
            raise ValueError('migration_embedding_outcome_unknown')
        self.delegate = delegate
        self.config = delegate.config
        if self.config.semantic() != bundle['embedding_semantic']:
            raise ValueError('migration_embedding_semantic_mismatch')
        self.saved = {}
        self.counts = Counter()
        for row in bundle['vectors']:
            _validate_vector(row['vector'], self.config.dimensions)
            self.saved[row['text']] = row['vector']

    def embed(self, texts):
        missing = list(dict.fromkeys(t for t in texts if t not in self.saved))
        self.counts['migration_hits'] += sum(t in self.saved for t in texts)
        self.counts['migration_missing_inputs'] += len(missing)
        if missing:
            if int(os.environ.get('WORKBENCH_BUILD_MAX_MODEL_CALLS', '0')) <= 0:
                raise ValueError('migration_embedding_budget_required')
            values = self.delegate.embed(missing)
            for text, vector in zip(missing, values, strict=True):
                self.saved[text] = vector
        return [self.saved[t] for t in texts]

    def __getattr__(self, name):
        return getattr(self.delegate, name)


def replay_embeddings(database, revision_id, delegate):
    with database.session() as db:
        revision = db.get(IndexRevision, revision_id)
        kb_id = revision.kb_id
    imported = load_import(database, revision_id, kb_id)
    return ReplayedEmbeddings(delegate, imported[2]) if imported else delegate


def preview_materialization(bundle, target_config, *, allow_source_only=False):
    """Offline artifact and exact-input cost inventory; no SQL, Provider, or writes.

    HTTP estimate excludes retries, which remain subject to the explicit build
    attempt cap. Full-source previews are exact; tiered selection reports that
    light retrieval inputs are absent instead of undercounting them as zero.
    """
    from workbench.retrieval.knowledge_index import rows_for
    _verify_bundle(bundle, allow_source_only)
    if target_config.get('build', {}).get('extraction') != 'unified':
        raise ValueError('migration_requires_unified_build')
    policy = {'support_policy': target_config['specialized'].get('support_policy'),
              'model_semantic': model_semantic(target_config['chat'])}
    if (target_config['specialized']['ontology_hash'] != bundle['config']['specialized']['ontology_hash']
            or target_config.get('embedding_semantic', model_semantic(target_config['embedding'])) != bundle['embedding_semantic']):
        raise ValueError('migration_target_semantic_mismatch')
    artifacts = [materialize_receipt(r, r['sources'], policy) for r in bundle['receipts']]
    for unavailable in bundle['unavailable']:
        if fingerprint(unavailable['sources']) != unavailable['sources_hash']:
            raise ValueError('migration_source_hash_mismatch')
        artifacts.append(_source_only(unavailable['sources'], 'migration_' + unavailable['reason'] + '_source_only'))
    artifact = _combine(artifacts)
    leaves = {c['id']: c for r in [*bundle['receipts'], *bundle['unavailable']] for c in r['sources']['leaves']}
    chunk_texts = list(dict.fromkeys(c['retrieval_text'] for c in leaves.values()))
    knowledge_texts = list(dict.fromkeys(r['text'] for r in rows_for(artifact)))
    saved = {v['text'] for v in bundle['vectors']}
    first_missing = set(chunk_texts) - saved
    second_missing = set(knowledge_texts) - saved - set(chunk_texts)
    requested = set(chunk_texts) | set(knowledge_texts)
    new = first_missing | second_missing
    size = target_config['embedding'].get('batch_size', 16)
    complete = bundle['config']['specialized'].get('policy') == 'full'
    estimate = (math.ceil(len(first_missing) / size) + math.ceil(len(second_missing) / size)
                if complete and not target_config['embedding'].get('batch_tokens') else None)
    return artifact, {
        'materialization_policy': MATERIALIZATION,
        'old_extraction_protocols': sorted({r['extraction_config_hash'] for r in bundle['receipts']}),
        'source_only_chunks': sum(not a.entities and not a.facts and not a.relations for a in artifacts),
        'degraded_chunks': len(artifact.quality.get('fallback_chunks', [])),
        'propositions': len(artifact.propositions), 'facts': len(artifact.facts), 'relations': len(artifact.relations),
        'reusable_unique_inputs': len(requested & saved), 'new_unique_embedding_inputs': len(new),
        'new_embedding_input_hashes': sorted(fingerprint(t) for t in new),
        'new_extraction_calls': 0, 'minimum_embedding_http_calls': estimate,
        'retrieval_input_coverage_complete': complete,
    }


def _combine(artifacts):
    return KnowledgeArtifact(entities=merge_entities(e for a in artifacts for e in a.entities),
        propositions=[p for a in artifacts for p in a.propositions], facts=[f for a in artifacts for f in a.facts],
        relations=[r for a in artifacts for r in a.relations],
        quality={'status': 'degraded', 'total_chunks': len(artifacts),
                 'fallback_chunks': [c for a in artifacts for c in a.quality.get('fallback_chunks', [])],
                 'errors': [e for a in artifacts for e in a.quality.get('errors', [])]}
                 if any(a.quality for a in artifacts) else {})
