"""Synthetic offline contracts. No GPU, service startup or real model inference."""
import json
from types import SimpleNamespace as NS
from uuid import uuid4
import pytest
from workbench.domain.contracts import Evidence, RetrievalConfig, RetrievalHit, SourceSpan, fingerprint
from workbench.domain.knowledge import Binding, Entity, Fact, Proposition, KnowledgeArtifact, Ontology, EvidenceGroup, Relation
from workbench.graph.algorithms import ppr, flow_paths, proposition_search
from workbench.graph.specialized import project
from workbench.ingestion.specialized import Extraction, materialize
from workbench.retrieval.group_selector import select_groups
from workbench.agent.task_graph import TaskPlan, Assessment, accepted_findings, ready_queries
from workbench.agent.source_verifier import applicability, compare_facts, source_report


def ev(cid, text='Original source.', start=0, end=None, **kwargs):
    return Evidence(evidence_id='E'+cid,kb_id='k',index_revision='r',document_id='d',document_version_id='v',
        content_revision_id='c',document_name='synthetic',chunk_id=cid,excerpt=text,retrieval_text=text,
        retrieved_by=['graph'],spans=[SourceSpan(block_id=cid,start=start,end=end or len(text),locator={},kind='paragraph')],**kwargs)


def artifact():
    entities=[Entity(id=x,name=x,type='product',namespace='reviewed:test') for x in ['A','B','C']]
    props=[]
    for i,(names,cid) in enumerate([(['A','B'],'one'),(['B','C'],'two')]):
        props.append(Proposition(id='p'+str(i),text=' '.join(names),entities=names,
            source_ids=[cid],bindings=[Binding(chunk_id=cid,document_id='d',document_version_id='v',content_revision_id='c',block_id=cid,start=0,end=3,quote='raw')],extraction_hash='x'))
    relations=[Relation(id='r'+str(i),source=p.entities[0],target=p.entities[1],predicate='requires',proposition_id=p.id,source_ids=p.source_ids) for i,p in enumerate(props)]
    facts=[Fact(id='f',subject='A',predicate='setting',value='off',business_version='3.2',conditions={'dual':'on'},exceptions=['DR'],proposition_id='p0',source_ids=['one'],ontology_hash='o')]
    return KnowledgeArtifact(entities=entities,propositions=props,facts=facts,relations=relations)


def test_profiles_contract_legacy_and_four_rounds():
    assert RetrievalConfig().max_rounds==2
    assert RetrievalConfig(profile='deep').max_rounds==4
    assert RetrievalConfig(profile='standard').max_model_calls==14
    for data in [{'max_rounds':4},{'profile':'fast','max_model_calls':7},{'graph_strategy':'og_domain'},{'source_verification':True}]:
        with pytest.raises(ValueError):RetrievalConfig(**data)
    assert RetrievalHit(query_id='q',round=4,channel='graph',kb_id='k',index_revision='r',chunk_id='c',rank=1,score=1,elapsed_ms=0,config_fingerprint='f').round==4


def test_extraction_whole_parent_sources_and_same_name_separation():
    parent=NS(id='parent',text='ACME limit 10. Except DR.',source_spans=[{'block_id':'b','start':0,'end':25}])
    # Exact character offsets including all exception text.
    parent.source_spans[0]['end']=len(parent.text)
    block=NS(id='b',text=parent.text)
    def leaf(cid,start,end):return NS(id=cid,document_version_id='v',content_revision_id='c',source_spans=[{'block_id':'b','start':start,'end':end}])
    leaves=[leaf('l1',0,14),leaf('l2',14,len(parent.text))]
    draft=Extraction.model_validate({'propositions':[{'text':parent.text,'entities':[{'name':'ACME','type':'product'}],'quotes':['ACME limit 10.'],'facts':[{'subject':'ACME','predicate':'limit','value':'10','exceptions':['DR']}]}]})
    first=materialize(draft,parent,leaves,{'b':block},'doc',Ontology(),'h')
    assert first.propositions[0].source_ids==['l1','l2']
    assert first.facts[0].exceptions==['DR']
    other=materialize(draft,NS(**{**vars(parent),'id':'other'}),leaves,{'b':block},'doc2',Ontology(),'h2')
    assert first.entities[0].id!=other.entities[0].id
    repeated=materialize(draft.model_copy(update={'propositions':draft.propositions*2}),parent,leaves,{'b':block},'doc',Ontology(),'h')
    assert len(repeated.entities)==2  # Same parent/name is not proof of identity.
    with pytest.raises(ValueError,match='incomplete_parent'):materialize(draft,parent,leaves[:1],{'b':block},'doc',Ontology(),'h')
    with pytest.raises(ValueError,match='quote_not'):materialize(draft.model_copy(update={'propositions':[draft.propositions[0].model_copy(update={'quotes':['fabricated']})]}),parent,leaves,{'b':block},'doc',Ontology(),'h')
    with pytest.raises(ValueError,match='review'):Ontology(identity_bindings={'doc:ACME':'shared'})


