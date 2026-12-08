"""Explicit queues shared by dispatcher, workers and passive diagnostics."""
import os

QUEUES = {role: f'graphrag-specialized-{role}' for role in ('ingestion', 'query', 'ragas')}
CONCURRENCY = {'ingestion': 2, 'query': 2, 'ragas': 1}
TASK_ROUTES = {
    'graphrag.ingest': {'queue': QUEUES['ingestion']},
    'graphrag.query': {'queue': QUEUES['query']},
    'graphrag.ragas': {'queue': QUEUES['ragas']},
}


def deliver(task, identifier, role, *, database=None):
    """Keep durable outbox delivery explicit even if Celery defaults change."""
    options={}
    if role=='query' and database is not None:
        from .query_deadline import delivery_limits
        options=delivery_limits(database,identifier)
        if options is None:return None
    return task.apply_async(args=[identifier], queue=QUEUES[role], retry=False, **options)


def redirect(task, identifier, role):
    """Drain old shared-queue messages without spending another role's slots.

    SQL is still queued until the correct worker claims it. If forwarding fails,
    the durable dispatcher will redeliver; no model operation has begun.
    """
    worker_role = os.environ.get('WORKBENCH_WORKER_ROLE')
    if worker_role and worker_role != role:
        deliver(task, identifier, role)
        return True
    return False
