"""Immutable full-KB builds. SQL CAS is the publication boundary, never file writes."""

import os
from contextlib import ExitStack
from pathlib import Path

from sqlalchemy import select

from workbench.domain.contracts import fingerprint
from workbench.domain.scope import ScopeError
from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.retrieval.lance import FTS_CONFIG, LanceStore
from workbench.security import membership
from workbench.ingestion.build_options import options
from workbench.ingestion.metrics import stage
from workbench.storage.schema import (
    Chunk,
    ContentRevision,
    Document,
    DocumentVersion,
    IndexRevision,
    Job,
    KnowledgeBase,
    OutboxEvent,
    RevisionChunk,
    RevisionDocument,
    uid,
    utcnow,
)


def index_root():
    return Path(
        os.getenv("WORKBENCH_INDEX_ROOT", "workbench-data/enterprise/indexes")
    ).resolve()


def generic_graph_or_degraded(chunks, provider, guard, *, reports, allow_degraded):
    """Optional legacy graph quality must not invalidate usable Specialized data."""
    import json
    from pydantic import ValidationError
    from workbench.ingestion.graph_adapter import extract_graph
    from workbench.ingestion.extraction_v2 import annotate
    try:
        return extract_graph(chunks,provider,guard=guard,reports=reports)
    except (ModelError,ValidationError,json.JSONDecodeError) as exc:
        code=getattr(exc,'code','community_report_schema_invalid')
        known={'graph_output_incomplete','graph_output_unparseable','graph_empty_entity',
               'graph_relationship_missing_entity','community_report_invalid','chat_output_truncated',
               'chat_empty_output','chat_invalid_response','model_invalid_json','community_report_schema_invalid'}
        if not allow_degraded or code not in known:
            raise
        quality={'status':'degraded','errors':[{'scope':'generic_graph','code':code}]}
        annotate(provider,status='generic_graph_unavailable',errors=quality['errors'],effective_items=0)
        return {'entities':[],'relations':[],'communities':[],'status':'empty',
                'adapter':'unavailable-model-quality','quality':quality}


def build_config():
    extraction, embedding = (
        ProviderConfig.from_env("extraction"),
        ProviderConfig.from_env("embedding"),
    )
    extraction.validate_ready()
    embedding.validate_ready()
    specialized = {}
    if os.getenv("WORKBENCH_SPECIALIZED", "false").lower() == "true":
        from workbench.ingestion.specialized import configuration
        specialized = {"specialized": configuration()}
    build_options = options()
    return {
        **specialized,
        "build": build_options,
        # Retain the legacy manifest key; its value pins the extraction model.
        "chat": extraction.public(),
        "embedding": embedding.public(),
        "embedding_semantic": embedding.semantic(),
        "fts": FTS_CONFIG,
        "graph_adapter": "specialized-only-v1" if build_options["extraction"] == "unified" else "microsoft-graphrag-3.3.0-v1",
    }