def test_ppr_mass_two_stages_and_budget_fallback():
    scores,trace=ppr({'a':{'b':1},'b':{}},{'a':1})
    assert abs(sum(scores.values())-1)<1e-8 and trace['converged']
    a=artifact()
    ranked,paths,trace=proposition_search(a,project(a),['p0'],{'p0':[1,0],'p1':[.5,.5]},[1,0],embed_paths=lambda texts:[[1,0] for _ in texts])
    assert set(ranked)=={'one','two'}
    assert any(len(p['propositions'])==2 for p in paths)
    assert trace['exploration']['iterations'] and trace['exploitation']['iterations']
    assert trace['precise_embedding_batches']==1
    with pytest.raises(TimeoutError):ppr({'a':{}},{'a':1},deadline=1)


def test_flow_prunes_by_resource_and_uses_only_supported_directed_relations():
    a=artifact(); projection=project(a)
    paths,trace=flow_paths(projection,{'A','C'},threshold=.05)
    assert paths and paths[0]['sources']==['one','two']
    assert all(e['kind']=='RELATION' for p in paths for e in p['edges'])
    assert not flow_paths(projection,{'A','C'},threshold=2)[0]
    no_rel={**projection,'edges':[e for e in projection['edges'] if e['kind']!='RELATION']}
    assert not flow_paths(no_rel,{'A','C'})[0]


def test_groups_atomic_duplicate_alternative_and_parent_coverage():
    a,b=ev('a','rule '*30),ev('b','exception '*30)
    group=EvidenceGroup(id='g',items=['f'],alternatives=[['Ea','Eb']])
    assert not select_groups([a,b],[group],10,'og_budgeted').evidence_ids
    full=select_groups([a,b,a],[group],300,'task_path_coverage')
    assert full.evidence_ids==['Ea','Eb'] and full.estimated_tokens<=300
    assert full.sent_text_hash==__import__('hashlib').sha256(full.sent_text.encode()).hexdigest()
    alternative=group.model_copy(update={'alternatives':[['Emissing'],['Ea']]})
    assert select_groups([a],[alternative],300,'og_reference').evidence_ids==['Ea']
    wrong=ev('z','parent',origin='parent')
    result=select_groups([a],[alternative],300,'og_budgeted',{'Ea':wrong})
    assert 'Ez' not in result.evidence_ids


def test_task_cycles_unsupported_binding_objects_and_unknown_conditions():
    with pytest.raises(ValueError):TaskPlan(tasks=[{'task_id':'a','question_template':'q','depends_on':['b']},{'task_id':'b','question_template':'q','depends_on':['a']}])
    plan=TaskPlan(tasks=[{'task_id':'a','question_template':'A limit','bound_entities':['A']},{'task_id':'b','question_template':'Procedure for {a}','depends_on':['a']}])
    evidence=[ev('x','A limit 10')]
    assessment=Assessment(findings=[{'task_id':'a','status':'supported','value':'20','citations':['Ex'],'quotes':['A limit 10']}])
    ledger=accepted_findings(plan,assessment,evidence)
    assert ledger['a']['status']=='unknown' and len(ready_queries(plan,ledger))==1
    good=Assessment(findings=[{'task_id':'a','status':'supported','value':'10','citations':['Ex'],'quotes':['A limit 10']}])
    assert ready_queries(plan,accepted_findings(plan,good,evidence))==[('b','Procedure for 10')]
    f=artifact().facts[0]
    assert applicability(f,{'business_version':'3.2','conditions':{'dual':'on'}})=='unknown'
    assert applicability(f,{'business_version':'3.3'})=='incompatible'
    conflict=f.model_copy(update={'id':'f2','value':'on'})
    versions=f.model_copy(update={'id':'f3','value':'on','business_version':'3.3'})
    assert len(compare_facts([f,conflict,versions])['conflicts'])==1
    assert source_report([ev('a','same'),ev('b','same')])['independent_source_count'] is None


