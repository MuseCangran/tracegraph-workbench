"""Controlled decisions verify orchestration, not real model planning quality."""
import json
import pytest
from pydantic import ValidationError

from workbench.agent.controller import run_controller, revise_plan
from workbench.agent.tool_contracts import ActionDecision, EvidenceLedger, ToolResult
from workbench.domain.contracts import AgentConfig, RetrievalConfig
from workbench.tests.test_agent_media_tools import tool_context, media_platform


def decision(action,arguments=None,**extra):
    return ActionDecision(action=action,task_id='original',arguments=arguments or {},**extra)


def text_evidence():
    return {'evidence_id':'E1','source_kind':'text','chunk_id':'c1','document_name':'Synthetic',
        'excerpt':'Pump Z9 has a diagram','retrieval_text':'Pump Z9 has a diagram','spans':[],
        'retrieved_by':['bm25'],'asset_refs':['a1']}


def executor(calls):
    def execute(context,action):
        calls.append(action.name)
        evidence=text_evidence()
        if action.name=='read_image':
            evidence={**evidence,'evidence_id':'V1','source_kind':'image','chunk_id':None,'excerpt':'',
                'observations':[{'text':'Pump Z9 depends on Valve K2','method':'vision','uncertainty':'medium'}]}
        elif action.name=='search_graph':evidence={**evidence,'evidence_id':'E2','chunk_id':'c2','excerpt':'Valve K2 must be closed'}
        return ToolResult(tool_call_id=str(len(calls)),action_step=len(calls),evidence_ids=[evidence['evidence_id']],evidence=[evidence])
    return execute


def test_decisions_follow_evidence_and_image_does_not_increment_search_round(tool_context):
    tool_context.agent_config=AgentConfig()
    tool_context.question='Inspect Pump Z9';calls=[]
    actions=iter([decision('search_text',{'query':'Pump Z9'}),decision('read_image',{'asset_ids':['a1'],'question':'Read diagram'}),
        decision('search_graph',{'query':'Valve K2'},evidence_ids=['V1'],bound_terms=['Valve K2']),decision('answer')])
    state=run_controller(tool_context,decide=lambda context,ledger:next(actions),execute=executor(calls))
    assert calls==['search_text','read_image','search_graph']
    assert state.action_step==3 and state.retrieval_round==2
    assert state.stop_reason=='answer_ready'
    assert set(state.ledger.evidence_ids)=={'E1','V1','E2'}
    assert len(state.ledger.actions)==3


def test_text_sufficient_skips_vision(tool_context):
    tool_context.agent_config=AgentConfig();calls=[]
    actions=iter([decision('search_text',{'query':'Pump Z9'}),decision('answer')])
    state=run_controller(tool_context,decide=lambda *args:next(actions),execute=executor(calls))
    assert calls==['search_text'] and state.stop_reason=='answer_ready'


@pytest.mark.parametrize('actions,reason',[
    ([decision('search_text',{'query':'Pump'}),decision('search_text',{'query':'Pump'})],'repeated_action'),
    ([decision('search_text',{'query':'Pump'}),decision('search_text',{'query':'Z9'})],'no_new_evidence'),
    ([decision('read_image',{'asset_ids':['guessed'],'question':'Read'})],'unsupported_source'),
    ([decision('search_graph',{'query':'invented'},evidence_ids=['E1'],bound_terms=['invented'])],'unsupported_graph_binding'),
])
def test_stop_conditions_are_explicit(tool_context,actions,reason):
    tool_context.agent_config=AgentConfig();calls=[];iterator=iter(actions)
    state=run_controller(tool_context,decide=lambda *args:next(iterator),execute=executor(calls))
    assert state.stop_reason==reason


def test_action_limit_stops_without_extra_decision(tool_context):
    tool_context.agent_config=AgentConfig(max_actions=1);calls=[];decisions=[]
    def choose(*args):decisions.append(1);return decision('search_text',{'query':'Pump'})
    state=run_controller(tool_context,decide=choose,execute=executor(calls))
    assert state.stop_reason=='action_limit' and len(decisions)==1 and state.action_step==1