def snapshot(db, kb, actor_id, job_id, config):
    documents = db.scalars(
        select(Document)
        .where(Document.kb_id == kb.id, Document.deleted_at.is_(None))
        .order_by(Document.id)
    ).all()
    if not documents:
        raise ValueError("no_documents")
    manifest_docs, chunks, retrieval_ids, extraction_ids = [], [], [], []
    for document in documents:
        version = db.scalar(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == document.id)
            .order_by(DocumentVersion.number.desc())
            .limit(1)
        )
        content = (
            db.get(ContentRevision, version.content_revision_id)
            if version.content_revision_id
            else None
        )
        if version.status != "parsed" or not content or content.status != "ready":
            raise ValueError("latest_document_not_parsed")
        rows = db.scalars(
            select(Chunk)
            .where(Chunk.content_revision_id == content.id)
            .order_by(Chunk.ordinal)
        ).all()
        ids = [r.id for r in rows]
        retrieval_ids.extend(r.id for r in rows if r.role == "leaf")
        extraction_ids.extend(r.id for r in rows if r.parent_id is None)
        if not ids:
            raise ValueError("empty_content_revision")
        chunks.extend(ids)
        manifest_docs.append({
            "document_id": document.id,
            "document_version_id": version.id,
            "content_revision_id": content.id,
            "original_sha256": version.sha256,
            "content_hash": content.content_hash,
            "chunk_ids": ids,
        })
    rid = uid()
    manifest = {
        "documents": manifest_docs,
        "chunk_ids": chunks,
        "retrieval_chunk_ids": retrieval_ids,
        "extraction_chunk_ids": extraction_ids,
        "config": config,
        "requested_by": actor_id,
    }
    from workbench.ingestion.dependency_plan import document_diff
    previous = db.get(IndexRevision, kb.active_index_revision_id) if kb.active_index_revision_id else None
    manifest["dependency_plan"] = document_diff(previous.manifest["documents"] if previous else [], manifest_docs)
    revision = IndexRevision(
        id=rid,
        kb_id=kb.id,
        job_id=job_id,
        expected_active_id=kb.active_index_revision_id,
        source_generation=kb.generation,
        manifest=manifest,
        config_fingerprint=fingerprint(config),
        storage_path=str(index_root() / rid),
    )
    db.add(revision)
    db.flush()
    db.add_all(
        RevisionDocument(
            revision_id=rid,
            document_id=d["document_id"],
            document_version_id=d["document_version_id"],
            content_revision_id=d["content_revision_id"],
        )
        for d in manifest_docs
    )
    db.add_all(RevisionChunk(revision_id=rid, chunk_id=c) for c in chunks)
    return revision


def queue_build(db, kb_id, actor_id):
    config = build_config()
    kb = db.scalar(
        select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update()
    )
    membership(db, actor_id, kb_id, write=True)
    version = db.scalar(
        select(DocumentVersion)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(Document.kb_id == kb_id, Document.deleted_at.is_(None))
        .order_by(DocumentVersion.created_at.desc())
        .limit(1)
    )
    if not version:
        raise ValueError("no_documents")
    # A content/config generation gets one durable job, with existing retry controls.
    kind = "index_" + fingerprint([config, kb.generation])[:12]
    job = db.scalar(
        select(Job).where(Job.document_version_id == version.id, Job.kind == kind)
    )
    if job:
        revision = db.scalar(
            select(IndexRevision)
            .where(IndexRevision.job_id == job.id)
            .order_by(IndexRevision.created_at.desc())
            .limit(1)
        )
        return job, revision
    job = Job(id=uid(), kb_id=kb_id, document_version_id=version.id, kind=kind)
    db.add(job)
    db.flush()
    revision = snapshot(db, kb, actor_id, job.id, config)
    db.add(OutboxEvent(job_id=job.id))
    return job, revision


def assert_build(db, revision, token):
    job = db.get(Job, revision.job_id, populate_existing=True)
    kb = db.get(KnowledgeBase, revision.kb_id, populate_existing=True)
    if (
        not job
        or job.lease_token != token
        or job.status != "running"
        or job.cancel_requested
    ):
        raise ScopeError("build_cancelled_or_lease_lost")
    if kb.generation != revision.source_generation:
        raise ScopeError("source_generation_changed")
    membership(db, revision.manifest["requested_by"], kb.id, write=True)


def publish(db, revision_id, token):
    revision = db.get(IndexRevision, revision_id)
    kb = db.scalar(
        select(KnowledgeBase)
        .where(KnowledgeBase.id == revision.kb_id)
        .with_for_update()
    )
    db.scalar(select(Job).where(Job.id == revision.job_id).with_for_update())
    assert_build(db, revision, token)
    if revision.text_status != "ready" or revision.graph_status not in {
        "ready",
        "empty",
    }:
        raise ValueError("incomplete_revision")
    if kb.active_index_revision_id != revision.expected_active_id:
        raise ScopeError("publication_conflict")
    if "specialized" in revision.manifest["config"]:
        from workbench.storage.schema import RevisionKnowledge
        artifact = db.get(RevisionKnowledge, revision_id)
        expected_hash = revision.manifest.get("knowledge_hash")
        if not artifact or not expected_hash or artifact.payload_hash != expected_hash or fingerprint(artifact.payload) != expected_hash:
            raise ValueError("specialized_artifact_not_ready")
        if revision.manifest.get("specialized_status") != "ready":
            raise ValueError("specialized_projection_not_ready")
    expected = set(revision.manifest["chunk_ids"])
    actual = set(
        db.scalars(
            select(RevisionChunk.chunk_id).where(
                RevisionChunk.revision_id == revision.id
            )
        )
    )
    if expected != actual:
        raise ScopeError("publication_sources_missing")
    for item in revision.manifest["documents"]:
        doc = db.get(Document, item["document_id"])
        content = db.get(ContentRevision, item["content_revision_id"])
        version = db.get(DocumentVersion, item["document_version_id"])
        if (
            not doc
            or doc.deleted_at
            or not content
            or content.status != "ready"
            or content.content_hash != item["content_hash"]
            or not version
            or version.content_revision_id != item["content_revision_id"]
        ):
            raise ScopeError("publication_sources_changed")
    kb.active_index_revision_id = revision.id
    revision.status = "ready"
    revision.published_at = utcnow()


