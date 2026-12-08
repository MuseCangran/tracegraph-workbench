"""RED→GREEN regressions for the independent final review; no live services/models."""
import io,json,sys
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_agent_media_tools import tool_context


def test_planner_bounds_normal_top20_without_losing_tool_bindings(tool_context,monkeypatch):
    import httpx
    from workbench.agent.controller import decide_next
    from workbench.agent.tool_contracts import EvidenceLedger
    from workbench.domain.contracts import AgentConfig
    from workbench.models.providers import Provider,ProviderConfig
    from workbench.models.workload import request_measurement
    requests=[];real=httpx.Client
    def respond(request):
        payload=json.loads(request.content);requests.append(payload)
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps({'action':'read_image','task_id':'original','arguments':{'asset_ids':['asset19'],'question':'Inspect'}})}}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    provider=Provider(ProviderConfig('chat','http://fixture.invalid/v1','fixture',max_input_bytes=24000),tool_context.database,run_id=tool_context.run_id)
    tool_context.provider=lambda role:provider;tool_context.agent_config=AgentConfig();tool_context.question='Find the diagram'
    rows=[{'evidence_id':f'E{i}','source_kind':'text','excerpt':'x'*1000,'retrieval_text':'x'*1000,'asset_refs':[f'asset{i}'],
        'spans':[{'block_id':f'b{i}','kind':'table','locator':{'table_id':f'table{i}'}}]} for i in range(20)]
    decision=decide_next(tool_context,EvidenceLedger(evidence=rows,evidence_ids=[r['evidence_id'] for r in rows]))
    assert decision.action=='read_image' and len(requests)==1
    assert request_measurement(requests[0])['text_input_bytes']<=24000
    user=json.loads(requests[0]['messages'][1]['content'])
    assert set(user['ledger']['evidence_ids'])=={f'E{i}' for i in range(20)}
    assert 'asset19' in requests[0]['messages'][1]['content'] and 'table19' in requests[0]['messages'][1]['content']


def test_ingestion_ocr_provenance_reaches_context_and_source_api(media_platform,monkeypatch):
    from workbench.ingestion.media_parser import parse_media,ParseContext
    from workbench.ingestion.content import persist_content
    from workbench.domain.evidence import hydrate
    from workbench.domain.contracts import QueryScope,RetrievalConfig
    from workbench.retrieval.context import build_context
    from workbench.storage.schema import DocumentVersion,RevisionDocument,RevisionChunk,Chunk,QueryRun,RunEvidence,uid
    from fastapi.testclient import TestClient
    from workbench.enterprise import create_enterprise_app
    database,settings,ids,_,_,token,image=media_platform
    monkeypatch.setattr('workbench.ingestion.media_parser._ocr',lambda *a:('Possible 20 ms','fixture_uncertainty'))
    parsed=parse_media(image,'image/png',ParseContext(document_version_id=ids['v1']))
    # Publication eligibility is separate; make this deliberately reviewed parser fixture complete.
    parsed=parsed.model_copy(update={'status':'complete'})
    scope=QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0})
    rid=uid()
    with database.transaction() as db:
        db.info['asset_root']=settings.asset_root
        version=db.get(DocumentVersion,ids['v1']);revision=persist_content(db,version,parsed,limit=1000)
        db.get(RevisionDocument,(ids['r1'],ids['doc'])).content_revision_id=revision.id
        chunk=db.scalar(select(Chunk).where(Chunk.content_revision_id==revision.id));db.add(RevisionChunk(revision_id=ids['r1'],chunk_id=chunk.id));db.flush()
        evidence=hydrate(db,scope,chunk.id,ids['kb'],['bm25'])
        text=build_context([evidence],6000).sent_text
        assert 'Derived ocr' in text and 'uncertainty=unknown' in text
        assert evidence.observations and evidence.observations[0]['method']=='ocr'
        db.add(QueryRun(id=rid,user_id=ids['alice'],conversation_id=ids['conversation'],request_key=rid,question='q',scope=scope.model_dump(),config={'retrieval':RetrievalConfig().model_dump()}));db.flush()
        db.add(RunEvidence(run_id=rid,evidence_id=evidence.evidence_id,payload=evidence.model_dump(),origin='retrieved'))
    with TestClient(create_enterprise_app(settings,database)) as client:
        client.cookies.set('graphrag_session',token)
        response=client.get(f'/api/runs/{rid}/sources/{evidence.evidence_id}')
        assert response.status_code==200 and 'Derived ocr' in response.json()['display_text']