def test_plan_revision_retains_completed_actions():
    ledger=EvidenceLedger(actions=[{'task_id':'done','status':'ok','tool_call_id':'first'}],
        tasks=[{'task_id':'done','question_template':'Original','depends_on':[]}])
    updated=revise_plan(ledger,{'tasks':[{'task_id':'done','question_template':'Changed','depends_on':[]},
        {'task_id':'next','question_template':'Next','depends_on':['done']}]})
    assert updated.tasks[0]['question_template']=='Original'
    assert updated.actions==ledger.actions and len(updated.revisions)==1


def test_agent_limits_are_separate_from_legacy_round_contract():
    assert AgentConfig(profile='standard').max_search_rounds==4
    with pytest.raises(ValidationError):RetrievalConfig(profile='standard',max_rounds=4)
    with pytest.raises(ValidationError):AgentConfig(profile='fast',max_actions=5)
    from workbench.api.chat import Submit
    request=Submit(question='Inspect',kb_ids=['k'],request_key='agent-req',engine='agent-v1',agent_config={'profile':'standard'})
    assert request.agent_config.max_actions==8


@pytest.mark.parametrize("stream",[False,True])
def test_agent_engine_runs_decisions_and_tools_in_current_api(media_platform,monkeypatch,stream):
    import httpx,re
    from fastapi.testclient import TestClient
    from workbench.agent.workflow import run_query
    from workbench.enterprise import create_enterprise_app
    database,settings,ids,_,_,token,original=media_platform
    for role in ['CHAT','VISION']:
        monkeypatch.setenv('WORKBENCH_'+role+'_BASE_URL','http://recorded.invalid/v1')
        monkeypatch.setenv('WORKBENCH_'+role+'_MODEL','fixture-'+role)
    real=httpx.Client;requests=[]
    def respond(request):
        body=json.loads(request.content);requests.append(body);content=body['messages'][-1]['content']
        if isinstance(content,list):
            asset=next(x['text'][10:] for x in content if x.get('type')=='text' and x['text'].startswith('asset_id: '))
            result={'observations':[{'asset_id':asset,'text':'Blue image','uncertainty':'low'}]}
        elif body.get('stream'):
            from workbench.tests.test_agent_streaming import RecordedStream
            return httpx.Response(200,stream=RecordedStream())
        else:
            data=json.loads(content)
            if 'answer' in data:
                from workbench.tests.v3_fixtures import supported_payload
                result=supported_payload(data)
            elif 'ledger' in data:
                result=decision('read_image',{'asset_ids':data['attachment_ids'],'question':'Describe'}) if not data['ledger']['evidence_ids'] else decision('answer')
                result=result.model_dump(mode='json')
            else:
                eid=re.search(r'\[(V[a-z0-9]+)\]',data['context'])[1]
                result={'status':'answered','claims':[{'text':'Blue image','citations':[eid]}],'missing':[]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(result)}}]})
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token);client.headers['X-Requested-With']='GraphRAG'
        asset=client.post(f'/api/conversations/{ids["conversation"]}/attachments',files={'file':('image.png',original,'image/png')}).json()['asset_id']
        response=client.post('/api/runs',json={'question':'Describe','conversation_id':ids['conversation'],'attachment_ids':[asset],
            'request_key':'agent-production','engine':'agent-v1','agent_config':{'profile':'fast'},'stream_answer':stream,'config':{'mode':'bm25','verify':stream}})
        assert response.status_code==202,response.text
        rid=response.json()['run_id']
        monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
        run_query(database,settings,rid)
        run=client.get('/api/runs/'+rid).json()
        assert run['status']=='answered',run
        assert run['verification']['final_claims'][0]['text']=='Blue image'
        assert [c['purpose'] for c in run['usage']['calls']]==['agent_decision','read_image','agent_decision']+(['answer_stream','answer_structure','verification'] if stream else ['answer'])
        assert run['usage']['tool_calls']==1
        assert client.get(f'/api/runs/{rid}/sources/{run["citations"][0]}').status_code==200


def test_capabilities_use_published_specialized_names(tool_context,media_platform):
    from workbench.agent.controller import available_tool_names
    from workbench.storage.schema import IndexRevision
    ids=media_platform[2]
    config=RetrievalConfig(mode='bm25',graph_strategy='og_domain',selection_strategy='og_budgeted')
    with tool_context.database.transaction() as db:
        db.get(IndexRevision,ids['r1']).manifest={'capabilities':['text_hybrid','grounded_facts','grounded_relations','association_graph']}
        names=available_tool_names(db,tool_context.scope,config,{'chat':'key'})
    assert 'search_graph' in names and 'search_text' in names and 'read_image' not in names


