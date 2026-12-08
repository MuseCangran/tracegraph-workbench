"""Poll durable outbox independently of Redis; retry delivery after outages."""

import logging
import time
from datetime import timedelta

from sqlalchemy import exists, select

from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import Job, OutboxEvent, utcnow

from .ingest import recover_expired
from .routing import deliver

logger = logging.getLogger(__name__)


def recover_queued(database):
    """Re-deliver SQL jobs when a previously accepted broker message was lost."""
    cutoff = utcnow() - timedelta(minutes=2)
    with database.transaction() as db:
        recent_or_pending = exists(
            select(OutboxEvent.id).where(
                OutboxEvent.job_id == Job.id,
                (OutboxEvent.sent_at.is_(None)) | (OutboxEvent.sent_at >= cutoff),
            )
        )
        jobs = db.scalars(
            select(Job)
            .where(Job.status == "queued", Job.created_at < cutoff, ~recent_or_pending)
            .with_for_update(skip_locked=True)
            .limit(100)
        ).all()
        for job in jobs:
            db.add(OutboxEvent(job_id=job.id))
        return len(jobs)


def dispatch_once(database, send):
    sent = 0
    for _ in range(100):
        with database.transaction() as db:
            event = db.scalar(
                select(OutboxEvent)
                .where(
                    OutboxEvent.sent_at.is_(None), OutboxEvent.available_at <= utcnow()
                )
                .order_by(OutboxEvent.created_at)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if event is None:
                break
            if db.get(Job, event.job_id).status != "queued":
                event.sent_at = utcnow()
                continue
            event.delivery_attempts += 1
            try:
                # Send before marking delivered: a crash can duplicate a message;
                # row-lock claim and lease fencing make duplicates harmless.
                send(event.job_id)
            except Exception:
                logger.warning("Broker unavailable for event_id=%s", event.id)
                event.available_at = utcnow() + timedelta(
                    seconds=min(60, 2 ** min(event.delivery_attempts, 6))
                )
                break
            event.sent_at = utcnow()
            sent += 1
    return sent


def main():
    from workbench.agent.runs import dispatch_runs

    from .celery_app import ingest, query, ragas
    from workbench.tasks.ragas import dispatch_tasks, recover_expired as recover_ragas

    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_env()
    from workbench.configuration.runtime import acknowledge
    acknowledge()
    database = Database(settings.database_url)
    while True:
        from workbench.runtime.admission import heartbeat
        from workbench.ingestion.cleanup import cleanup_session_assets
        stages=[('heartbeat',lambda:heartbeat(database,'dispatcher')),
            ('session_cleanup',lambda:cleanup_session_assets(database,settings)),
            ('expired_recovery',lambda:recover_expired(database,settings)),
            ('queued_recovery',lambda:recover_queued(database)),
            ('ingestion_dispatch',lambda:dispatch_once(database,lambda job_id:deliver(ingest,job_id,'ingestion'))),
            ('query_dispatch',lambda:dispatch_runs(database,lambda run_id:deliver(query,run_id,'query',database=database))),
            ('ragas_recovery',lambda:recover_ragas(database)),
            ('ragas_dispatch',lambda:dispatch_tasks(database,lambda task_id:deliver(ragas,task_id,'ragas')))]
        for name,operation in stages:
            try:operation()
            except Exception:logger.exception('Dispatcher stage %s failed; unrelated work continues and SQL state is retained',name)
        time.sleep(2)


if __name__ == "__main__":
    main()