def test_tiered_rare_clauses_preserved():
    from workbench.ingestion.index_policy import select_heavy
    chunks=[{'id':str(i),'text':'normal common information'} for i in range(10)]+[{'id':'rare','text':'R-417 v3.2 灾备例外 不适用'}]
    selected,trace=select_heavy(chunks,'tiered',.1)
    assert 'rare' in {c['id'] for c in selected}
    assert trace['selected']<trace['total'] and trace['protected']['rare']


@pytest.fixture
def platform(tmp_path):
    from workbench.tests.test_enterprise import platform as fixture
    yield from fixture.__wrapped__(tmp_path)


def test_specialized_live_chain_with_synthetic_transport_and_real_lance(platform,monkeypatch,tmp_path):
    """Upload→parse→extract→publish→retrieve→answer→source/replay; graph adapter mocked."""
    import httpx
    import re
    from sqlalchemy import select
    from workbench.tests.test_rag_contracts import prepared_revision
    from workbench.ingestion.publication import build_config, run_build
    from workbench.agent.workflow import run_query
    from workbench.storage.schema import IndexRevision, QueryRun, KnowledgeArtifactRow, ModelCall
    import workbench.graph.store as graph_store
    import workbench.graph.specialized as projection_store
    import workbench.retrieval.specialized as retrieval
    import workbench.ingestion.graph_adapter as legacy
    client,database,settings,kb=platform
    for kind in ['CHAT','EXTRACTION','EMBEDDING']:
        monkeypatch.setenv(f'WORKBENCH_{kind}_BASE_URL','http://synthetic.invalid/v1')
        monkeypatch.setenv(f'WORKBENCH_{kind}_MODEL','synthetic-no-real-model')
    monkeypatch.setenv('WORKBENCH_EMBEDDING_DIMENSIONS','2')
    monkeypatch.setenv('WORKBENCH_SPECIALIZED','true')
    monkeypatch.setenv('WORKBENCH_INDEX_ROOT',str(tmp_path/'indexes'))
    rid,job,item=prepared_revision(platform)
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid)
        rev.manifest={**rev.manifest,'config':build_config()}
    class Graph:
        def close(self):pass
        def build(self,*args):pass
    projections={}
    def build_graph(store,k,r,a):
        projections[(k,r)]=project(a);return fingerprint(projections[(k,r)])
    monkeypatch.setattr(graph_store,'GraphStore',Graph)
    monkeypatch.setattr(retrieval,'GraphStore',Graph)
    monkeypatch.setattr(projection_store,'build',build_graph)
    monkeypatch.setattr(retrieval,'load',lambda s,k,r:projections[(k,r)])
    monkeypatch.setattr(legacy,'extract_graph',lambda *args,**kwargs:{'entities':[],'relations':[],'communities':[],'status':'empty'})
    real_client=httpx.Client
    requests=[]
    def transport(request):
        payload=json.loads(request.content);requests.append(payload)
        if request.url.path.endswith('/embeddings'):
            return httpx.Response(200,json={'data':[{'index':i,'embedding':[1.0,0.1]} for i,_ in enumerate(payload['input'])]})
        system=payload['messages'][0]['content']
        if system.startswith('Extract self-contained'):
            blocks=json.loads(payload['messages'][-1]['content'])['blocks']
            source=next(b['text'] for b in blocks if 'ACME' in b['text'])
            answer={'propositions':[{'text':source,'entities':[{'name':'ACME-7','type':'product'},{'name':'E100','type':'error'}],
                'quotes':[source],'facts':[{'subject':'ACME-7','predicate':'definition','value':'E100'}],
                'relations':[{'source':'ACME-7','target':'E100','predicate':'supports'}]}]}
        elif system.startswith('逐主张核对'):
            from workbench.tests.v3_fixtures import supported_payload
            answer=supported_payload(json.loads(payload['messages'][-1]['content']))
        else:
            ids=re.findall(r'\[E([a-f0-9]{32})\]',payload['messages'][-1]['content'])
            answer={'status':'answered','claims':[{'text':'合成测试：ACME-7 支持 E100。','citations':['E'+ids[0]]}],'missing':[]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(answer)},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real_client(transport=httpx.MockTransport(transport),**kw))
    run_build(database,settings,job,'lease')
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid)
        assert rev.status=='ready',(rev.status,rev.error_code)
        assert rev.manifest['specialized_status']=='ready'
        assert len(db.scalars(select(KnowledgeArtifactRow)).all())==1
    knowledge=client.get('/api/rag/knowledge',params={'kb_id':kb})
    assert knowledge.status_code==200 and knowledge.json()['facts']
    for strategy in ['og_domain','proposition_ppr_beam','relational_path']:
        config={'profile':'standard','mode':'hybrid','graph_strategy':strategy,'selection_strategy':'task_path_coverage','verify':True,'source_verification':True,'parent_context':False,'graph_organization':'kg2_mst' if strategy=='og_domain' else 'none'}
        response=client.post('/api/runs',json={'question':'ACME-7 E100','kb_ids':[kb],'request_key':uuid4().hex,'config':config})
        assert response.status_code==202,response.text
        run_id=response.json()['run_id'];run_query(database,settings,run_id)
        result=client.get('/api/runs/'+run_id).json()
        assert result['status']=='answered',result
        assert result['context_bundle']['renderer']=='source-path-groups-v3'
        diag=client.get(f'/api/runs/{run_id}/retrieval').json()
        assert any(e.get('specialized') for e in diag['raw_events'])
        assert diag['execution_events']
        assert client.get(f"/api/runs/{run_id}/sources/{result['citations'][0]}").status_code==200
        with database.transaction() as db:
            run=db.get(QueryRun,run_id)
            from workbench.evaluation.replay import Annotation,historical_metrics
            cid=result['citations'][0][1:]
            metrics=historical_metrics(db,run.user_id,run_id,Annotation(reference_facts=['synthetic'],evidence_groups=[[[cid]]],expected_status='answered',human_reviewed=True))
            assert metrics['candidate_rank_basis']=='saved_specialized_order'
            assert len(db.scalars(select(ModelCall).where(ModelCall.run_id==run_id)).all())<=14


