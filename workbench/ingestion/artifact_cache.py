"""Validated, KB-local computation cache. Source bindings are never cached here.

Without a pinned deployment revision, reuse is limited to one logical build job.
Concurrent misses in separate jobs may compute twice; atomic upserts preserve the
first completed artifact. In-flight HTTP deduplication is owned by ModelCall.
"""
from collections import Counter
from sqlalchemy import select
from workbench.domain.contracts import fingerprint
from workbench.domain.scope import ScopeError
from workbench.storage.schema import BuildArtifact, IndexRevision, Job, KnowledgeBase


class ArtifactCache:
    def __init__(self, database, revision_id, config):
        self.database, self.revision_id, self.config = database, revision_id, config
        self.counts = Counter()
        with database.transaction() as db:
            revision = db.get(IndexRevision, revision_id)
            job = db.get(Job, revision.job_id)
            self.kb_id, self.job_id, self.token = revision.kb_id, job.id, job.lease_token
            self.generation = revision.source_generation
        self.namespace = config.model_revision or ("unversioned-job:" + self.job_id)

    def key(self, kind, value):
        return fingerprint(["build-cache-v1", self.kb_id, self.namespace,
                            self.config.semantic(), kind, value])

    def get(self, kind, value):
        return self.get_many(kind, [value]).get(self.key(kind, value))

    def get_many(self, kind, values):
        keys = list(dict.fromkeys(self.key(kind, v) for v in values))
        found = {}
        for start in range(0, len(keys), 256):
            with self.database.transaction() as db:
                for row in db.scalars(select(BuildArtifact).where(
                        BuildArtifact.kb_id == self.kb_id,
                        BuildArtifact.cache_key.in_(keys[start:start+256]))):
                    if row.kind != kind or fingerprint(row.payload) != row.payload_hash:
                        raise ValueError("build_artifact_hash_mismatch")
                    found[row.cache_key] = row.payload
        self.counts[kind + "_hits"] += len(found)
        self.counts[kind + "_misses"] += len(keys)-len(found)
        return found

    def put(self, kind, value, payload):
        self.put_many(kind, [(value, payload)])

    def put_many(self, kind, entries):
        if len(entries) > 256:
            raise ValueError("cache_write_batch_too_large")
        prepared = {self.key(kind, value): payload for value, payload in entries}
        with self.database.transaction() as db:
            # Serialize cache writes with source-generation updates/deletion.
            kb = db.scalar(select(KnowledgeBase).where(
                KnowledgeBase.id == self.kb_id).with_for_update())
            job = db.get(Job, self.job_id, populate_existing=True)
            if (kb.generation != self.generation or job.lease_token != self.token
                    or job.status != "running" or job.cancel_requested):
                raise ScopeError("build_cache_writer_fenced")
            existing = {r.cache_key:r for r in db.scalars(select(BuildArtifact).where(
                BuildArtifact.kb_id == self.kb_id, BuildArtifact.cache_key.in_(list(prepared))))}
            for old in existing.values():
                if fingerprint(old.payload) != old.payload_hash:
                    raise ValueError("build_artifact_hash_mismatch")
            db.add_all(BuildArtifact(kb_id=self.kb_id, cache_key=key, kind=kind,
                                    payload=payload, payload_hash=fingerprint(payload))
                       for key,payload in prepared.items() if key not in existing)


def invalidate_kb(db, kb_id):
    """Conservative purge on document deletion, including unreferenced drafts."""
    from sqlalchemy import delete
    db.execute(delete(BuildArtifact).where(BuildArtifact.kb_id == kb_id))
