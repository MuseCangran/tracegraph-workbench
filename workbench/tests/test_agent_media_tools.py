"""Offline tool integration with real SQLite/assets and recorded provider payloads."""
import base64
import hashlib
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from workbench.agent.tool_contracts import RunContext
from workbench.agent.tools import execute_tool
from workbench.domain.contracts import QueryScope, RetrievalConfig
from workbench.domain.media import TableCell, TableEvidence
from workbench.enterprise import create_enterprise_app
from workbench.storage.schema import QueryRun, RunEvent, TableRecord, uid
from workbench.tests.test_media_contracts import media_platform


class RecordedVision:
    config = SimpleNamespace(kind='vision', key='recorded-vision-v1')
    def __init__(self, run_id):
        self.run_id = run_id
        self.requests = []
    def chat(self, messages, purpose, json_mode):
        self.requests.append(messages)
        ids = [x['text'][10:] for x in messages[1]['content'] if x.get('type') == 'text' and x['text'].startswith('asset_id: ')]
        return json.dumps({'observations': [{'asset_id': x, 'text': 'Blue region', 'uncertainty': 'medium'} for x in ids]})


@pytest.fixture
def tool_context(media_platform):
    database, settings, ids, *_ = media_platform
    run_id = uid()
    scope = QueryScope(user_id=ids['alice'], revisions={ids['kb']: ids['r1']}, permission_epochs={ids['kb']: 0})
    config = RetrievalConfig(mode='bm25', graph=False, rewrite=False, followup=False, rerank=False, verify=False)
    with database.transaction() as db:
        db.add(QueryRun(id=run_id, user_id=ids['alice'], conversation_id=ids['conversation'], request_key=run_id,
            question='Read sources', scope=scope.model_dump(), config={'retrieval':config.model_dump()}, status='running', lease_token='tool-test'))
    provider = RecordedVision(run_id)
    return RunContext(database=database, settings=settings, run_id=run_id, token='tool-test', scope=scope,
        config=config, deadline=time.time()+120, provider=lambda role: provider)


def test_two_images_send_original_bytes_and_sources_resolve(tool_context, media_platform):
    database, settings, ids, _, put, token, original = media_platform
    assets = [put(), put()]
    result = execute_tool(tool_context, {'name':'read_image', 'asset_ids':[a.asset_id for a in assets], 'question':'Compare', 'task_id':'t1'})
    assert result.status == 'ok'
    assert len(result.evidence_ids) == 2
    request = tool_context.provider('vision').requests[0]
    blobs = [base64.b64decode(x['image_url']['url'].split(',')[1]) for x in request[1]['content'] if x['type']=='image_url']
    assert [hashlib.sha256(x).hexdigest() for x in blobs] == [a.sha256 for a in assets]
    assert result.observations[0].method == 'vision'
    assert result.observations[0].uncertainty == 'medium'
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        source=client.get(f'/api/runs/{tool_context.run_id}/sources/{result.evidence_ids[0]}')
        assert source.status_code==200, source.text
        payload=source.json()
        assert payload['source_kind']=='image'
        assert payload['excerpt']==''  # generated interpretation is not original text
        assert payload['observations'][0]['text']=='Blue region'
        assert client.get(payload['media_url']).content==original
    with database.transaction() as db:
        events=list(db.scalars(select(RunEvent).where(RunEvent.run_id==tool_context.run_id)))
        assert [e.kind for e in events]==['tool_started','tool_result']
        assert events[-1].payload['tool_call_id']==result.tool_call_id


@pytest.mark.parametrize('bad', ['version','region','unknown','identity','regions_length'])
def test_reject_before_model(tool_context,media_platform,bad):
    put=media_platform[4]
    asset=put(2 if bad=='version' else 1)
    action={'name':'read_image','asset_ids':[asset.asset_id],'question':'Inspect','task_id':'t1'}
    if bad=='region': action['regions']=[[0,0,11,20]]
    if bad=='regions_length': action['regions']=[[0,0,2,2],[0,0,2,2]]
    if bad=='unknown': action['asset_ids']=['missing']
    if bad=='identity': action['user_id']='someone-else'
    result=execute_tool(tool_context,action)
    assert result.status in {'error','unavailable'}
    assert result.stop_reason
    assert not tool_context.provider('vision').requests


def add_table(platform, values):
    database,_,ids,*_=platform
    table=TableEvidence(table_id=uid(),document_version_id=ids['v1'],content_revision_id=ids['c1'],
        locator={'kind':'docx','element_id':'table-1','ordinal':1},headers=['Latency'],
        cells=[TableCell(address='A1',value='Latency')]+[TableCell(address=f'A{i+2}',value=x) for i,x in enumerate(values)])
    with database.transaction() as db:
        db.add(TableRecord(id=table.table_id,document_version_id=table.document_version_id,content_revision_id=table.content_revision_id,payload=table.model_dump()))
    return table


