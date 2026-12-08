"""Recorded SSE and real local SQL. No external provider/service access."""
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from workbench.agent.streaming import DraftState, reduce_draft, stream_draft
from workbench.agent.budget import reserve_finalization
from workbench.models.providers import Provider, ProviderConfig, ModelError
from workbench.storage.schema import ModelCall, QueryRun, RunEvent
from workbench.tests.test_agent_media_tools import tool_context, media_platform


def frame(text='',finish=None,usage=None):
    return ('data: '+json.dumps({'choices':[{'index':0,'delta':{'content':text,'reasoning_content':'NEVER EXPOSE'},'finish_reason':finish}],**({'usage':usage} if usage else {})})+'\n\n').encode()


class RecordedStream(httpx.SyncByteStream):
    def __init__(self,broken=False): self.broken=broken
    def __iter__(self):
        yield frame('Blue ')
        if self.broken: raise httpx.ReadError('stream disconnected')
        yield frame('region')
        yield frame(finish='stop')
        yield b'data: [DONE]\n\n'


def provider_for(context):
    return Provider(ProviderConfig('chat','http://recorded.invalid/v1','recorded',connect_retries=0),context.database,run_id=context.run_id)


def mock_stream(monkeypatch,broken=False):
    requests=[];real=httpx.Client
    def respond(request):
        body=json.loads(request.content);requests.append(body)
        assert body['stream'] is True
        return httpx.Response(200,headers={'content-type':'text/event-stream'},stream=RecordedStream(broken))
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    return requests


def test_provider_yields_real_deltas_and_unknown_usage(tool_context,monkeypatch):
    requests=mock_stream(monkeypatch)
    provider=provider_for(tool_context)
    deltas=list(provider.stream_chat([{'role':'user','content':'Describe'}]))
    assert [d.text for d in deltas if d.text]==['Blue ','region']
    assert deltas[-1].finish_reason=='stop'
    assert all(d.usage is None for d in deltas)
    assert len(requests)==1
    with tool_context.database.transaction() as db:
        row=db.scalar(select(ModelCall).where(ModelCall.run_id==tool_context.run_id))
        assert row.status=='received' and row.details['usage'] is None
        assert 'NEVER EXPOSE' not in json.dumps(row.details)


def test_interrupted_request_not_resent_and_draft_not_final(tool_context,monkeypatch):
    requests=mock_stream(monkeypatch,broken=True)
    provider=provider_for(tool_context)
    for _ in range(2):
        with pytest.raises(ModelError,match='stream_response_unknown|prior_request_outcome_unknown'):
            stream_draft(tool_context,provider,[{'role':'user','content':'Describe'}],flush_chars=1)
    assert len(requests)==1
    with tool_context.database.transaction() as db:
        row=db.scalar(select(ModelCall).where(ModelCall.run_id==tool_context.run_id))
        assert row.status=='response_unknown'
        events=list(db.scalars(select(RunEvent).where(RunEvent.run_id==tool_context.run_id).order_by(RunEvent.sequence)))
        assert not any(e.kind=='final' for e in events)
        assert any(e.kind=='draft_delta' for e in events)


def test_reducer_deduplicates_resets_and_final_replaces():
    state=DraftState(run_id='r')
    event={'kind':'draft_delta','run_id':'r','draft_version':1,'sequence':1,'text':'old'}
    state=reduce_draft(state,event)
    assert reduce_draft(state,event)==state
    state=reduce_draft(state,{'kind':'draft_reset','run_id':'r','draft_version':2,'sequence':2})
    assert state.text=='' and not state.final
    state=reduce_draft(state,{'kind':'draft_delta','run_id':'r','draft_version':2,'sequence':3,'text':'draft'})
    state=reduce_draft(state,{'kind':'final','run_id':'r','draft_version':2,'sequence':4,'answer':'verified'})
    assert state.text=='verified' and state.final
    assert reduce_draft(state,{**event,'sequence':5,'draft_version':2})==state
    assert reduce_draft(state,{'kind':'final','run_id':'r','draft_version':2,'sequence':6,'answer':'duplicate'})==state


def test_cancelled_reducer_rejects_late_deltas():
    state=reduce_draft(DraftState(run_id='r'),{'kind':'cancelled','run_id':'r','draft_version':1,'sequence':1})
    assert reduce_draft(state,{'kind':'draft_delta','run_id':'r','draft_version':1,'sequence':2,'text':'late'})==state


@pytest.mark.parametrize('verify,maximum',[(False,1),(True,2)])
def test_preflight_requires_whole_finalization_budget(tool_context,verify,maximum):
    with tool_context.database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        run.config={**run.config,'stream_answer':True,'retrieval':{**run.config['retrieval'],'verify':verify,'max_model_calls':maximum}}
    with pytest.raises(ModelError,match='finalization_budget_exceeded'):
        reserve_finalization(tool_context.database,tool_context.run_id,tool_context.token)
    with tool_context.database.transaction() as db:
        assert not list(db.scalars(select(ModelCall).where(ModelCall.run_id==tool_context.run_id)))


