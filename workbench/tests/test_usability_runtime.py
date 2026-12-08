import json
from datetime import timedelta
import pytest
from workbench.api.chat import Submit
from workbench.agent.runs import claim_run
from workbench.storage.schema import QueryRun,utcnow
from workbench.tests.test_agent_streaming import tool_context
from workbench.tests.test_media_contracts import media_platform


def test_question_8000_and_history_12000(monkeypatch):
    from workbench.domain.budgets import DEFAULT_POLICY
    monkeypatch.setenv('WORKBENCH_REQUEST_POLICY_JSON',json.dumps(DEFAULT_POLICY))
    body=Submit(question='问'*8000,kb_ids=['k'],request_key='request-1')
    assert body.config.budget_policy=='usability-v1'
    assert body.config.profile=='standard'
    assert body.engine=='agent-v1'
    with pytest.raises(ValueError):Submit(question='问'*8001,kb_ids=['k'],request_key='request-2')


def test_queue_300_seconds_and_admission_expiry(tool_context):
    with tool_context.database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        run.status='queued';run.lease_token=None;run.lease_expires_at=None
        run.created_at=utcnow()-timedelta(seconds=301)
        run.config={**run.config,'retrieval':{**run.config['retrieval'],'budget_policy':'usability-v1'}}
    assert claim_run(tool_context.database,tool_context.run_id) is None
    with tool_context.database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        assert run.status=='tool_error' and run.stop_reason=='queue_wait_exceeded'

from workbench.tests.test_query_workflow_contract import query_case


def test_new_policy_runs_full_workflow_with_bound_v32_receipt(query_case):
    from workbench.agent.workflow import run_query
    from workbench.tests.v3_fixtures import supported_payload
    c=query_case
    c.create(profile='standard',budget_policy='usability-v1',verify=True)
    def reply(messages):
        payload=json.loads(messages[-1]['content'])
        return supported_payload({**payload,'source_context':payload['source_table']})
    c.responses['verification']=reply
    run_query(c.database,c.settings,c.run_id)
    saved=c.snapshot()
    assert saved.run.status=='answered',saved.run.stop_reason
    assert saved.run.verification['protocol']=='verification-v3.2'
    assert len(saved.run.verification['batch_receipts'])==1
    assert saved.run.verification['binding']['run_id']==c.run_id


def test_deadline_survives_queue_resume_and_cancel(tool_context):
    from workbench.storage.schema import AdmissionLease,RunEvent
    from workbench.agent.runtime import load_spec
    from workbench.agent.runs import complete
    from sqlalchemy import select
    now=utcnow();c=tool_context
    with c.database.transaction() as db:
        run=db.get(QueryRun,c.run_id);run.status='queued';run.lease_token=None;run.lease_expires_at=None
        run.created_at=now-timedelta(seconds=200)
        run.config={**run.config,'agent_config':None,'providers':{},'admission_token':'owned',
                    'retrieval':{**run.config['retrieval'],'budget_policy':'usability-v1','profile':'standard','deadline_seconds':600}}
        db.add(AdmissionLease(kind='query',request_id=c.run_id,user_key=run.user_id,token='owned',
             created_at=run.created_at,expires_at=now+timedelta(seconds=760),released=False))
    token=claim_run(c.database,c.run_id);assert token
    first_deadline=load_spec(c.database,c.run_id).deadline
    with c.database.transaction() as db:
        lease=db.get(AdmissionLease,('query',c.run_id));first_expiry=lease.expires_at
        assert 658<(first_expiry.replace(tzinfo=now.tzinfo)-now).total_seconds()<662
        db.get(QueryRun,c.run_id).lease_expires_at=now-timedelta(seconds=1)
    assert claim_run(c.database,c.run_id)
    assert load_spec(c.database,c.run_id).deadline==first_deadline
    with c.database.transaction() as db:
        assert db.get(AdmissionLease,('query',c.run_id)).expires_at==first_expiry
        run=db.get(QueryRun,c.run_id);run.cancel_requested=True;run.lease_expires_at=now-timedelta(seconds=1)
    assert claim_run(c.database,c.run_id) is None
    with c.database.transaction() as db:
        assert db.get(AdmissionLease,('query',c.run_id)).released
        assert db.get(QueryRun,c.run_id).status=='cancelled'


def test_planner_uses_purpose_limit_for_long_original_question(tool_context,monkeypatch):
    import httpx
    from workbench.agent.controller import decide_next
    from workbench.agent.tool_contracts import EvidenceLedger
    from workbench.domain.contracts import RetrievalConfig,AgentConfig
    from workbench.models.providers import Provider,ProviderConfig
    from workbench.tests.test_model_providers import mock_http
    sent=[]
    def respond(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({'action':'stop','task_id':'original','reason_summary':'fixture'})}}]})
    mock_http(monkeypatch,respond)
    client=Provider(ProviderConfig('chat','http://fixture.invalid','m'),request_policy={'profile':'standard'})
    tool_context.question='问'*8000
    tool_context.config=RetrievalConfig(budget_policy='usability-v1',profile='standard')
    tool_context.agent_config=AgentConfig(budget_policy='usability-v1',profile='standard')
    tool_context.provider=lambda role:client
    assert decide_next(tool_context,EvidenceLedger()).action=='stop'
    assert json.loads(sent[0]['messages'][-1]['content'])['question']=='问'*8000


def test_run_api_reports_independent_queue_execution_clocks(query_case,media_platform):
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    from workbench.storage.schema import RunEvent,ModelCall,uid
    from workbench.security import COOKIE_NAME
    c=query_case;c.create(profile='standard',budget_policy='usability-v1')
    now=utcnow()
    with c.database.transaction() as db:
        run=db.get(QueryRun,c.run_id);run.created_at=now-timedelta(seconds=50);run.status='running'
        db.add(RunEvent(run_id=c.run_id,sequence=1,kind='run_started',payload={},created_at=now-timedelta(seconds=30)))
        db.add(ModelCall(id=uid(),run_id=c.run_id,purpose='answer',request_hash='h',config_fingerprint='k',status='started',details={}))
    client=TestClient(create_enterprise_app(c.settings,c.database));client.cookies.set(COOKIE_NAME,media_platform[5])
    response=client.get('/api/runs/'+c.run_id)
    assert response.status_code==200
    body=response.json()
    assert body.get('execution_state')=='awaiting_response'
    assert 19<=body['timing']['queue_elapsed_seconds']<=21
    assert 29<=body['timing']['execution_elapsed_seconds']<=32
    assert body['timing']['execution_limit_seconds']==600