def test_docx_table_cell_picture_is_retained_with_a_native_locator():
    from docx import Document
    from PIL import Image
    from workbench.ingestion.office import parse_office,DOCX
    from workbench.ingestion.media_parser import ParseContext
    document=Document();cell=document.add_table(rows=1,cols=1).cell(0,0)
    png=io.BytesIO();Image.new('RGB',(20,10),'blue').save(png,format='PNG');png.seek(0)
    cell.paragraphs[0].add_run().add_picture(png)
    data=io.BytesIO();document.save(data)
    parsed=parse_office(data.getvalue(),DOCX,ParseContext(document_version_id='v'))
    assert len(parsed.assets)==1 and parsed.assets[0].locator.kind=='docx'
    assert 'cell-A1' in parsed.assets[0].locator.element_id
    assert any(b.kind=='image' for b in parsed.blocks)


def test_failed_index_cleanup_preserves_reusable_content_media(media_platform):
    from workbench.ingestion.cleanup import cleanup_media_version
    from workbench.media.store import get_asset
    from workbench.storage.schema import DocumentVersion,IndexRevision,MediaAsset
    database,settings,ids,scope,put,_,_=media_platform;asset=put()
    with database.transaction() as db:
        db.info['asset_root']=settings.asset_root
        version=db.get(DocumentVersion,ids['v1']);version.status='parsed';version.content_revision_id=ids['c1']
        db.get(IndexRevision,ids['r1']).status='failed';db.flush()
        assert cleanup_media_version(db,ids['v1'],excluding_revision=ids['r1'])==0
        assert db.get(MediaAsset,asset.asset_id).deleted_at is None
        db.get(IndexRevision,ids['r1']).status='ready';db.flush()
        assert get_asset(db,scope(),asset.asset_id).asset_id==asset.asset_id