def test_provider_sql_attempt_budget_retry_replay_and_unknown(platform,monkeypatch):
    import httpx
    from sqlalchemy import select
    from workbench.tests.test_rag_contracts import prepared_revision
    from workbench.ingestion.publication import publish
    from workbench.storage.schema import IndexRevision, ModelCall, QueryRun
    from workbench.agent.runs import claim_run
    from workbench.models.providers import Provider,ProviderConfig,ModelError
    client,database,settings,kb=platform
    rid,job,_=prepared_revision(platform)
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid);rev.text_status='ready';rev.graph_status='empty';publish(db,rid,'lease')
    monkeypatch.setenv('WORKBENCH_CHAT_BASE_URL','http://synthetic.invalid/v1')
    monkeypatch.setenv('WORKBENCH_CHAT_MODEL','synthetic')
    response=client.post('/api/runs',json={'question':'q','kb_ids':[kb],'request_key':uuid4().hex,'config':{'mode':'bm25','max_model_calls':2}})
    run_id=response.json()['run_id'];assert claim_run(database,run_id)
    config=ProviderConfig(kind='chat',base_url='http://synthetic.invalid/v1',model='synthetic',connect_retries=1)
    real=httpx.Client;attempts=[]
    def transport(req):
        attempts.append(1)
        if len(attempts)==1:raise httpx.ConnectError('synthetic')
        return httpx.Response(200,json={'choices':[{'message':{'content':'ok'},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(transport),**kw))
    p=Provider(config,database,run_id=run_id)
    messages=[{'role':'user','content':'synthetic'}]
    assert p.chat(messages,'answer')=='ok'
    assert p.chat(messages,'answer')=='ok' # durable replay, no new remote request
    assert len(attempts)==2
    with database.transaction() as db:
        calls=db.scalars(select(ModelCall).where(ModelCall.run_id==run_id)).all()
        assert len(calls)==2 and {c.status for c in calls}=={'connection_failed','received'}
    with pytest.raises(ModelError,match='budget'):p.chat([{'role':'user','content':'different'}],'answer')
    with database.transaction() as db:
        call=db.scalar(select(ModelCall).where(ModelCall.run_id==run_id,ModelCall.status=='received'))
        call.status='response_unknown'
    with pytest.raises(ModelError,match='outcome_unknown'):p.chat(messages,'answer')


def test_isolation_guard_rejects_source_ports(monkeypatch):
    from scripts.check_specialized_environment import main
    monkeypatch.setenv('WORKBENCH_DATABASE_URL','postgresql+psycopg://x:x@127.0.0.1:15432/x')
    with pytest.raises(SystemExit,match='isolated'):main()


def test_flow_preserves_multiple_supported_routes():
    edges=[]
    for a,b in [('a','b'),('a','c'),('b','d'),('c','d')]:
        edges.append({'id':a+b,'source':a,'target':b,'kind':'RELATION','sources':[a+b],'weight':1})
    paths,_=flow_paths({'edges':edges}, {'a','d'},threshold=.01)
    assert {tuple(e['id'] for e in p['edges']) for p in paths}=={('ab','bd'),('ac','cd')}


def test_four_round_checkpointed_feedback_and_event_replay(platform,monkeypatch):
    import httpx,re
    from sqlalchemy import select
    from langgraph.checkpoint.memory import InMemorySaver
    from workbench.tests.test_rag_contracts import prepared_revision
    from workbench.ingestion.publication import publish
    from workbench.storage.schema import IndexRevision,Chunk,ContentBlock,RevisionChunk,QueryRun
    from workbench.agent.workflow import run_query
    from workbench.retrieval.lance import LanceStore
    from workbench.models.providers import ProviderConfig
    client,database,settings,kb=platform
    rid,_,_=prepared_revision(platform)
    for kind in ['CHAT','EMBEDDING']:
        monkeypatch.setenv(f'WORKBENCH_{kind}_BASE_URL','http://synthetic.invalid/v1')
        monkeypatch.setenv(f'WORKBENCH_{kind}_MODEL','synthetic')
    monkeypatch.setenv('WORKBENCH_EMBEDDING_DIMENSIONS','2')
    cids=[]
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid)
        c=db.get(Chunk,rev.manifest['chunk_ids'][0])
        block=db.get(ContentBlock,c.source_spans[0]['block_id'])
        for i in range(4):
            cid=uuid4().hex;cids.append(cid)
            db.add(Chunk(id=cid,document_version_id=c.document_version_id,content_revision_id=c.content_revision_id,
                ordinal=100+i,text=block.text[i:i+1],retrieval_text=block.text[i:i+1],role='leaf',
                source_spans=[{'block_id':block.id,'start':i,'end':i+1}]))
            db.flush();db.add(RevisionChunk(revision_id=rid,chunk_id=cid))
        rev.manifest={**rev.manifest,'chunk_ids':rev.manifest['chunk_ids']+cids,'config':{'embedding':ProviderConfig.from_env('embedding').public()}}
        rev.text_status='ready';rev.graph_status='empty';db.flush();publish(db,rid,'lease')
    def search(self,scope,query,config,query_vector=None,round=1):
        return [RetrievalHit(query_id=fingerprint(query),round=round,channel='bm25',kb_id=kb,index_revision=rid,
            chunk_id=cids[round-1],rank=1,score=1,elapsed_ms=0,config_fingerprint='synthetic')]
    monkeypatch.setattr(LanceStore,'search',search)
    original=httpx.Client;plans=[]
    def transport(request):
        body=json.loads(request.content)
        if request.url.path.endswith('embeddings'):
            return httpx.Response(200,json={'data':[{'index':0,'embedding':[1.,0.]}]})
        if '检查证据缺口' in body['messages'][0]['content']:
            plans.append(1);value={'action':'hybrid','query':'synthetic-query-'+str(len(plans)),'missing_facts':['more evidence']}
        else:
            eid=re.findall(r'\[E[a-f0-9]{32}\]',body['messages'][-1]['content'])[0][1:-1]
            value={'status':'partial','claims':[{'text':'synthetic only','citations':[eid]}],'missing':['not a quality evaluation']}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(value)},'finish_reason':'stop'}]})
    monkeypatch.setattr(httpx,'Client',lambda **kw:original(transport=httpx.MockTransport(transport),**kw))
    response=client.post('/api/runs',json={'question':'original','kb_ids':[kb],'request_key':uuid4().hex,
        'config':{'profile':'deep','mode':'bm25','followup':True,'parent_context':False}})
    assert response.status_code==202,response.text
    run_id=response.json()['run_id'];saver=InMemorySaver();run_query(database,settings,run_id,saver)
    run=client.get('/api/runs/'+run_id).json();assert run['status']=='partial',run
    diag=client.get(f'/api/runs/{run_id}/retrieval').json()
    assert [e['round'] for e in diag['raw_events']]==[1,2,3,4]
    assert len(plans)==3
    checkpoint=saver.get({'configurable':{'thread_id':run_id}})
    assert checkpoint['channel_values']['round']==4
    run_query(database,settings,run_id,saver)
    assert len(plans)==3 # terminal replay cannot repeat work


