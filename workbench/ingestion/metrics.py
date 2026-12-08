"""Durable stage spans; RSS is process high-water mark, not per-stage allocation."""
from contextlib import contextmanager
import resource
import time
from sqlalchemy import select
from workbench.storage.schema import BuildStageRun, Job, utcnow


@contextmanager
def stage(database, job_id, name, revision_id=None, **details):
    with database.transaction() as db:
        job = db.get(Job, job_id)
        row = BuildStageRun(job_id=job_id, revision_id=revision_id,
                            attempt=job.attempt_count, stage=name, details=details)
        db.add(row)
        db.flush()
        sid = row.id
    started, cpu = time.monotonic(), time.process_time()
    status = "succeeded"
    try:
        yield details
    except BaseException as exc:
        status = "failed"
        details["error_code"] = getattr(exc, "code", type(exc).__name__)
        from workbench.ingestion.extraction_v2 import ExtractionError
        if isinstance(exc, ExtractionError):
            details['errors'] = exc.issues
        raise
    finally:
        with database.transaction() as db:
            row = db.get(BuildStageRun, sid)
            row.status, row.finished_at = status, utcnow()
            row.details = {**details, "wall_ms": round((time.monotonic()-started)*1000, 3),
                           "process_cpu_ms": round((time.process_time()-cpu)*1000, 3),
                           "process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


def spans(db, revision_id):
    return [{"stage": r.stage, "attempt": r.attempt, "status": r.status,
             "started_at": r.created_at, "finished_at": r.finished_at, **r.details}
            for r in db.scalars(select(BuildStageRun).where(
                BuildStageRun.revision_id == revision_id).order_by(BuildStageRun.created_at))]