def test_persisted_draft_batches_and_received_replay(tool_context,monkeypatch):
    # Hold the batching clock fixed independently of provider and SQL latency.
    monkeypatch.setattr(
        'workbench.agent.streaming.time', SimpleNamespace(monotonic=lambda: 0.0)
    )
    requests=mock_stream(monkeypatch)
    messages=[{'role':'user','content':'Describe'}]
    assert stream_draft(tool_context,provider_for(tool_context),messages)=='Blue region'
    # A fresh provider/run worker reuses the complete receipt, never a new HTTP call.
    assert stream_draft(tool_context,provider_for(tool_context),messages)=='Blue region'
    assert len(requests)==1
    with tool_context.database.transaction() as db:
        events=list(db.scalars(select(RunEvent).where(RunEvent.run_id==tool_context.run_id).order_by(RunEvent.sequence)))
    state=DraftState(run_id=tool_context.run_id)
    for event in events: state=reduce_draft(state,{'kind':event.kind,**event.payload})
    assert state.text=='Blue region' and not state.final
    assert len([e for e in events if e.kind=='draft_delta'])==2  # one batch per attempt/replay


def test_resume_unknown_preserves_visible_partial_draft(tool_context,monkeypatch):
    mock_stream(monkeypatch,broken=True)
    for _ in range(2):
        with pytest.raises(ModelError):
            stream_draft(tool_context,provider_for(tool_context),[{'role':'user','content':'Describe'}],flush_chars=1)
    with tool_context.database.transaction() as db:
        events=list(db.scalars(select(RunEvent).where(RunEvent.run_id==tool_context.run_id).order_by(RunEvent.sequence)))
    state=DraftState(run_id=tool_context.run_id)
    for event in events: state=reduce_draft(state,{'kind':event.kind,**event.payload})
    assert state.text=='Blue ' and not state.final


def test_final_unique_and_sse_drains_all_persisted_events(tool_context,media_platform):
    from fastapi.testclient import TestClient
    from workbench.agent.runs import complete,event
    from workbench.enterprise import create_enterprise_app
    database,settings,_,_,_,token,_=media_platform
    with database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        for _ in range(105): event(db,run.id,'draft_delta',{'draft_version':1,'text':'x'})
        complete(db,run,'answered',answer='verified',citations=[],stop='completed')
        complete(db,run,'answered',answer='duplicate',citations=[],stop='completed')
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        response=client.get(f'/api/runs/{tool_context.run_id}/events')
        assert response.status_code==200
        assert response.text.count('event: draft_delta')==105
        assert response.text.count('event: final')==1
        state=DraftState(run_id=tool_context.run_id)
        for block in response.text.strip().split('\n\n'):
            lines=block.splitlines()
            kind=next((line[7:] for line in lines if line.startswith('event: ')),None)
            payload=next((json.loads(line[6:]) for line in lines if line.startswith('data: ')),None)
            if payload:state=reduce_draft(state,{'kind':kind,**payload})
        assert state.final and state.text=='verified'
        cursor=state.sequence
        replay=client.get(f'/api/runs/{tool_context.run_id}/events',headers={'Last-Event-ID':str(cursor)})
        assert 'event: final' not in replay.text


def test_current_run_streams_then_structures_and_verifies(media_platform,monkeypatch):
    import re
    from fastapi.testclient import TestClient
    from workbench.agent.workflow import run_query
    from workbench.enterprise import create_enterprise_app
    database,settings,ids,_,_,token,original=media_platform
    for role in ['CHAT','VISION']:
        monkeypatch.setenv('WORKBENCH_'+role+'_BASE_URL','http://recorded.invalid/v1')
        monkeypatch.setenv('WORKBENCH_'+role+'_MODEL','recorded-'+role.lower())
    requests=[];real=httpx.Client
    def respond(request):
        body=json.loads(request.content);requests.append(body)
        content=body['messages'][-1]['content']
        if isinstance(content,list):
            asset=next(x['text'][10:] for x in content if x.get('type')=='text' and x['text'].startswith('asset_id: '))
            value={'observations':[{'asset_id':asset,'text':'Blue region','uncertainty':'medium'}]}
        elif body.get('stream'):
            return httpx.Response(200,headers={'content-type':'text/event-stream'},stream=RecordedStream())
        else:
            data=json.loads(content)
            if 'answer' in data:
                from workbench.tests.v3_fixtures import supported_payload
                value=supported_payload(data)
            else:
                assert data['draft_text']=='Blue region'
                eid=re.search(r'\[(V[a-z0-9]+)\]',data['context'])[1]
                value={'status':'answered','claims':[{'text':'Blue region','citations':[eid]}],'missing':[]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(value)}}]})
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token);client.headers['X-Requested-With']='GraphRAG'
        asset=client.post(f'/api/conversations/{ids["conversation"]}/attachments',files={'file':('x.png',original,'image/png')}).json()['asset_id']
        response=client.post('/api/runs',json={'question':'Describe image','kb_ids':[],'attachment_ids':[asset],
            'conversation_id':ids['conversation'],'request_key':'actual-stream-run','stream_answer':True,'config':{'mode':'bm25','verify':True}})
        assert response.status_code==202,response.text
        run_id=response.json()['run_id']
        monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
        run_query(database,settings,run_id)
        run=client.get('/api/runs/'+run_id).json()
        assert run['status']=='answered',run
        assert run['verification']['status']=='model_supported'
        assert len(requests)==4
        assert [c['purpose'] for c in run['usage']['calls']]==['read_image','answer_stream','answer_structure','verification']
        events=client.get('/api/runs/'+run_id+'/events').text
        assert 'event: draft_delta' in events and events.count('event: final')==1
        assert events.count('event: draft_reset')==2
        # Reloaded API state is final, never the provisional streamed text.
        assert run['answer'].startswith('Blue region [V')