def test_table_sum_has_units_cells_and_source_api(tool_context,media_platform):
    table=add_table(media_platform,['10 ms','20 ms'])
    result=execute_tool(tool_context,{'name':'query_table','table_id':table.table_id,'columns':['A'],'operation':'sum'})
    assert result.status=='ok'
    assert result.data['value']=='30' and result.data['unit']=='ms'
    assert [c['address'] for c in result.data['cells']]==['A2','A3']
    database,settings,_,_,_,token,_=media_platform
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        response=client.get(f'/api/runs/{tool_context.run_id}/sources/{result.evidence_ids[0]}')
        assert response.status_code==200,response.text
        assert response.json()['table_result']==result.data


@pytest.mark.parametrize('values,reason',[(['10 ms','20 s'],'mixed_units'),(['10','20'],'missing_unit'),(['10 ms',None],'unknown_cell_value')])
def test_table_never_silently_combines_unknown_units(tool_context,media_platform,values,reason):
    table=add_table(media_platform,values)
    result=execute_tool(tool_context,{'name':'query_table','table_id':table.table_id,'columns':['A'],'operation':'sum'})
    assert result.status=='error' and result.stop_reason==reason


def test_budget_and_invalid_operation_are_traced(tool_context,media_platform):
    tool_context.config=tool_context.config.model_copy(update={'max_tool_calls':1})
    action={'name':'read_image','asset_ids':[media_platform[4]().asset_id],'question':'Inspect','task_id':'t1'}
    assert execute_tool(tool_context,action).status=='ok'
    result=execute_tool(tool_context,action)
    assert result.status=='error' and result.stop_reason=='tool_budget_exceeded'
    assert len(tool_context.provider('vision').requests)==1
    invalid=execute_tool(tool_context,{'name':'query_table','table_id':'x','operation':'__import__("os")'})
    assert invalid.status=='error' and invalid.stop_reason=='invalid_tool_arguments'


def test_current_run_executes_attachment_vision_and_answer(media_platform,monkeypatch):
    import httpx
    import re
    from workbench.agent.workflow import run_query
    database,settings,ids,_,_,token,original=media_platform
    for role in ['CHAT','VISION']:
        monkeypatch.setenv('WORKBENCH_'+role+'_BASE_URL','http://recorded.invalid/v1')
        monkeypatch.setenv('WORKBENCH_'+role+'_MODEL','recorded-'+role.lower())
    requests=[]
    real_client=httpx.Client
    def respond(request):
        payload=json.loads(request.content);requests.append(payload)
        content=payload['messages'][-1]['content']
        if isinstance(content,list):
            ids_=[x['text'][10:] for x in content if x.get('type')=='text' and x['text'].startswith('asset_id: ')]
            body={'observations':[{'asset_id':a,'text':'Blue region','uncertainty':'medium'} for a in ids_]}
        else:
            data=json.loads(content)
            assert 'Blue region' in data['context']
            assert 'vision' in data['context'] and 'medium' in data['context']
            eid=re.search(r'\[(V[a-z0-9]+)\]',data['context'])[1]
            body={'status':'answered','claims':[{'text':'Blue region','citations':[eid]}],'missing':[]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(body)}}]})
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token);client.headers['X-Requested-With']='GraphRAG'
        asset=client.post(f'/api/conversations/{ids["conversation"]}/attachments',files={'file':('x.png',original,'image/png')}).json()['asset_id']
        response=client.post('/api/runs',json={'question':'Describe image','kb_ids':[],'attachment_ids':[asset],
            'conversation_id':ids['conversation'],'request_key':'actual-media-run','config':{'mode':'bm25'}})
        assert response.status_code==202,response.text
        rid=response.json()['run_id']
        monkeypatch.setattr(httpx,'Client',lambda **kw:real_client(transport=httpx.MockTransport(respond),**kw))
        run_query(database,settings,rid)
        run=client.get('/api/runs/'+rid).json()
        assert run['status']=='answered',run
        assert len(requests)==2 and requests[0]['model']=='recorded-vision'
        assert len(run['usage']['calls'])==2 and run['usage']['tool_calls']==1
        assert client.get(f'/api/runs/{rid}/sources/{run["citations"][0]}').status_code==200


def test_explicit_table_action_in_submit_is_validated():
    from workbench.api.chat import Submit
    request=Submit(question='Sum latency',kb_ids=['kb'],request_key='table-request',source_actions=[
        {'name':'query_table','table_id':'table','columns':['A'],'operation':'sum'}])
    assert request.source_actions[0].operation=='sum'