def run_build(database, settings, job_id, token):
    from workbench.graph.store import GraphStore
    from workbench.workers.ingest import finish

    revision_id = None
    resources = ExitStack()
    try:
        with database.transaction() as db:
            old = db.scalar(
                select(IndexRevision)
                .where(IndexRevision.job_id == job_id)
                .order_by(IndexRevision.created_at.desc())
                .limit(1)
            )
            if not old:
                raise ValueError("build_manifest_missing")
            # Every execution after the first gets a fresh physical target.
            if old.status != "building" or db.get(Job, job_id).attempt_count > 1:
                if old.status == "building":
                    old.status = "failed"
                    old.error_code = "worker_interrupted"
                kb = db.scalar(
                    select(KnowledgeBase)
                    .where(KnowledgeBase.id == old.kb_id)
                    .with_for_update()
                )
                # Dedicated migration state must survive a fresh physical attempt.
                # Revalidate before a worker can reach any model operation.
                migration = old.manifest.get("materialization_import")
                imported_payload = None
                if migration:
                    from workbench.storage.schema import BuildArtifact
                    row = db.get(BuildArtifact, (old.kb_id, migration["cache_key"]))
                    if (not row or row.kind != "materialization_import"
                            or row.payload_hash != migration["payload_hash"]
                            or fingerprint(row.payload) != row.payload_hash):
                        raise ValueError("migration_stored_import_hash_mismatch")
                    imported_payload = row.payload
                old = snapshot(
                    db, kb, old.manifest["requested_by"], job_id, old.manifest["config"]
                )
                if imported_payload:
                    from workbench.ingestion.materialization_replay import _import
                    _import(db, imported_payload["bundle"], old,
                            imported_payload.get("allow_source_only", False))
            revision_id = old.id
            assert_build(db, old, token)
            # An interrupted process cannot close its spans. Mark them explicitly.
            from workbench.storage.schema import BuildStageRun
            for stale in db.scalars(select(BuildStageRun).where(
                    BuildStageRun.job_id == job_id, BuildStageRun.status == "running")):
                stale.status, stale.finished_at = "interrupted", utcnow()
            if old.manifest["config"] != build_config():
                raise ModelError("provider_config_changed")
            rows = db.scalars(
                select(Chunk)
                .where(Chunk.id.in_(old.manifest["chunk_ids"]))
                .order_by(Chunk.id)
            ).all()
            chunks = [
                {"id": r.id, "text": r.text, "retrieval_text": r.retrieval_text}
                for r in rows
            ]
            retrieval_ids = set(
                old.manifest.get("retrieval_chunk_ids", old.manifest["chunk_ids"])
            )
            extraction_ids = set(
                old.manifest.get("extraction_chunk_ids", old.manifest["chunk_ids"])
            )
            parent_of = {r.id: (r.parent_id or r.id) for r in rows if r.role == "leaf"}
            graph_chunks = [c for c in chunks if c["id"] in extraction_ids]
            chunks = [c for c in chunks if c["id"] in retrieval_ids]
            kb_id = old.kb_id
            specialized_config = old.manifest["config"].get("specialized")
            build_options = old.manifest["config"].get("build", {})

        def guard():
            with database.transaction() as db:
                revision = db.get(IndexRevision, revision_id)
                assert_build(db, revision, token)
                # Actual HTTP admission is atomic in reserve_attempt(). Cache
                # hits and publication must still work at an exhausted budget.

        embed = Provider(
            ProviderConfig.from_env("embedding"),
            database,
            revision_id=revision_id,
            guard=guard,
        )
        resources.callback(embed.close)
        from workbench.ingestion.materialization_replay import replay_embeddings
        embed = replay_embeddings(database, revision_id, embed)
        with stage(database, job_id, "text_embed", revision_id, items=len(chunks)) as stats:
            vectors = embed.embed([r["retrieval_text"] for r in chunks])
            stats["cache"] = dict(embed.build_cache().counts) if embed.build_cache() else {}
            if hasattr(embed, "counts"):
                stats["migration"] = dict(embed.counts)
        guard()
        store = LanceStore(index_root())
        with stage(database, job_id, "lance_write", revision_id):
            store.build(revision_id, (
                {"id": c["id"], "kb_id": kb_id, "revision": revision_id,
                 "text": c["retrieval_text"], "vector": v}
                for c, v in zip(chunks, vectors, strict=True)))
            store.validate(revision_id, [c["id"] for c in chunks])
        with database.transaction() as db:
            db.get(IndexRevision, revision_id).text_status = "ready"
            db.get(Job, job_id).stage = "extracting_graph"
        policy_trace = None
        if specialized_config:
            from workbench.ingestion.index_policy import select_heavy
            grouped_vectors = {}
            for c, v in zip(chunks, vectors, strict=True):
                grouped_vectors.setdefault(parent_of[c['id']], []).append(v)
            parent_vectors = {pid:[sum(col)/len(vs) for col in zip(*vs,strict=True)] for pid,vs in grouped_vectors.items()}
            with stage(database, job_id, "selection", revision_id) as stats:
                graph_chunks, policy_trace = select_heavy(graph_chunks, specialized_config["policy"], specialized_config["heavy_ratio"], parent_vectors,
                    token_budget=specialized_config.get("heavy_token_budget", 0),
                    candidate_limit=specialized_config.get("candidate_limit", 64))
                # Per-source lists remain in the revision manifest, not telemetry.
                stats.update({k: v for k, v in policy_trace.items()
                              if k not in {"light_ids", "protected"}})
        extractor = Provider(ProviderConfig.from_env("extraction"), database,
                             revision_id=revision_id, guard=guard)
        resources.callback(extractor.close)
        graph = {"entities": [], "relations": [], "communities": [], "status": "empty",
                 "adapter": "specialized-only-v1"}
        guard()
        artifact = None
        if specialized_config:
            from workbench.ingestion.specialized import extract_revision
            from workbench.retrieval.knowledge_index import build as build_knowledge_index
            with stage(database, job_id, "specialized_extract", revision_id, items=len(graph_chunks)) as stats:
                artifact, cache_keys = extract_revision(database, revision_id, kb_id, graph_chunks,
                    extractor, specialized_config, guard)
                stats['quality'] = artifact.quality
                stats["cache"] = dict(extractor.build_cache().counts) if extractor.build_cache() else {}
            with stage(database, job_id, "knowledge_index", revision_id) as stats:
                before = dict(embed.build_cache().counts) if embed.build_cache() else {}
                knowledge_ids = build_knowledge_index(store, revision_id, kb_id, artifact, embed)
                stats["cache"] = {k: v-before.get(k, 0) for k, v in embed.build_cache().counts.items()} if embed.build_cache() else {}
                if hasattr(embed, "counts"):
                    stats["migration"] = dict(embed.counts)
        # Validate source-bound extraction before paying for the generic graph
        # and its community reports. Both graphs are still required to publish.
        if build_options.get("extraction") != "unified":
            with stage(database, job_id, "generic_graph", revision_id) as stats:
                graph = generic_graph_or_degraded(graph_chunks, extractor, guard,
                    reports=build_options.get("community_reports", "on") == "on",
                    allow_degraded=artifact is not None and specialized_config.get('failure_policy')=='source_only_v1')
                stats['quality'] = graph.get('quality',{})
                stats["cache"] = dict(extractor.build_cache().counts) if extractor.build_cache() else {}
        guard()
        graph_store = GraphStore()
        try:
            with stage(database, job_id, "neo4j_write", revision_id):
                if build_options.get("extraction") != "unified":
                    graph_store.build(kb_id, revision_id, graph)
                if artifact is not None:
                    from workbench.graph.specialized import build as build_projection
                    projection_hash = build_projection(graph_store, kb_id, revision_id, artifact)
        finally:
            graph_store.close()
        with stage(database, job_id, "validate_publish", revision_id), database.transaction() as db:
            revision = db.get(IndexRevision, revision_id)
            revision.graph_status = ("ready" if artifact.entities else "empty") if build_options.get("extraction") == "unified" else graph["status"]
            revision.manifest = {
                **revision.manifest,
                "capabilities": ["text_hybrid"] + (
                    ["grounded_facts", "grounded_relations", "association_graph"] if artifact is not None else []
                ) + (["legacy_graph"] if build_options.get("extraction") != "unified" and not graph.get('quality') else [])
                  + (["community_reports"] if build_options.get("community_reports", "on") == "on" and not graph.get('quality') else []),
                "graph_counts": {
                    k: len(graph[k]) for k in ["entities", "relations", "communities"]
                },
            }
            if artifact is not None:
                from workbench.storage.schema import RevisionKnowledge
                payload = artifact.model_dump()
                db.add(RevisionKnowledge(revision_id=revision_id, payload=payload, payload_hash=fingerprint(payload)))
                revision.manifest = {**revision.manifest, "specialized_status": "ready",
                    "extraction_quality": ({**artifact.quality,'status':'degraded',
                        'generic_graph_errors':graph['quality']['errors']} if graph.get('quality') else artifact.quality),
                    "knowledge_counts": {"entities": len(artifact.entities), "propositions": len(artifact.propositions),
                                         "facts": len(artifact.facts), "relations": len(artifact.relations)},
                    "knowledge_hash": fingerprint(payload), "projection_hash": projection_hash,
                    "knowledge_index_ids": knowledge_ids, "artifact_cache_keys": cache_keys, "index_policy": policy_trace}
                db.flush()
            publish(db, revision_id, token)
            finish(db, db.get(Job, job_id), "succeeded")
            db.get(Job, job_id).stage = "published"
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        with database.transaction() as db:
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if revision_id:
                rev = db.get(IndexRevision, revision_id)
                if rev.status == "building":
                    rev.status = "cancelled" if job.cancel_requested else "failed"
                    rev.error_code = code
            if job.lease_token == token and job.status == "running":
                finish(
                    db,
                    job,
                    "cancelled" if job.cancel_requested else "failed",
                    code,
                    "索引构建未发布；旧就绪版本保持不变。请查看配置与阶段错误。",
                )
    finally:
        resources.close()


