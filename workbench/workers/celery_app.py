"""Only this project's queue is consumed; SQL stores permanent results."""

from celery import Celery

from workbench.settings import Settings
from workbench.storage.database import Database
from .routing import QUEUES, TASK_ROUTES, redirect

settings = Settings.from_env()
from workbench.configuration.runtime import acknowledge
acknowledge()
celery_app = Celery("graphrag_specialized", broker=settings.redis_url)
celery_app.conf.update(
    task_default_queue=QUEUES['ingestion'],
    task_routes=TASK_ROUTES,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    task_serializer="json",
    accept_content=["json"],
    broker_transport_options={"visibility_timeout": 1800},
    broker_connection_timeout=3,
    broker_connection_retry_on_startup=True,
)


@celery_app.task(name="graphrag.ingest")
def ingest(job_id):
    if redirect(ingest, job_id, 'ingestion'):
        return
    from .ingest import run_ingestion

    database = Database(settings.database_url)
    try:
        run_ingestion(database, settings, job_id)
    finally:
        database.engine.dispose()


@celery_app.task(name="graphrag.query", soft_time_limit=1020, time_limit=1080,
                 Request="workbench.workers.query_deadline:QueryRequest")
def query(run_id):
    if redirect(query, run_id, 'query'):
        return
    from workbench.agent.checkpoints import saver
    from workbench.agent.workflow import run_query
    from workbench.models.providers import ModelError
    from .query_deadline import deadline_timer,execution_deadline,finish_expired

    database = Database(settings.database_url)
    try:
        with deadline_timer(execution_deadline(database,run_id)):
            with saver(settings) as checkpointer:
                run_query(database, settings, run_id, checkpointer)
    except ModelError as exc:
        if exc.code!='run_deadline_exceeded':raise
        finish_expired(database,run_id)
    finally:
        database.engine.dispose()


from celery.signals import heartbeat_sent

@heartbeat_sent.connect
def record_worker_heartbeat(sender=None, **kwargs):
    from workbench.runtime.admission import heartbeat
    hostname = getattr(getattr(sender, 'eventer', None), 'hostname', '') or getattr(sender, 'hostname', '')
    role, _, host = hostname.partition('@')
    # Unknown/legacy workers cannot acknowledge dedicated query capacity.
    if role not in QUEUES or not host:
        return
    database=Database(settings.database_url)
    try:heartbeat(database, f'worker:{role}:{host}')
    finally:database.engine.dispose()


@celery_app.task(name="graphrag.ragas", max_retries=0)
def ragas(task_id):
    if redirect(ragas, task_id, 'ragas'):
        return
    from workbench.tasks.ragas import run_ragas

    database = Database(settings.database_url)
    try:
        run_ragas(database, settings, task_id)
    finally:
        database.engine.dispose()
