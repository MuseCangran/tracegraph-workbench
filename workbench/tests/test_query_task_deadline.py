"""Real SQL budgets become broker task deadlines without changing other queues."""
from datetime import timedelta
from unittest.mock import Mock
import pytest
from sqlalchemy import select
from workbench.storage.schema import QueryRun, RunEvent, utcnow
from workbench.tests.test_query_workflow_contract import query_case
from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_enterprise import platform


def test_query_delivery_applies_saved_agent_budget(query_case):
    from workbench.workers.routing import deliver
    c=query_case;c.create(profile='standard',budget_policy='usability-v1')
    with c.database.transaction() as db:
        run=db.get(QueryRun,c.run_id)
        run.config={**run.config,'engine':'agent-v1','agent_config':{'deadline_seconds':600,'max_model_calls':24}}
    task=Mock();deliver(task,c.run_id,'query',database=c.database)
    kwargs=task.apply_async.call_args.kwargs
    assert kwargs['time_limit']==600 and kwargs['soft_time_limit']==595
    assert kwargs['retry'] is False
    assert kwargs['queue']=='graphrag-specialized-query'


def test_resumed_query_delivery_never_restarts_original_deadline(query_case):
    from workbench.workers.routing import deliver
    c=query_case;c.create(profile='standard',budget_policy='usability-v1')
    now=utcnow()
    with c.database.transaction() as db:
        db.add(RunEvent(run_id=c.run_id,sequence=2,kind='run_started',payload={},created_at=now-timedelta(seconds=100)))
        db.add(RunEvent(run_id=c.run_id,sequence=3,kind='run_started',payload={},created_at=now-timedelta(seconds=10)))
    task=Mock();deliver(task,c.run_id,'query',database=c.database)
    kwargs=task.apply_async.call_args.kwargs
    assert 498<=kwargs['time_limit']<=500
    assert kwargs['soft_time_limit']==kwargs['time_limit']-5


def test_query_budget_does_not_cap_ingestion_or_judge():
    from workbench.workers.routing import deliver
    for role in ['ingestion','ragas']:
        task=Mock();deliver(task,'id',role)
        assert 'time_limit' not in task.apply_async.call_args.kwargs


def test_expired_run_is_terminal_without_broker_resubmission_and_keeps_unknown_receipt(query_case):
    from workbench.workers.routing import deliver
    from workbench.storage.schema import ModelCall
    c=query_case;c.create(profile='standard',budget_policy='usability-v1')
    with c.database.transaction() as db:
        db.add(RunEvent(run_id=c.run_id,sequence=2,kind='run_started',payload={},created_at=utcnow()-timedelta(seconds=601)))
        db.add(ModelCall(run_id=c.run_id,purpose='answer',config_fingerprint='fixture',request_hash='unknown',status='started',details={'attempts':1,'usage':None}))
    task=Mock();deliver(task,c.run_id,'query',database=c.database)
    task.apply_async.assert_not_called()
    with c.database.transaction() as db:
        run=db.get(QueryRun,c.run_id)
        assert run.status=='tool_error' and run.stop_reason=='run_deadline_exceeded'
        assert run.usage['calls'][0]['status']=='response_unknown'
        assert run.usage['calls'][0]['attempts']==1


def test_actual_deadline_timer_interrupts_blocking_wait_and_restores_handler():
    import signal,time
    from workbench.workers.query_deadline import deadline_timer
    from workbench.models.providers import ModelError
    previous=signal.getsignal(signal.SIGALRM)
    started=time.monotonic()
    with pytest.raises(ModelError,match='run_deadline_exceeded'):
        with deadline_timer(time.time()+0.03):
            time.sleep(1)
    assert time.monotonic()-started<0.6
    assert signal.getsignal(signal.SIGALRM)==previous
    assert signal.getitimer(signal.ITIMER_REAL)==(0.0,0.0)


def test_deadline_timer_rejects_existing_timer_without_replacing_it():
    import signal,time
    from workbench.workers.query_deadline import deadline_timer
    from workbench.models.providers import ModelError
    previous=signal.getsignal(signal.SIGALRM)
    signal.setitimer(signal.ITIMER_REAL,60)
    try:
        with pytest.raises(ModelError,match='query_deadline_timer_conflict'):
            with deadline_timer(time.time()+1):pytest.fail('must reject conflict')
        assert signal.getitimer(signal.ITIMER_REAL)[0]>50
        assert signal.getsignal(signal.SIGALRM)==previous
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)


def test_deadline_timer_restores_handler_when_query_finishes_normally():
    import signal,time
    from workbench.workers.query_deadline import deadline_timer
    previous=signal.getsignal(signal.SIGALRM)
    with deadline_timer(time.time()+30):
        assert signal.getitimer(signal.ITIMER_REAL)[0]>20
    assert signal.getsignal(signal.SIGALRM)==previous
    assert signal.getitimer(signal.ITIMER_REAL)==(0.0,0.0)


def test_query_request_hard_limit_recomputed_after_broker_delay(monkeypatch):
    from workbench.workers.query_deadline import QueryRequest
    request=object.__new__(QueryRequest)
    request._request_dict={'graphrag_execution_deadline':1600.0}
    request.time_limits=(500,495)
    monkeypatch.setattr('workbench.workers.query_deadline.time.time',lambda:1200.0)
    assert request.time_limits==(400.0,395.0)
    monkeypatch.setattr('workbench.workers.query_deadline.time.time',lambda:1601.0)
    hard,soft=request.time_limits
    assert 0<hard<=0.1 and 0<soft<hard


def test_first_query_request_retains_full_execution_budget():
    from workbench.workers.query_deadline import QueryRequest
    request=object.__new__(QueryRequest);request._request_dict={}
    request.time_limits=(600,595)
    assert request.time_limits==(600,595)


def test_query_task_uses_deadline_request_only_for_query(monkeypatch):
    monkeypatch.setenv('WORKBENCH_DATABASE_URL','postgresql+psycopg://localhost/test')
    from workbench.workers.celery_app import query,ingest,ragas
    assert query.Request=='workbench.workers.query_deadline:QueryRequest'
    assert ingest.Request!=query.Request and ragas.Request!=query.Request


def test_generated_celery_request_passes_adjusted_budget_to_pool(monkeypatch):
    from celery.worker.request import create_request_cls
    from workbench.workers.query_deadline import QueryRequest
    from types import SimpleNamespace
    task=SimpleNamespace(time_limit=1080,soft_time_limit=1020,acks_late=True)
    pool=Mock();pool.apply_async.return_value=Mock()
    cls=create_request_cls(QueryRequest,task,pool,'query@offline',None,trace=lambda:None)
    request=object.__new__(cls)
    request.id='query-id';request._type='graphrag.query'
    request._request_dict={'graphrag_execution_deadline':1600.0}
    request._body=b'';request._content_type='application/json';request._content_encoding='utf-8'
    request.time_limits=(500,495)
    monkeypatch.setattr(request,'revoked',lambda:False)
    monkeypatch.setattr('workbench.workers.query_deadline.time.time',lambda:1250.0)
    request.execute_using_pool(pool)
    assert pool.apply_async.call_args.kwargs['timeout']==350
    assert pool.apply_async.call_args.kwargs['soft_timeout']==345