def test_cancellation_after_first_chunk_suppresses_late_data(tool_context,monkeypatch):
    from workbench.agent.runs import require_run
    from workbench.domain.scope import ScopeError
    real=httpx.Client
    class CancelStream(httpx.SyncByteStream):
        def __iter__(self):
            yield frame('first')
            with tool_context.database.transaction() as db: db.get(QueryRun,tool_context.run_id).cancel_requested=True
            yield frame('must not appear')
            yield frame(finish='stop')
            yield b'data: [DONE]\n\n'
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(lambda request:httpx.Response(200,stream=CancelStream())),**kw))
    provider=provider_for(tool_context)
    def guard():
        with tool_context.database.transaction() as db:require_run(db,tool_context.run_id,tool_context.token)
    provider.guard=guard
    with pytest.raises(ScopeError,match='cancelled'):
        stream_draft(tool_context,provider,[{'role':'user','content':'Describe'}],flush_chars=1)
    with tool_context.database.transaction() as db:
        rows=list(db.scalars(select(RunEvent).where(RunEvent.run_id==tool_context.run_id)))
        assert 'must not appear' not in json.dumps([r.payload for r in rows])
        call=db.scalar(select(ModelCall).where(ModelCall.run_id==tool_context.run_id))
        assert call.status=='response_unknown'


@pytest.mark.parametrize('ending,code',[(b'', 'stream_response_unknown'),(frame(finish='length')+b'data: [DONE]\n\n','chat_output_truncated'),(b'data: nope\n\n','stream_invalid_delta')])
def test_incomplete_or_invalid_provider_stream_cannot_complete(tool_context,monkeypatch,ending,code):
    real=httpx.Client
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(lambda request:httpx.Response(200,content=frame('partial')+ending)),**kw))
    with pytest.raises(ModelError,match=code):list(provider_for(tool_context).stream_chat([{'role':'user','content':'x'}]))
    with tool_context.database.transaction() as db:
        assert db.scalar(select(ModelCall).where(ModelCall.run_id==tool_context.run_id)).status!='received'


def test_usage_only_terminal_frame_is_recorded(tool_context,monkeypatch):
    usage={'prompt_tokens':4,'completion_tokens':2,'total_tokens':6}
    content=frame('ok')+frame(finish='stop')+('data: '+json.dumps({'choices':[],'usage':usage})+'\n\n').encode()+b'data: [DONE]\n\n'
    real=httpx.Client
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(lambda request:httpx.Response(200,content=content)),**kw))
    deltas=list(provider_for(tool_context).stream_chat([{'role':'user','content':'x'}]))
    assert deltas[-1].usage==usage
    with tool_context.database.transaction() as db:
        assert db.scalar(select(ModelCall).where(ModelCall.run_id==tool_context.run_id)).details['usage']==usage


def test_reserved_structure_and_verification_cannot_be_spent_by_other_calls(tool_context):
    from workbench.agent.budget import reserve_attempt
    from workbench.storage.schema import uid
    with tool_context.database.transaction() as db:
        run=db.get(QueryRun,tool_context.run_id)
        run.config={**run.config,'stream_answer':True,'retrieval':{**run.config['retrieval'],'verify':True,'max_model_calls':3}}
    reserve_finalization(tool_context.database,tool_context.run_id,tool_context.token)
    def call(purpose):
        with tool_context.database.transaction() as db:
            reserve_attempt(db,tool_context.run_id,None,ModelCall(id=uid(),run_id=tool_context.run_id,purpose=purpose,
                config_fingerprint='fixture',request_hash=uid(),status='received',details={}))
    with pytest.raises(ModelError,match='model_call_budget_exceeded'):call('read_image')
    for purpose in ['answer_stream','answer_structure','verification']:call(purpose)
    with pytest.raises(ModelError,match='model_call_budget_exceeded'):call('answer_repair')