def test_relational_paths_do_not_join_incompatible_versions():
    edges=[{'id':'ab','source':'a','target':'b','kind':'RELATION','sources':['s1'],'weight':1,'business_version':'3.2'},
           {'id':'bc','source':'b','target':'c','kind':'RELATION','sources':['s2'],'weight':1,'business_version':'3.3'}]
    assert flow_paths({'edges':edges},{'a','c'})[0]==[]


def test_adaptive_routing_respects_explicit_deep_and_dependency_markers():
    from workbench.agent.routing import route
    config=RetrievalConfig(profile='standard',adaptive_routing=True,graph_strategy='proposition_ppr_beam',selection_strategy='task_path_coverage')
    assert route('E100 含义？',config)[0].profile=='fast'
    assert route('v3.2 与 v3.3 的区别和例外？',config)[0].profile=='standard'
    assert route('E100',config.model_copy(update={'profile':'deep'}))[0].profile=='deep'


def test_reviewed_copies_do_not_multiply_independent_sources():
    one=ev('a','same original').model_copy(update={'document_id':'one','document_sha256':'samehash'})
    two=ev('b','same original').model_copy(update={'document_id':'two','document_sha256':'samehash'})
    third=ev('c','independent source').model_copy(update={'document_id':'three'})
    summary=ev('d','summary').model_copy(update={'document_id':'summary'})
    report=source_report([one,two,third,summary],{'one':'f1','two':'f2','three':'f3','summary':'f4'},
                         {'one':'original','two':'original','three':'original','summary':'derived'})
    assert report['independent_source_count']==2
    assert report['duplicate_text_groups']==[['Ea','Eb']]


