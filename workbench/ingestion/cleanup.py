"""Durable cleanup of failed unpublished revisions; active snapshots are protected."""

import shutil

from sqlalchemy import delete, select

from workbench.graph.store import GraphStore
from workbench.ingestion.publication import index_root
from workbench.retrieval.lance import identifier
from workbench.storage.schema import IndexRevision, Job, KnowledgeBase, RevisionKnowledge


def purge_revision(database, job_id, token, revision_id, asset_root=None):
    from workbench.workers.ingest import finish

    identifier(revision_id)
    try:
        with database.transaction() as db:
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            revision = db.get(IndexRevision, revision_id)
            if job.lease_token != token or job.status != "running":
                return
            if (
                not revision
                or revision.kb_id != job.kb_id
                or revision.status
                not in {"failed", "cancelled", "superseded", "invalidated"}
            ):
                raise ValueError("revision_not_purgeable")
            if db.scalar(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.active_index_revision_id == revision_id
                )
            ):
                raise ValueError("active_revision_protected")
            kb_id = revision.kb_id
        store = GraphStore()
        try:
            store.remove(kb_id, revision_id)
        finally:
            store.close()
        root = index_root()
        target = root / revision_id
        if target.is_symlink() or not target.resolve().is_relative_to(root):
            raise ValueError("invalid_index_path")
        if target.exists():
            shutil.rmtree(target)
        with database.transaction() as db:
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if job.lease_token == token and job.status == "running":
                revision = db.get(IndexRevision, revision_id)
                db.execute(delete(RevisionKnowledge).where(RevisionKnowledge.revision_id == revision_id))
                if asset_root is not None:
                    from workbench.storage.schema import RevisionDocument
                    db.info["asset_root"] = asset_root
                    for mapping in db.scalars(select(RevisionDocument).where(RevisionDocument.revision_id == revision_id)):
                        cleanup_media_version(db, mapping.document_version_id, excluding_revision=revision_id,
                                              content_revision_id=mapping.content_revision_id)
                revision.manifest = {**revision.manifest, "cleanup_status": "purged"}
                finish(db, job, "succeeded")
                job.stage = "artifacts_purged"
    except Exception as exc:
        with database.transaction() as db:
            job = db.scalar(select(Job).where(Job.id == job_id).with_for_update())
            if job.lease_token == token and job.status == "running":
                finish(
                    db,
                    job,
                    "failed",
                    type(exc).__name__,
                    "失败索引清理未完成，可重试。",
                )


def cleanup_media_version(db, version_id, excluding_revision=None, content_revision_id=None):
    """Called inside the durable worker's lease transaction; retries are idempotent.

    Keep media used by published/historical/building snapshots. A deleted document
    invalidates all access and can remove its bytes while retaining audit rows.
    """
    from workbench.media.store import _path
    from workbench.storage.schema import Document, DocumentVersion, MediaAsset, MediaObservation, TableRecord, BuildArtifact, RevisionDocument, utcnow
    version=db.get(DocumentVersion,version_id)
    if not version: return 0
    document=db.get(Document,version.document_id)
    rows=select(MediaAsset).where(MediaAsset.document_version_id==version_id)
    if content_revision_id:
        rows=rows.where(MediaAsset.content_revision_id==content_revision_id)
    if document.deleted_at:
        db.execute(delete(BuildArtifact).where(BuildArtifact.kb_id==version.kb_id,BuildArtifact.kind=='parse'))
        db.execute(delete(TableRecord).where(TableRecord.document_version_id==version_id))
    removed=0
    for row in db.scalars(rows):
        if row.deleted_at: continue
        # Index cleanup must not invalidate content that a subsequent build reuses.
        if not document.deleted_at and version.content_revision_id==row.content_revision_id:continue
        references=select(RevisionDocument.revision_id).join(IndexRevision,IndexRevision.id==RevisionDocument.revision_id).where(
            RevisionDocument.content_revision_id==row.content_revision_id,
            IndexRevision.status.in_(['ready','building','superseded']))
        if excluding_revision:
            references=references.where(IndexRevision.id != excluding_revision)
        if not document.deleted_at and db.scalar(references.limit(1)):
            continue
        db.execute(delete(MediaObservation).where(MediaObservation.asset_id==row.id))
        _path(db,row.storage_key).unlink(missing_ok=True)
        row.deleted_at=utcnow()
        removed+=1
    db.flush()
    return removed


def cleanup_session_assets(database,settings):
    """Drain durable short cleanup records; rollback retries a failed unlink."""
    from workbench.media.store import _path
    from workbench.storage.schema import MediaAsset, MediaCleanup, MediaObservation, SessionAttachment, utcnow
    completed=0
    for _ in range(100):
        with database.transaction() as db:
            job=db.scalar(select(MediaCleanup).where(MediaCleanup.status=='pending').with_for_update(skip_locked=True).limit(1))
            if not job: break
            row=db.get(MediaAsset,job.asset_id)
            attachment=db.get(SessionAttachment,job.asset_id)
            if not row or row.owner_scope!='session' or not row.deleted_at or not attachment or not attachment.deleted_at:
                raise ValueError('session_cleanup_not_authorized')
            db.info['asset_root']=settings.asset_root
            _path(db,row.storage_key).unlink(missing_ok=True)
            db.execute(delete(MediaObservation).where(MediaObservation.asset_id==row.id))
            job.status='completed';job.finished_at=utcnow();completed+=1
    return completed
