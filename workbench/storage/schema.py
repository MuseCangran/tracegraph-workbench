"""SQL is the source of truth for users, content, and ingestion state."""

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def uid():
    return uuid4().hex


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Identity:
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class User(Identity, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)


class AuthSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class KnowledgeBase(Identity, Base):
    __tablename__ = "knowledge_bases"
    name: Mapped[str] = mapped_column(String(120))
    active_index_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("index_revisions.id", use_alter=True, name="fk_kb_active_revision")
    )
    generation: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    permission_epoch: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))


class Membership(Base):
    __tablename__ = "kb_memberships"
    kb_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(12))
    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'editor', 'reader')", name="membership_role"
        ),
    )


class Document(Identity, Base):
    __tablename__ = "documents"
    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentVersion(Identity, Base):
    __tablename__ = "document_versions"
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    asset_path: Mapped[str] = mapped_column(Text)
    byte_size: Mapped[int] = mapped_column(Integer)
    media_type: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    parser_version: Mapped[str | None] = mapped_column(String(80))
    content_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "content_revisions.id", use_alter=True, name="fk_version_content_revision"
        )
    )
    __table_args__ = (
        UniqueConstraint("document_id", "number"),
        UniqueConstraint("kb_id", "sha256"),
    )


class ContentBlock(Identity, Base):
    __tablename__ = "content_blocks"
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id"), index=True
    )
    content_revision_id: Mapped[str] = mapped_column(
        ForeignKey("content_revisions.id", name="fk_content_blocks_content_revision"),
        index=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))
    text: Mapped[str] = mapped_column(Text)
    locator: Mapped[dict] = mapped_column(JSON)
    heading_path: Mapped[list] = mapped_column(JSON)
    extraction_method: Mapped[str] = mapped_column(String(32), default="original_text")
    quality_status: Mapped[str] = mapped_column(String(32), default="parsed")
    __table_args__ = (
        UniqueConstraint(
            "content_revision_id", "ordinal", name="uq_content_blocks_revision_ordinal"
        ),
    )


class Chunk(Identity, Base):
    __tablename__ = "chunks"
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id"), index=True
    )
    content_revision_id: Mapped[str] = mapped_column(
        ForeignKey("content_revisions.id", name="fk_chunks_content_revision"),
        index=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(16), default="leaf", server_default="leaf")
    parent_id: Mapped[str | None] = mapped_column(
        ForeignKey("chunks.id", name="fk_chunks_parent", ondelete="SET NULL"), index=True
    )
    retrieval_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    source_spans: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    __table_args__ = (
        UniqueConstraint(
            "content_revision_id", "ordinal", name="uq_chunks_revision_ordinal"
        ),
    )


class ChunkBlockLink(Base):
    __tablename__ = "chunk_block_links"
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    block_id: Mapped[str] = mapped_column(
        ForeignKey("content_blocks.id", ondelete="CASCADE"), primary_key=True
    )


class Job(Identity, Base):
    __tablename__ = "jobs"
    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id"), index=True)
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"))
    kind: Mapped[str] = mapped_column(String(64), default="ingest")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(32), default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_token: Mapped[str | None] = mapped_column(String(32))
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("document_version_id", "kind"),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="job_status",
        ),
    )


class JobAttempt(Identity, Base):
    __tablename__ = "job_attempts"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    lease_token: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(20), default="running")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    __table_args__ = (UniqueConstraint("job_id", "number"),)


class OutboxEvent(Identity, Base):
    __tablename__ = "outbox_events"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (Index("outbox_pending", "sent_at", "available_at"),)


class AuditEvent(Identity, Base):
    __tablename__ = "audit_events"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kb_id: Mapped[str | None] = mapped_column(ForeignKey("knowledge_bases.id"))
    action: Mapped[str] = mapped_column(String(64))
    object_id: Mapped[str] = mapped_column(String(64))


class LegacyConversation(Identity, Base):
    """Lossless, user-owned archive; references remain explicitly historical."""

    __tablename__ = "legacy_conversations"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    source_key: Mapped[str] = mapped_column(String(64), unique=True)
    original_id: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)


class ContentRevision(Identity, Base):
    __tablename__ = "content_revisions"
    document_version_id: Mapped[str] = mapped_column(
        ForeignKey("document_versions.id"), index=True
    )
    config_fingerprint: Mapped[str] = mapped_column(String(64))
    parser_config: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="ready")
    __table_args__ = (UniqueConstraint("document_version_id", "config_fingerprint"),)


class IndexRevision(Identity, Base):
    __tablename__ = "index_revisions"
    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id"), index=True)
    job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    expected_active_id: Mapped[str | None] = mapped_column(String(32))
    source_generation: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="building")
    text_status: Mapped[str] = mapped_column(String(24), default="pending")
    graph_status: Mapped[str] = mapped_column(String(24), default="pending")
    manifest: Mapped[dict] = mapped_column(JSON)
    config_fingerprint: Mapped[str] = mapped_column(String(64))
    storage_path: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(String(80))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint(
            "status IN ('building','ready','failed','cancelled','superseded','invalidated')",
            name="index_revision_status",
        ),
    )


