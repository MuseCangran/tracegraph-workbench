"""Idempotent ingestion; expired workers cannot commit another attempt's output."""

import logging
import os
import re
from datetime import timedelta
from threading import Event, Thread

from sqlalchemy import delete, select, update

from workbench.ingestion.content import persist_content
from workbench.ingestion.documents import parser_version
from workbench.storage.schema import (
    Chunk,
    BuildStageRun,
    ChunkBlockLink,
    ContentBlock,
    Document,
    DocumentVersion,
    Job,
    JobAttempt,
    OutboxEvent,
    uid,
    utcnow,
)

logger = logging.getLogger(__name__)


def finish(db, job, status, code=None, message=None):
    attempt = db.scalar(
        select(JobAttempt).where(
            JobAttempt.job_id == job.id, JobAttempt.number == job.attempt_count
        )
    )
    if attempt and attempt.status == "running":
        attempt.status, attempt.error_code, attempt.finished_at = status, code, utcnow()
    job.status, job.stage = (
        status,
        "parsed" if status == "succeeded" and job.kind == "ingest" else status,
    )
    job.error_code, job.error_message = code, message
    job.finished_at, job.lease_token, job.lease_expires_at = utcnow(), None, None


def claim(database, job_id, settings):
    with database.transaction() as db:
        job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
        if not job or job.status != "queued":
            return None
        if job.cancel_requested:
            finish(db, job, "cancelled")
            if job.kind == "ingest":
                db.get(DocumentVersion, job.document_version_id).status = "cancelled"
            return None
        if job.attempt_count >= settings.max_attempts:
            finish(db, job, "failed", "attempt_limit", "已达到最大尝试次数")
            return None
        token = uid()
        job.status, job.stage, job.lease_token = "running", "parsing", token
        job.attempt_count += 1
        job.lease_expires_at = utcnow() + timedelta(seconds=settings.lease_seconds)
        job.error_code, job.error_message, job.finished_at = None, None, None
        db.add(JobAttempt(job_id=job.id, number=job.attempt_count, lease_token=token))
        version = db.get(DocumentVersion, job.document_version_id)
        document = db.get(Document, version.document_id)
        if (
            document.deleted_at
            and job.kind != "cleanup"
            and not job.kind.startswith("purge_")
        ):
            db.flush()
            finish(db, job, "cancelled")
            version.status = "deleted"
            return None
        if job.kind == "ingest":
            version.status = "parsing"
        revision = os.getenv('WORKBENCH_CONFIG_REVISION', '')
        db.add(BuildStageRun(job_id=job.id, attempt=job.attempt_count,
                            stage='worker_start', status='succeeded', finished_at=utcnow(),
                            details={'execution_config_revision': revision if re.fullmatch('[a-f0-9]{64}', revision) else None}))
        return token, version.asset_path, version.media_type, job.kind


def heartbeat(database, job_id, token, settings, stopped):
    while not stopped.wait(max(1, settings.lease_seconds / 3)):
        try:
            with database.transaction() as db:
                changed = db.execute(
                    update(Job)
                    .where(
                        Job.id == job_id,
                        Job.lease_token == token,
                        Job.status == "running",
                    )
                    .values(
                        lease_expires_at=utcnow()
                        + timedelta(seconds=settings.lease_seconds)
                    )
                )
                if not changed.rowcount:
                    return
        except Exception:
            logger.exception("Heartbeat failed for job %s", job_id)
            return


def erase_content(db, version_id):
    # Derived SQL snapshots contain original quotes too; deleting chunks alone
    # leaves those copies behind until an external-store purge succeeds.
    from workbench.storage.schema import KnowledgeArtifactRow, RevisionDocument, RevisionKnowledge
    chunk_ids = select(Chunk.id).where(Chunk.document_version_id == version_id)
    revisions = select(RevisionDocument.revision_id).where(RevisionDocument.document_version_id == version_id)
    db.execute(delete(RevisionKnowledge).where(RevisionKnowledge.revision_id.in_(revisions)))
    db.execute(delete(KnowledgeArtifactRow).where(KnowledgeArtifactRow.chunk_id.in_(chunk_ids)))
    db.execute(delete(ChunkBlockLink).where(ChunkBlockLink.chunk_id.in_(chunk_ids)))
    db.execute(delete(Chunk).where(Chunk.document_version_id == version_id))
    db.execute(
        delete(ContentBlock).where(ContentBlock.document_version_id == version_id)
    )


