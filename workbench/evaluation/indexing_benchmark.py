"""Read-only build measurement export. Never starts builds or calls models."""
import argparse
import json
from sqlalchemy import select
from workbench.ingestion.metrics import spans
from workbench.storage.schema import IndexRevision, Job, ModelCall, DocumentVersion, BuildStageRun
from workbench.models.workload import summarize_requests


def report(db, revision_id):
    revision = db.get(IndexRevision, revision_id)
    if revision is None:
        raise ValueError("revision_not_found")
    job = db.get(Job, revision.job_id)
    revisions = select(IndexRevision.id).where(IndexRevision.job_id == job.id)
    calls = db.scalars(select(ModelCall).where(ModelCall.revision_id.in_(revisions))).all()
    versions = [db.get(DocumentVersion, d["document_version_id"]) for d in revision.manifest["documents"]]
    source_times = [v.created_at for v in versions]
    build_spans = spans(db, revision_id)
    starts = [s["started_at"] for s in build_spans]
    def elapsed(start, end):
        if start is None or end is None:
            return None
        # SQL drivers may return naive UTC or aware timestamps.
        from datetime import timezone
        def utc(value):
            return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return (utc(end)-utc(start)).total_seconds()
    workload = summarize_requests(calls)
    version_ids = [v.id for v in versions]
    parse_jobs = select(Job.id).where(Job.document_version_id.in_(version_ids), Job.kind == "ingest")
    parse_spans = [{"stage": s.stage, "status": s.status, "attempt": s.attempt, **s.details}
                   for s in db.scalars(select(BuildStageRun).where(BuildStageRun.job_id.in_(parse_jobs)))]
    return {"schema": "indexing-measurement-v2", "revision_id":revision_id,
            "job_id":job.id, "status":revision.status, "config_fingerprint":revision.config_fingerprint,
            "profile":revision.manifest.get("config", {}).get("build", {}),
            "capabilities":revision.manifest.get("capabilities", []),
            "timing_seconds":{
                "first_source_to_publish":elapsed(min(source_times, default=None), revision.published_at),
                "last_source_to_publish":elapsed(max(source_times, default=None), revision.published_at),
                "logical_build_to_publish":elapsed(job.created_at, revision.published_at),
                "first_recorded_build_stage_to_publish":elapsed(min(starts, default=None), revision.published_at)},
            "model_requests_including_prior_attempts":len(calls),
            "unknown_outcome_requests":sum(c.status in {"started","response_unknown"} for c in calls),
            "tokens":workload['tokens'], "request_workload":workload,
            "build_stages":build_spans, "source_parse_stages":parse_spans,
            "index_policy":revision.manifest.get("index_policy"),
            "dependency_plan":revision.manifest.get("dependency_plan"),
            "resources_scope":"worker process CPU/RSS only; external services not measured",
            "quality_evaluation":"not_measured", "performance_claim":"none"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--user", required=True)
    args = parser.parse_args()
    from workbench.settings import Settings
    from workbench.storage.database import Database
    from workbench.security import membership
    database = Database(Settings.from_env().database_url)
    try:
        with database.transaction() as db:
            revision = db.get(IndexRevision, args.revision)
            if revision is None:
                raise ValueError("revision_not_found")
            membership(db, args.user, revision.kb_id)
            print(json.dumps(report(db, args.revision), ensure_ascii=False, indent=2, default=str))
    finally:
        database.engine.dispose()


if __name__ == "__main__":
    main()