def test_mst_filters_parallel_links_preserves_complete_sources_and_scope():
    from workbench.retrieval.organization import organize
    a=artifact()
    # A-B and B-C form a chain; the less relevant A-C edge is redundant.
    p=a.propositions[0].model_copy(update={'id':'p2','entities':['A','C'],'source_ids':['three'],
        'bindings':[a.propositions[0].bindings[0].model_copy(update={'chunk_id':'three'})]})
    r=Relation(id='r2',source='A',target='C',predicate='requires',proposition_id='p2',source_ids=['three'])
    a=KnowledgeArtifact(**{**a.model_dump(),'propositions':a.propositions+[p],'relations':a.relations+[r]})
    paths,trace=organize(a,{'p0','p1','p2'},{'p0':[1,0],'p1':[.8,.2],'p2':[0,1]},[1,0])
    assert len(paths)==1 and paths[0]['sources']==['one','two']
    assert set(trace['retained_relations'])=={'r0','r1'}
    scoped=a.model_copy(update={'relations':[a.relations[0].model_copy(update={'business_version':'3.2'}),
        a.relations[1].model_copy(update={'business_version':'3.3'})]})
    paths,_=organize(scoped,{'p0','p1'},{'p0':[1,0],'p1':[1,0]},[1,0])
    assert len(paths)==2 and all(len(p['sources'])==1 for p in paths)