def run_ingestion(database, settings, job_id):
    claimed = claim(database, job_id, settings)
    if not claimed:
        return
    token, asset_path, media_type, kind = claimed
    stopped = Event()
    pulse = Thread(
        target=heartbeat, args=(database, job_id, token, settings, stopped), daemon=True
    )
    pulse.start()
    try:
        if kind.startswith("purge_"):
            from workbench.ingestion.cleanup import purge_revision

            purge_revision(database, job_id, token, kind.removeprefix("purge_"), settings.asset_root)
            return
        if kind.startswith("index_"):
            from workbench.ingestion.publication import run_build

            run_build(database, settings, job_id, token)
            return
        path = (settings.asset_root / asset_path).resolve()
        if not path.is_relative_to(settings.asset_root.resolve()):
            raise ValueError("无效原件路径")
        from workbench.ingestion.metrics import stage
        with stage(database, job_id, "parse") as metrics:
            if kind == "ingest":
                from workbench.ingestion.parse_cache import parse
                from workbench.ingestion.build_options import options
                blocks, hit = parse(database, job_id, token, path, media_type, options()["cache"])
                from workbench.domain.media import ParsedDocument
                metrics.update(cache_hit=hit, blocks=len(blocks.blocks if isinstance(blocks,ParsedDocument) else blocks))
            else:
                blocks = []
        with stage(database, job_id, "persist_content"), database.transaction() as db:
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if job.lease_token != token or job.status != "running":
                return
            version = db.get(DocumentVersion, job.document_version_id)
            # Same order as deletion: job first, then document, to avoid lock inversion.
            document = db.scalar(
                select(Document)
                .where(Document.id == version.document_id)
                .with_for_update()
            )
            if kind == "ingest" and (job.cancel_requested or document.deleted_at):
                finish(db, job, "cancelled")
                version.status = "deleted" if document.deleted_at else "cancelled"
                return
            if kind == "cleanup":
                from workbench.ingestion.cleanup import cleanup_media_version
                db.info["asset_root"] = settings.asset_root
                cleanup_media_version(db, version.id)
                erase_content(db, version.id)
                path.unlink(missing_ok=True)
                version.status = "deleted"
            else:
                db.info['asset_root'] = settings.asset_root
                persist_content(db, version, blocks)
                if isinstance(blocks, ParsedDocument) and blocks.status != 'complete':
                    version.status = 'parse_partial'
                    finish(db, job, 'failed', 'partial_media_parse', '; '.join(blocks.warnings))
                    job.stage = 'parse_partial'
                    return
                version.status, version.parser_version = (
                    "parsed",
                    "media-v1:" + blocks.parser_fingerprint if isinstance(blocks, ParsedDocument) else parser_version(media_type),
                )
            finish(db, job, "succeeded")
    except Exception as exc:
        logger.exception("Ingestion failed job_id=%s", job_id)
        code = (
            "invalid_text"
            if isinstance(exc, (UnicodeError, ValueError))
            else "ingestion_failed"
        )
        code = getattr(exc, "code", code)
        message = (
            "文档解析失败，请检查内容格式与单行长度"
            if code == "invalid_text"
            else "文档处理未完成：" + code + "。请检查原件或所需解析配置"
        )
        with database.transaction() as db:
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if job.lease_token == token and job.status == "running":
                version = db.get(DocumentVersion, job.document_version_id)
                document = db.get(Document, version.document_id)
                status = (
                    "cancelled"
                    if kind == "ingest"
                    and (job.cancel_requested or document.deleted_at)
                    else "failed"
                )
                finish(db, job, status, code, message)
                version.status = "deleted" if document.deleted_at else status
    finally:
        stopped.set()
        pulse.join(timeout=2)


def recover_expired(database, settings):
    recovered = 0
    with database.transaction() as db:
        jobs = db.scalars(
            select(Job)
            .where(Job.status == "running", Job.lease_expires_at < utcnow())
            .with_for_update(skip_locked=True)
            .limit(100)
        ).all()
        for job in jobs:
            finish(
                db,
                job,
                "cancelled" if job.cancel_requested else "failed",
                "lease_expired",
                "Worker 心跳超时",
            )
            version = db.get(DocumentVersion, job.document_version_id)
            deleted = db.get(Document, version.document_id).deleted_at is not None
            if job.kind == "ingest":
                version.status = "deleted" if deleted else job.status
            if not job.cancel_requested and job.attempt_count < settings.max_attempts:
                job.status, job.stage, job.finished_at = "queued", "recovered", None
                if job.kind == "ingest":
                    version.status = "deleted" if deleted else "queued"
                db.add(OutboxEvent(job_id=job.id))
            recovered += 1
    return recovered