def activate_revision(db, kb_id, revision_id, actor_id):
    """Rollback only to a still-ready snapshot of the current source generation."""
    from workbench.domain.contracts import QueryScope
    from workbench.domain.scope import check_scope
    kb = db.scalar(select(KnowledgeBase).where(KnowledgeBase.id == kb_id).with_for_update())
    membership(db, actor_id, kb_id, write=True)
    revision = db.get(IndexRevision, revision_id)
    if not revision or revision.kb_id != kb_id or revision.status != 'ready' or revision.source_generation != kb.generation:
        raise ScopeError('rollback_revision_not_current_and_ready')
    if revision.text_status != 'ready' or revision.graph_status not in {'ready','empty'} or revision.manifest.get('cleanup_status') == 'purged':
        raise ScopeError('rollback_artifacts_unavailable')
    if 'specialized' in revision.manifest.get('config',{}):
        from workbench.storage.schema import RevisionKnowledge
        artifact = db.get(RevisionKnowledge,revision_id)
        if (not artifact or artifact.payload_hash != revision.manifest.get('knowledge_hash')
            or fingerprint(artifact.payload) != artifact.payload_hash
            or revision.manifest.get('specialized_status') != 'ready'):
            raise ScopeError('rollback_artifacts_unavailable')
    check_scope(db, QueryScope(user_id=actor_id,revisions={kb_id:revision_id},permission_epochs={kb_id:kb.permission_epoch}))
    kb.active_index_revision_id = revision_id
    return revision