@pytest.mark.parametrize('rewrite',[False,True])
@pytest.mark.parametrize('revoked',[False,True])
def test_agent_followup_uses_reauthorized_history(media_platform,monkeypatch,rewrite,revoked):
    import httpx
    from workbench.models.providers import ProviderConfig
    from workbench.domain.contracts import QueryScope,RetrievalConfig,AgentConfig
    from workbench.storage.schema import QueryRun,Turn,uid
    from workbench.agent.workflow import run_query
    database,settings,ids,*_=media_platform
    monkeypatch.setenv('WORKBENCH_CHAT_BASE_URL','http://fixture.invalid/v1');monkeypatch.setenv('WORKBENCH_CHAT_MODEL','fixture')
    scope=QueryScope(user_id=ids['alice'],revisions={ids['kb']:ids['r1']},permission_epochs={ids['kb']:0})
    config=RetrievalConfig(mode='bm25',rewrite=rewrite);rid=uid();prior=uid()
    with database.transaction() as db:
        db.add(QueryRun(id=prior,user_id=ids['alice'],conversation_id=ids['conversation'],request_key=prior,question='PUMP_Z9_MARKER',answer='Earlier answer',status='answered',scope=scope.model_copy(update={'permission_epochs':{ids['kb']:-1}}).model_dump() if revoked else scope.model_dump(),config={'retrieval':config.model_dump()}));db.flush()
        db.add(Turn(conversation_id=ids['conversation'],position=1,run_id=prior))
        from workbench.storage.schema import Conversation
        db.get(Conversation,ids['conversation']).next_position=2
        db.add(QueryRun(id=rid,user_id=ids['alice'],conversation_id=ids['conversation'],request_key=rid,question='What about its reset?',scope=scope.model_dump(),config={
            'retrieval':config.model_dump(),'engine':'agent-v1','agent_config':AgentConfig().model_dump(),'providers':{'chat':ProviderConfig.from_env('chat').key}}))
    real=httpx.Client;requests=[]
    def respond(request):
        body=json.loads(request.content);requests.append(body);data=json.loads(body['messages'][-1]['content'])
        value='What about its reset?' if 'ledger' not in data else json.dumps({'action':'stop','task_id':'original','reason_summary':'fixture_stop'})
        return httpx.Response(200,json={'choices':[{'message':{'content':value}}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    run_query(database,settings,rid)
    assert requests
    assert any('PUMP_Z9_MARKER' in json.dumps(r) for r in requests)==(not revoked)
    planner=json.loads(next(r for r in requests if 'ledger' in r['messages'][-1]['content'])['messages'][-1]['content'])
    assert ('PUMP_Z9_MARKER' in json.dumps(planner))==(not revoked)


def test_cleanup_failure_does_not_starve_dispatcher(media_platform,monkeypatch):
    import workbench.workers.dispatch as dispatch
    import workbench.agent.runs as runs
    database,settings,*_=media_platform;calls=[]
    monkeypatch.setattr(dispatch.Settings,'from_env',lambda:settings);monkeypatch.setattr(dispatch,'Database',lambda *a:database)
    monkeypatch.setattr('workbench.runtime.admission.heartbeat',lambda *a:None)
    def fail(*a):calls.append('cleanup_failed');raise PermissionError('synthetic denied file')
    monkeypatch.setattr('workbench.ingestion.cleanup.cleanup_session_assets',fail)
    monkeypatch.setattr(dispatch,'recover_expired',lambda *a:calls.append('recover'))
    monkeypatch.setattr(dispatch,'recover_queued',lambda *a:calls.append('queued'))
    monkeypatch.setattr(dispatch,'dispatch_once',lambda *a:calls.append('ingestion'))
    monkeypatch.setattr(runs,'dispatch_runs',lambda *a:calls.append('query'))
    monkeypatch.setitem(sys.modules,'workbench.workers.celery_app',SimpleNamespace(ingest=None,query=None,ragas=None))
    monkeypatch.setattr(dispatch.time,'sleep',lambda *a:(_ for _ in ()).throw(StopIteration()))
    with pytest.raises((StopIteration,RuntimeError)):dispatch.main()
    assert calls==['cleanup_failed','recover','queued','ingestion','query']


def test_evaluation_groups_share_the_same_actual_context_budget():
    from workbench.evaluation.agent_portfolio import variant_policy
    from workbench.retrieval.context import build_context,build_flat_context
    from workbench.retrieval.group_selector import select_groups
    from workbench.tests.test_specialized import ev
    from workbench.domain.knowledge import EvidenceGroup
    evidence=[ev(str(i),'资料'*715).model_copy(update={'retrieved_by':['bm25']}) for i in range(2)]
    groups=[EvidenceGroup(id=str(i),items=[str(i)],alternatives=[[e.evidence_id]]) for i,e in enumerate(evidence)]
    policy=variant_policy('B4')['request']['config'];kwargs={}
    if policy.get('context_budget_unit')=='utf8_bytes':kwargs['budget_unit']='utf8_bytes'
    result=select_groups(evidence,groups,policy['context_tokens'],'task_path_coverage',**kwargs)
    assert len(result.sent_text.encode())<=6000 and len(result.evidence_ids)==1
    assert build_context(evidence,6000).estimation==result.estimation==build_flat_context(evidence,6000,20).estimation


def test_mixed_native_and_ocr_context_keeps_segment_provenance():
    from workbench.retrieval.context import source_text
    item=SimpleNamespace(source_kind='text',excerpt='Native instruction\n\nMaybe 20 ms',spans=[
        {'start':4,'end':22,'extraction_method':'original_text','locator':{}},
        {'start':0,'end':11,'extraction_method':'ocr','locator':{'asset_id':'a'}}],
        observations=[{'asset_id':'a','method':'ocr','uncertainty':'low_confidence'}])
    assert source_text(item)=='Native instruction\n\nDerived ocr transcription (uncertainty=low_confidence): Maybe 20 ms'