def test_deleted_sources_remove_specialized_payloads_and_block_rollback(platform):
    from sqlalchemy import select
    from workbench.tests.test_rag_contracts import prepared_revision
    from workbench.ingestion.publication import publish,activate_revision
    from workbench.workers.ingest import run_ingestion
    from workbench.domain.scope import ScopeError
    from workbench.storage.schema import IndexRevision,RevisionKnowledge,KnowledgeArtifactRow,Chunk,KnowledgeBase
    client,database,settings,kb=platform
    rid,_,item=prepared_revision(platform)
    payload={'propositions':[]}
    with database.transaction() as db:
        rev=db.get(IndexRevision,rid);rev.text_status='ready';rev.graph_status='empty';publish(db,rid,'lease')
        chunk=db.scalar(select(Chunk).where(Chunk.document_version_id==item['version_id']))
        db.add(RevisionKnowledge(revision_id=rid,payload=payload,payload_hash=fingerprint(payload)))
        db.add(KnowledgeArtifactRow(kb_id=kb,cache_key='a'*64,chunk_id=chunk.id,ontology_hash='o',payload=payload,payload_hash=fingerprint(payload)))
        actor=db.get(KnowledgeBase,kb).created_by
    assert client.post(f'/api/knowledge-bases/{kb}/indexes/{rid}/activate').status_code==200
    response=client.delete('/api/documents/'+item['document_id']);assert response.status_code==202
    for job in response.json()['cleanup_job_ids']:run_ingestion(database,settings,job)
    with database.transaction() as db:
        assert db.get(RevisionKnowledge,rid) is None
        assert not db.scalars(select(KnowledgeArtifactRow)).all()
        assert not db.scalars(select(Chunk)).all()
        with pytest.raises(ScopeError):activate_revision(db,kb,rid,actor)


def test_adaptive_benchmark_freezes_requested_policy_and_matched_budget():
    from workbench.evaluation.benchmark import batch_signature,config_for
    requested=config_for('Specialized-adaptive',6)
    assert requested['max_model_calls']==config_for('HRG-Q',6)['max_model_calls']==6
    a={'scope':{'revisions':{'k':'r'}},'config':{'providers':{'chat':'p'},'requested_retrieval':requested,'retrieval':requested}}
    b={**a,'config':{**a['config'],'retrieval':{**requested,'profile':'fast','task_planning':False}}}
    assert batch_signature(a)==batch_signature(b)
    assert batch_signature(a)!=batch_signature({**b,'config':{**b['config'],'providers':{'chat':'other'}}})


def test_reviewed_identity_merge_retains_all_alias_source_proofs():
    from workbench.domain.knowledge import merge_entities
    proof=artifact().propositions[0].bindings[0]
    first=Entity(id='reviewed',name='ACME-7',type='product',namespace='reviewed:equipment',name_bindings=[proof])
    second=Entity(id='reviewed',name='设备七号',type='product',namespace='reviewed:equipment',name_bindings=[proof.model_copy(update={'document_id':'second'})])
    merged=merge_entities([first,second])[0]
    assert merged.name=='ACME-7' and merged.aliases==['设备七号']
    assert merged.alias_evidence['设备七号'][0].document_id=='second'
    assert merge_entities([second,first])[0].name==merged.name
    with pytest.raises(ValueError,match='identity'):merge_entities([first,second.model_copy(update={'namespace':'unreviewed'})])


def test_saved_path_context_and_adaptive_samples_validate_without_reflattening():
    from copy import deepcopy
    from workbench.tests.test_benchmark_data import sample
    from workbench.evaluation.ragas_runner import validate_samples
    from workbench.evaluation.benchmark import config_for
    a=sample()
    text='来源路径导航（关联不等于逻辑蕴含）: E1\n\n'+a['sent_text']
    a['sent_text']=text;a['sent_text_hash']=fingerprint('unused')
    from workbench.evaluation.files import sha
    a['sent_text_hash']=sha(text)
    a['source_run']['context_bundle'].update(renderer='source-path-groups-v2',sent_text=text,sent_text_hash=sha(text))
    policy=config_for('Specialized-adaptive',matched_legacy_budget=True)
    for key in ['max_model_calls','max_tool_calls','max_rounds','deadline_seconds']:
        assert policy[key]==config_for('HRG-Q',matched_legacy_budget=True)[key]
    a['config']={'providers':{'chat':'fixed'},'requested_retrieval':policy,'retrieval':policy}
    a['source_run']['config']=a['config']
    b=deepcopy(a);b['case_id']='second'
    b['config']['retrieval']={**policy,'profile':'fast','task_planning':False}
    b['source_run']['config']=b['config']
    validate_samples([a,b])
    b['retrieved_contexts']=[]
    with pytest.raises(ValueError,match='context_hash'):validate_samples([b])