class RevisionDocument(Base):
    __tablename__ = "revision_documents"
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("index_revisions.id"), primary_key=True
    )
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id"), primary_key=True
    )
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"))
    content_revision_id: Mapped[str] = mapped_column(ForeignKey("content_revisions.id"))


class RevisionChunk(Base):
    __tablename__ = "revision_chunks"
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("index_revisions.id"), primary_key=True
    )
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )


class Conversation(Identity, Base):
    __tablename__ = "conversations"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    branch_id: Mapped[str] = mapped_column(String(32), default=uid)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"))
    legacy_id: Mapped[str | None] = mapped_column(
        ForeignKey("legacy_conversations.id"), unique=True
    )
    reference_status: Mapped[str] = mapped_column(String(32), default="current")
    next_position: Mapped[int] = mapped_column(Integer, default=1)
    active_run_id: Mapped[str | None] = mapped_column(String(32))


class QueryRun(Identity, Base):
    __tablename__ = "query_runs"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    request_key: Mapped[str] = mapped_column(String(80))
    question: Mapped[str] = mapped_column(Text)
    scope: Mapped[dict] = mapped_column(JSON)
    config: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="queued")
    answer: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    context_bundle: Mapped[dict] = mapped_column(JSON, default=dict)
    verification: Mapped[dict] = mapped_column(JSON, default=dict)
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    stop_reason: Mapped[str | None] = mapped_column(String(80))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_token: Mapped[str | None] = mapped_column(String(32))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("user_id", "request_key"),)


class Turn(Identity, Base):
    __tablename__ = "turns"
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    run_id: Mapped[str] = mapped_column(ForeignKey("query_runs.id"), unique=True)
    __table_args__ = (UniqueConstraint("conversation_id", "position"),)


class RunEvent(Base):
    __tablename__ = "run_events"
    run_id: Mapped[str] = mapped_column(ForeignKey("query_runs.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class RetrievalEvent(Identity, Base):
    __tablename__ = "retrieval_events"
    run_id: Mapped[str] = mapped_column(ForeignKey("query_runs.id"), index=True)
    round: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(24))
    payload: Mapped[dict] = mapped_column(JSON)


class RunEvidence(Base):
    __tablename__ = "run_evidence"
    run_id: Mapped[str] = mapped_column(ForeignKey("query_runs.id"), primary_key=True)
    evidence_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    origin: Mapped[str] = mapped_column(String(24))
    in_context: Mapped[bool] = mapped_column(Boolean, default=False)
    cited: Mapped[bool] = mapped_column(Boolean, default=False)


class ModelCall(Identity, Base):
    __tablename__ = "model_calls"
    run_id: Mapped[str | None] = mapped_column(ForeignKey("query_runs.id"), index=True)
    revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("index_revisions.id"), index=True
    )
    ingestion_job_id: Mapped[str | None] = mapped_column(ForeignKey("jobs.id"), index=True)
    __table_args__ = (CheckConstraint(
        "(CASE WHEN run_id IS NOT NULL THEN 1 ELSE 0 END + "
        "CASE WHEN revision_id IS NOT NULL THEN 1 ELSE 0 END + "
        "CASE WHEN ingestion_job_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
        name="model_call_one_owner"),)
    purpose: Mapped[str] = mapped_column(String(32))
    config_fingerprint: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    details: Mapped[dict] = mapped_column(JSON)


class EvaluationCase(Identity, Base):
    __tablename__ = "evaluation_cases"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    source_run_id: Mapped[str] = mapped_column(ForeignKey("query_runs.id"))
    dataset: Mapped[str] = mapped_column(String(120))
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(24), default="needs_annotation")
    annotation: Mapped[dict] = mapped_column(JSON, default=dict)


class EvaluationRun(Identity, Base):
    __tablename__ = "evaluation_runs"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    case_id: Mapped[str] = mapped_column(ForeignKey("evaluation_cases.id"))
    query_run_id: Mapped[str] = mapped_column(ForeignKey("query_runs.id"))
    mode: Mapped[str] = mapped_column(String(24))
    config: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict] = mapped_column(JSON)
    __table_args__ = (
        CheckConstraint("mode IN ('historical','strategy')", name="evaluation_mode"),
    )


class OntologyRow(Base):
    __tablename__ = 'specialized_ontologies'
    kb_id: Mapped[str] = mapped_column(ForeignKey('knowledge_bases.id'), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)


