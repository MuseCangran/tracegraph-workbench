"""Linux prefork query deadlines, bound to the first persisted execution start."""
from contextlib import contextmanager
from datetime import timezone
import math
import signal
import threading
import time

from sqlalchemy import func, select
from workbench.models.providers import ModelError
from workbench.storage.schema import ModelCall, QueryRun, RunEvent


def execution_deadline(database, run_id, now=None, *, require_started=False):
    now=time.time() if now is None else now
    with database.transaction() as db:
        run=db.get(QueryRun,run_id)
        if run is None:raise ValueError('query_run_missing')
        limits=run.config.get('agent_config') or run.config['retrieval']
        seconds=limits.get('deadline_seconds',120)
        if type(seconds) is not int or not 10<=seconds<=900:
            raise ValueError('invalid_query_deadline')
        first=db.scalar(select(func.min(RunEvent.created_at)).where(
            RunEvent.run_id==run_id,RunEvent.kind=='run_started'))
        if first is None and require_started:return None
        started=(first.replace(tzinfo=timezone.utc) if first.tzinfo is None else first).timestamp() if first else now
        return started+seconds


def delivery_limits(database, run_id):
    now=time.time();deadline=execution_deadline(database,run_id,now)
    remaining=math.floor(deadline-now)
    if remaining<=0:
        finish_expired(database,run_id)
        return None
    original=execution_deadline(database,run_id,now,require_started=True)
    return {'time_limit':remaining,'soft_time_limit':max(0.1,remaining-5),
            **({'headers':{'graphrag_execution_deadline':original}} if original is not None else {})}


def finish_expired(database, run_id):
    """Expired interrupted requests retain unknown receipts and cannot be replayed."""
    from workbench.agent.runs import TERMINAL,complete
    if execution_deadline(database,run_id)>time.time():return
    with database.transaction() as db:
        run=db.scalar(select(QueryRun).where(QueryRun.id==run_id).with_for_update())
        if not run or run.status in TERMINAL:return
        for call in db.scalars(select(ModelCall).where(ModelCall.run_id==run_id,ModelCall.status=='started')):
            call.status='response_unknown'
            call.details={**call.details,'interrupted':True,'provider_processing':'unknown'}
        complete(db,run,'tool_error',stop='run_deadline_exceeded')


@contextmanager
def deadline_timer(deadline):
    """Interrupt blocking I/O in the Linux prefork main thread; Celery is backstop.

    Never replace an active timer owned by another operation. No timer is used in
    graph nodes/threads; this guard is installed around the whole query task.
    """
    if threading.current_thread() is not threading.main_thread():
        raise ModelError('query_deadline_requires_prefork_main_thread')
    previous=signal.getsignal(signal.SIGALRM)
    old_timer=signal.getitimer(signal.ITIMER_REAL)
    if old_timer!=(0.0,0.0):
        raise ModelError('query_deadline_timer_conflict')
    remaining=deadline-time.time()
    if remaining<=0:raise ModelError('run_deadline_exceeded')
    def expired(signum, frame):
        raise ModelError('run_deadline_exceeded')
    signal.signal(signal.SIGALRM,expired)
    try:
        signal.setitimer(signal.ITIMER_REAL,remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,previous)


from celery.worker.request import Request


class QueryRequest(Request):
    """Recompute resumed limits at pool submission, after broker waiting.

    Celery 5's generated Request.execute_using_pool reads self.time_limits just
    before pool.apply_async; overriding the property also works for that generated
    class (overriding execute_using_pool alone would be shadowed by Celery).
    Fresh requests have no absolute header and keep their configured 600s cap.
    """
    @property
    def time_limits(self):
        limits=getattr(self,'_query_time_limits',(None,None))
        deadline=self._request_dict.get('graphrag_execution_deadline')
        if deadline is None:return limits
        if isinstance(deadline,bool) or not isinstance(deadline,(int,float)) or not math.isfinite(deadline):
            raise ValueError('invalid_query_execution_deadline_header')
        remaining=max(0.1,deadline-time.time())
        hard=min(limits[0],remaining) if limits[0] is not None else remaining
        soft=min(limits[1],max(0.05,hard-5)) if limits[1] is not None else max(0.05,hard-5)
        return hard,soft

    @time_limits.setter
    def time_limits(self,value):
        self._query_time_limits=tuple(value)