@pytest.mark.parametrize('invalid_twice',[False,True])
def test_decision_format_repair_is_once_and_metered(tool_context,monkeypatch,invalid_twice):
    import httpx
    from workbench.models.providers import Provider,ProviderConfig
    from workbench.storage.schema import ModelCall
    from sqlalchemy import select
    tool_context.agent_config=AgentConfig(profile='fast');calls=[];real=httpx.Client
    def respond(request):
        calls.append(1)
        value='not JSON' if len(calls)==1 or invalid_twice else decision('stop',reason_summary='no_sources').model_dump_json()
        return httpx.Response(200,json={'choices':[{'message':{'content':value}}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    tool_context.provider=lambda role:Provider(ProviderConfig('chat','http://recorded.invalid/v1','fixture'),tool_context.database,run_id=tool_context.run_id)
    state=run_controller(tool_context)
    assert state.stop_reason==('decision_format_invalid' if invalid_twice else 'no_sources')
    assert len(calls)==2 and state.action_step==0
    with tool_context.database.transaction() as db:
        purposes=[c.purpose for c in db.scalars(select(ModelCall).where(ModelCall.run_id==tool_context.run_id))]
    assert purposes==['agent_decision','agent_decision_repair']


def test_controller_restores_executed_actions_after_interruption(tool_context):
    tool_context.agent_config=AgentConfig();calls=[]
    def crash_after_first(context,ledger):
        if ledger.evidence_ids:raise RuntimeError('simulated process loss')
        return decision('search_text',{'query':'Pump'})
    with pytest.raises(RuntimeError,match='simulated'):
        run_controller(tool_context,decide=crash_after_first,execute=executor(calls))
    state=run_controller(tool_context,decide=lambda *args:decision('answer'),execute=executor(calls))
    assert state.ledger.evidence_ids==['E1'] and calls==['search_text']
    assert state.action_step==1 and state.stop_reason=='answer_ready'


def test_model_budget_stop_retains_existing_evidence(tool_context):
    from workbench.models.providers import ModelError
    tool_context.agent_config=AgentConfig();calls=[]
    def choose(context,ledger):
        if ledger.evidence_ids:raise ModelError('model_call_budget_exceeded')
        return decision('search_text',{'query':'Pump'})
    state=run_controller(tool_context,decide=choose,execute=executor(calls))
    assert state.ledger.evidence_ids==['E1'] and state.stop_reason=='model_call_budget_exceeded'


def test_restored_graph_step_receives_prior_search_hits(tool_context):
    tool_context.agent_config=AgentConfig()
    def retrieve(context,action):
        return ToolResult(tool_call_id='t1',evidence_ids=['E1'],evidence=[text_evidence()],data={'hits':[{'chunk_id':'c1'}]})
    def interrupted(context,ledger):
        if ledger.evidence_ids:raise RuntimeError('lost')
        return decision('search_text',{'query':'Pump'})
    with pytest.raises(RuntimeError):run_controller(tool_context,decide=interrupted,execute=retrieve)
    choices=iter([decision('search_graph',{'query':'Pump Z9'},evidence_ids=['E1'],bound_terms=['Pump Z9']),decision('answer')])
    def graph(context,action):
        assert context.seed_hits==[{'chunk_id':'c1'}]
        return ToolResult(tool_call_id='g',evidence_ids=['E2'],evidence=[{**text_evidence(),'chunk_id':'c2','evidence_id':'E2'}])
    state=run_controller(tool_context,decide=lambda *args:next(choices),execute=graph)
    assert state.retrieval_round==2


def test_standard_agent_can_search_four_rounds_without_relaxing_legacy(tool_context):
    tool_context.agent_config=AgentConfig(profile='standard');rounds=[]
    choices=iter([decision('search_text',{'query':f'Query {i}'}) for i in range(4)]+[decision('answer')])
    def search(context,action):
        rounds.append(context.retrieval_round)
        e={**text_evidence(),'chunk_id':f'c{len(rounds)}','evidence_id':f'E{len(rounds)}'}
        return ToolResult(tool_call_id=str(len(rounds)),evidence_ids=[e['evidence_id']],evidence=[e])
    state=run_controller(tool_context,decide=lambda *args:next(choices),execute=search)
    assert rounds==[1,2,3,4] and state.stop_reason=='answer_ready'
    assert tool_context.config.max_rounds==2