def test_crop_payload_and_unknown_provider_are_recorded(tool_context,media_platform):
    import io
    from PIL import Image
    asset=media_platform[4]()
    result=execute_tool(tool_context,{'name':'read_image','asset_ids':[asset.asset_id],'regions':[[1,2,6,12]],'question':'Inspect','task_id':'t'})
    assert result.status=='ok'
    block=tool_context.provider('vision').requests[-1][1]['content'][-1]
    assert Image.open(io.BytesIO(base64.b64decode(block['image_url']['url'].split(',')[1]))).size==(5,10)
    assert result.observations[0].region.bbox==(1,2,6,12)
    def fail(*a,**kw): raise TimeoutError('private provider details')
    tool_context.provider('vision').chat=fail
    result=execute_tool(tool_context,{'name':'read_image','asset_ids':[asset.asset_id],'question':'Inspect','task_id':'t'})
    assert result.status=='error' and result.stop_reason=='TimeoutError'
    assert 'private' not in result.model_dump_json()


def test_csv_uses_native_cells_and_header_units(tool_context,media_platform):
    from workbench.ingestion.documents import parse_csv
    from workbench.storage.schema import ContentBlock
    database,_,ids,*_=media_platform
    blocks=parse_csv(b'Name,Latency (ms)\n"a | b",10\nc,20\n')
    with database.transaction() as db:
        for index,block in enumerate(blocks):
            row=ContentBlock(id=uid(),document_version_id=ids['v1'],content_revision_id=ids['c1'],ordinal=index,
                kind=block.kind,text=block.text,locator=block.source_locator,heading_path=[])
            db.add(row)
            if index==0: table_id=row.id
    result=execute_tool(tool_context,{'name':'query_table','table_id':table_id,'columns':['B'],'operation':'sum'})
    assert result.status=='ok',result
    assert result.data['value']=='30' and result.data['unit']=='ms'
    select_result=execute_tool(tool_context,{'name':'query_table','table_id':table_id,'columns':['A'],
        'filters':[{'column':'A','value':'a | b'}],'operation':'select'})
    assert select_result.data['cells'][0]['value']=='a | b'
    assert select_result.data['cells'][0]['address']=='A2'


def test_revocation_during_vision_discards_output(tool_context,media_platform):
    from workbench.storage.schema import KnowledgeBase,RunEvidence
    database,_,ids,_,put,*_=media_platform
    action={'name':'read_image','asset_ids':[put().asset_id],'question':'Inspect','task_id':'t'}
    provider=tool_context.provider('vision');original=provider.chat
    def revoke(*a,**kw):
        value=original(*a,**kw)
        with database.transaction() as db: db.get(KnowledgeBase,ids['kb']).permission_epoch+=1
        return value
    provider.chat=revoke
    result=execute_tool(tool_context,action)
    assert result.status=='unavailable' and result.stop_reason=='scope_invalid'
    with database.transaction() as db:
        assert not list(db.scalars(select(RunEvidence).where(RunEvidence.run_id==tool_context.run_id)))


def test_read_source_rehydrates_and_search_adapter_errors_are_uniform(tool_context,media_platform):
    asset=media_platform[4]()
    image=execute_tool(tool_context,{'name':'read_image','asset_ids':[asset.asset_id],'question':'Inspect','task_id':'t'})
    read=execute_tool(tool_context,{'name':'read_source','evidence_id':image.evidence_ids[0]})
    assert read.status=='ok' and read.evidence_ids==image.evidence_ids
    def fail(*args): raise RuntimeError('private backend address')
    tool_context.search_graph=fail
    result=execute_tool(tool_context,{'name':'search_graph','query':'fault','task_id':'t'})
    assert result.status=='error' and result.stop_reason=='RuntimeError'


def test_table_stale_version_rejected(tool_context,media_platform):
    table=add_table(media_platform,['10 ms','20 ms'])
    from workbench.domain.contracts import QueryScope
    ids=media_platform[2]
    tool_context.scope=tool_context.scope.model_copy(update={'revisions':{ids['kb']:ids['r2']}})
    with media_platform[0].transaction() as db: db.get(QueryRun,tool_context.run_id).scope=tool_context.scope.model_dump()
    result=execute_tool(tool_context,{'name':'query_table','table_id':table.table_id,'columns':['A'],'operation':'sum'})
    assert result.status=='unavailable' and result.stop_reason=='source_unavailable'