class KnowledgeArtifactRow(Base):
    __tablename__ = 'specialized_artifacts'
    kb_id: Mapped[str] = mapped_column(ForeignKey('knowledge_bases.id'), primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    chunk_id: Mapped[str] = mapped_column(ForeignKey('chunks.id', ondelete='CASCADE'), index=True)
    ontology_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    payload_hash: Mapped[str] = mapped_column(String(64))


class RevisionKnowledge(Base):
    __tablename__ = 'specialized_revisions'
    revision_id: Mapped[str] = mapped_column(ForeignKey('index_revisions.id', ondelete='CASCADE'), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    payload_hash: Mapped[str] = mapped_column(String(64))


class BuildArtifact(Base):
    """KB-local content-addressed computations, never published source bindings."""
    __tablename__ = "build_artifacts"
    kb_id: Mapped[str] = mapped_column(ForeignKey("knowledge_bases.id"), primary_key=True)
    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict] = mapped_column(JSON)
    payload_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BuildStageRun(Identity, Base):
    __tablename__ = "build_stage_runs"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id"), index=True)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("index_revisions.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="running")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class MediaAsset(Identity, Base):
    __tablename__ = "media_assets"
    owner_scope: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kb_id: Mapped[str | None] = mapped_column(ForeignKey("knowledge_bases.id"), index=True)
    document_version_id: Mapped[str | None] = mapped_column(ForeignKey("document_versions.id"), index=True)
    content_revision_id: Mapped[str | None] = mapped_column(ForeignKey("content_revisions.id"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    media_type: Mapped[str] = mapped_column(String(32))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    parent_asset_id: Mapped[str | None] = mapped_column(ForeignKey("media_assets.id"))
    parent_transform: Mapped[list | None] = mapped_column(JSON)
    locator: Mapped[dict] = mapped_column(JSON)
    parser_fingerprint: Mapped[str] = mapped_column(String(128))
    storage_key: Mapped[str] = mapped_column(String(80), unique=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (CheckConstraint(
        "(owner_scope = 'knowledge' AND kb_id IS NOT NULL AND document_version_id IS NOT NULL AND content_revision_id IS NOT NULL AND conversation_id IS NULL) OR "
        "(owner_scope = 'session' AND kb_id IS NULL AND document_version_id IS NULL AND content_revision_id IS NULL AND conversation_id IS NOT NULL)",
        name="media_asset_owner"),)


class MediaObservation(Identity, Base):
    __tablename__ = "media_observations"
    asset_id: Mapped[str] = mapped_column(ForeignKey("media_assets.id"), index=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("query_runs.id"), index=True)
    payload: Mapped[dict] = mapped_column(JSON)


class TableRecord(Identity, Base):
    __tablename__ = "media_tables"
    document_version_id: Mapped[str] = mapped_column(ForeignKey("document_versions.id"), index=True)
    content_revision_id: Mapped[str] = mapped_column(ForeignKey("content_revisions.id"), index=True)
    payload: Mapped[dict] = mapped_column(JSON)


class SessionAttachment(Base):
    __tablename__ = "session_attachments"
    asset_id: Mapped[str] = mapped_column(ForeignKey("media_assets.id"), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MediaCleanup(Base):
    """Durable, idempotent short filesystem cleanup drained by the dispatcher."""
    __tablename__ = 'media_cleanup'
    asset_id: Mapped[str] = mapped_column(ForeignKey('media_assets.id'), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default='pending')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdmissionGate(Base):
    __tablename__ = 'admission_gates'
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0)


class AdmissionLease(Base):
    __tablename__ = 'admission_leases'
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    user_key: Mapped[str] = mapped_column(String(64), index=True)
    token: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    released: Mapped[bool] = mapped_column(Boolean, default=False)


class RuntimeHeartbeat(Base):
    __tablename__ = 'runtime_heartbeats'
    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RagasTask(Identity, Base):
    """One immutable sample snapshot and at most one evaluator execution."""
    __tablename__ = 'ragas_tasks'
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id'), index=True)
    request_key: Mapped[str] = mapped_column(String(80))
    sample_id: Mapped[str] = mapped_column(String(512))
    sample_snapshot: Mapped[str] = mapped_column(Text)
    sample_sha256: Mapped[str] = mapped_column(String(64))
    execute: Mapped[bool] = mapped_column(Boolean, default=False)
    max_calls: Mapped[int] = mapped_column(Integer, default=0)
    judge_config: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default='queued', index=True)
    stage: Mapped[str] = mapped_column(String(32), default='queued')
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_token: Mapped[str | None] = mapped_column(String(32))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    next_dispatch_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(80))
    __table_args__ = (
        UniqueConstraint('user_id', 'request_key', name='uq_ragas_request'),
        CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled','interrupted')", name='ragas_task_status'),
        CheckConstraint('(execute = false AND max_calls = 0) OR (execute = true AND max_calls > 0)', name='ragas_task_budget'),
    )