@pytest.mark.parametrize('kind',['image','text','table'])
def test_kb_run_tools_are_connected_to_real_retrieval(media_platform,monkeypatch,tmp_path,kind):
    import httpx
    import re
    from workbench.agent.workflow import run_query
    from workbench.retrieval.lance import LanceStore
    from workbench.storage.schema import ContentBlock,Chunk,RevisionChunk,KnowledgeBase
    database,settings,ids,_,put,token,_=media_platform
    for role in ['CHAT','VISION']:
        monkeypatch.setenv('WORKBENCH_'+role+'_BASE_URL','http://recorded.invalid/v1')
        monkeypatch.setenv('WORKBENCH_'+role+'_MODEL','recorded-'+role.lower())
    monkeypatch.setenv('WORKBENCH_INDEX_ROOT',str(tmp_path/'index'))
    asset=put(); table=add_table(media_platform,['10 ms','20 ms'])
    block_id,chunk_id=uid(),uid();text='Device Blue status diagram latency'
    with database.transaction() as db:
        db.add(ContentBlock(id=block_id,document_version_id=ids['v1'],content_revision_id=ids['c1'],ordinal=0,
            kind='image',text=text,locator={'asset_id':asset.asset_id},heading_path=[]));db.flush()
        db.add(Chunk(id=chunk_id,document_version_id=ids['v1'],content_revision_id=ids['c1'],ordinal=0,text=text,
            retrieval_text=text,source_spans=[{'block_id':block_id,'start':0,'end':len(text)}]));db.flush()
        db.add(RevisionChunk(revision_id=ids['r1'],chunk_id=chunk_id))
        db.get(KnowledgeBase,ids['kb']).active_index_revision_id=ids['r1']
    LanceStore(tmp_path/'index').build(ids['r1'],[{'id':chunk_id,'kb_id':ids['kb'],'revision':ids['r1'],'text':text,'vector':[1.,0.]}])
    requests=[];real_client=httpx.Client
    def respond(request):
        payload=json.loads(request.content);requests.append(payload)
        content=payload['messages'][-1]['content']
        if isinstance(content,list):
            body={'observations':[{'asset_id':asset.asset_id,'text':'Blue region','uncertainty':'medium'}]}
        else:
            context=json.loads(content)['context']
            prefix={'image':'V','text':'E','table':'T'}[kind]
            eid=re.search(r'\[('+prefix+r'[a-z0-9]+)\]',context)[1]
            if kind=='table': assert '30' in context and 'ms' in context
            body={'status':'answered','claims':[{'text':'Observed source','citations':[eid]}],'missing':[]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(body)}}]})
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token);client.headers['X-Requested-With']='GraphRAG'
        body={'question':'Device diagram' if kind=='image' else 'Device status','kb_ids':[ids['kb']],
            'request_key':'kb-source-'+kind,'config':{'mode':'bm25'}}
        if kind=='table':body['source_actions']=[{'name':'query_table','table_id':table.table_id,'columns':['A'],'operation':'sum'}]
        response=client.post('/api/runs',json=body);assert response.status_code==202,response.text
        run_id=response.json()['run_id']
        monkeypatch.setattr(httpx,'Client',lambda **kw:real_client(transport=httpx.MockTransport(respond),**kw))
        run_query(database,settings,run_id)
        run=client.get('/api/runs/'+run_id).json()
        assert run['status']=='answered',run
        assert len(requests)==(2 if kind=='image' else 1)
        assert client.get(f'/api/runs/{run_id}/sources/{run["citations"][0]}').status_code==200
        with database.transaction() as db:
            tools=[e.payload['tool'] for e in db.scalars(select(RunEvent).where(RunEvent.run_id==run_id,RunEvent.kind=='tool_started').order_by(RunEvent.sequence))]
        assert tools==['search_text']+({'image':['read_image'],'text':[],'table':['query_table']}[kind])


def test_atomic_group_selection_keeps_distinct_image_observations(tool_context,media_platform):
    from workbench.domain.contracts import Evidence
    from workbench.retrieval.group_selector import select_groups
    assets=[media_platform[4](),media_platform[4]()]
    result=execute_tool(tool_context,{'name':'read_image','asset_ids':[a.asset_id for a in assets],'question':'Compare','task_id':'t'})
    evidence=[Evidence.model_validate(e) for e in result.evidence]
    bundle=select_groups(evidence,[],6000,'og_budgeted')
    assert set(bundle.evidence_ids)==set(result.evidence_ids)
    assert bundle.sent_text.count('Blue region')==2
    assert 'uncertainty=medium' in bundle.sent_text


def test_hybrid_retains_existing_two_channel_budget(tool_context):
    tool_context.config=tool_context.config.model_copy(update={'max_tool_calls':2,'mode':'hybrid'})
    tool_context.search_text=lambda query,round: []
    tool_context.tool_cost=2
    first=execute_tool(tool_context,{'name':'search_text','query':'a','task_id':'t'})
    second=execute_tool(tool_context,{'name':'search_text','query':'b','task_id':'t'})
    assert first.status=='ok'
    assert second.stop_reason=='tool_budget_exceeded'
