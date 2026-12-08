import json
from pathlib import Path

import pytest

from workbench.evaluation.files import sha


def make_pack(root):
    for kind, count in [('telequad', 34), ('multihop', 55), ('techqa', 33)]:
        path = root / kind
        (path / 'documents').mkdir(parents=True)
        docs = []
        for i in range(count):
            name = f'{i}.txt';body = f'original document {i}'
            (path / 'documents' / name).write_text(body)
            docs.append({'doc_id':str(i),'upload_filename':name,'body_sha256':sha(body)})
        (path / 'corpus.jsonl').write_text('\n'.join(json.dumps(d) for d in docs)+'\n')
        (path / 'cases.jsonl').write_text('\n'.join(json.dumps({'case_id':str(i),'split':'evaluation'}) for i in range(34 if kind=='telequad' else 33))+'\n')
        (path / 'manifest.json').write_text(json.dumps({'dataset_id':kind,'artifacts':{n:sha((path/n).read_bytes()) for n in ['corpus.jsonl','cases.jsonl']}}))


def test_twenty_questions_do_not_shrink_the_corpus(tmp_path):
    from workbench.evaluation.pilot import make_plan
    make_pack(tmp_path)
    plan=make_plan(tmp_path)
    assert plan['documents']==122 and plan['questions']==20
    assert [v['limit'] for v in plan['datasets']]==[7,7,6]
    assert [v['documents'] for v in plan['datasets']]==[34,55,33]
    assert plan['judge_enable_thinking'] is True


def test_upload_content_tampering_blocks_plan(tmp_path):
    from workbench.evaluation.pilot import make_plan
    make_pack(tmp_path)
    (tmp_path/'telequad/documents/0.txt').write_text('modified')
    with pytest.raises(ValueError,match='document_hash_mismatch'):
        make_plan(tmp_path)


def test_explicit_question_deadline_is_recorded():
    from workbench.evaluation.benchmark import config_for
    assert config_for('Specialized',deadline_seconds=300)['deadline_seconds']==300
    assert config_for('H')['deadline_seconds']==120


def test_rehashed_corpus_changes_resume_plan(tmp_path):
    from workbench.evaluation.pilot import make_plan
    make_pack(tmp_path);before=make_plan(tmp_path)
    path=tmp_path/'telequad';doc=path/'documents/0.txt'
    doc.write_text('new text')
    corpus=[json.loads(line) for line in (path/'corpus.jsonl').read_text().splitlines()]
    corpus[0]['body_sha256']=sha(doc.read_bytes())
    (path/'corpus.jsonl').write_text('\n'.join(json.dumps(row) for row in corpus)+'\n')
    manifest=json.loads((path/'manifest.json').read_text())
    manifest['artifacts']['corpus.jsonl']=sha((path/'corpus.jsonl').read_bytes())
    (path/'manifest.json').write_text(json.dumps(manifest))
    assert make_plan(tmp_path)!=before


def test_runtime_checks_deployment_thinking_override():
    from types import SimpleNamespace
    from workbench.evaluation.pilot import validate_runtime
    values={'WORKBENCH_CHAT_MODEL':'deepseek-ai/DeepSeek-V4.1-Flash',
            'WORKBENCH_CHAT_BASE_URL':'https://api.siliconflow.cn/v1',
            'WORKBENCH_CHAT_API_KEY':'synthetic','WORKBENCH_CHAT_ENABLE_THINKING':'true'}
    service=SimpleNamespace(startup_snapshot=lambda:(values,'revision'),
        locked={'WORKBENCH_CHAT_ENABLE_THINKING':'false'},
        snapshot=lambda:{'apply_status':'applied','effective_revision':'revision'})
    with pytest.raises(ValueError,match='thinking_configuration_mismatch'):
        validate_runtime(service)


class BuildAPI:
    def __init__(self, replacement='new'):
        self.replacement=replacement
        self.jobs={'old':{'status':'failed','error_code':'extraction_source_error'}}
        self.queued=[]

    def __call__(self, method, route):
        if method=='GET':return self.jobs[route.rsplit('/',1)[-1]]
        if route.endswith('/indexes'):
            return {'job_id':self.replacement,'revision_id':'r-'+self.replacement,'status':'queued'}
        job=route.split('/')[-2];self.jobs[job]={'status':'queued'};self.queued.append(job)
        return self.jobs[job]


def test_reviewed_build_replacement_preserves_uploads_and_failed_history():
    from workbench.evaluation.pilot import recover_build
    current={'kb_id':'kb','uploads':{'doc':{'job_id':'parse'}},
             'build':{'job_id':'old','revision_id':'r-old'}}
    recover_build(BuildAPI(),'kb',current,'old')
    assert current['build']['job_id']=='new'
    assert current['build_history']==[{'job_id':'old','revision_id':'r-old'}]
    assert current['uploads']=={'doc':{'job_id':'parse'}}


def test_build_retry_requires_exact_reviewed_id_and_is_not_repeated_while_queued():
    from workbench.evaluation.pilot import recover_build
    current={'build':{'job_id':'old','revision_id':'r-old'}};api=BuildAPI('old')
    recover_build(api,'kb',current,None)
    recover_build(api,'kb',current,'unrelated')
    assert not api.queued and current['build']['revision_id']=='r-old'
    recover_build(api,'kb',current,'old')
    recover_build(api,'kb',current,'old')
    assert api.queued==['old']


def test_unknown_model_outcome_is_not_retried_by_pilot_recovery():
    from workbench.evaluation.pilot import recover_build
    api=BuildAPI();api.jobs['old']['error_code']='prior_request_outcome_unknown'
    with pytest.raises(ValueError,match='requires_review'):
        recover_build(api,'kb',{'build':{'job_id':'old'}},'old')
    assert not api.queued


def test_reviewed_old_worker_generic_quality_failure_can_resume():
    from workbench.evaluation.pilot import recover_build
    api=BuildAPI('old');api.jobs['old']['error_code']='community_report_invalid'
    current={'build':{'job_id':'old','revision_id':'r-old'}}
    recover_build(api,'kb',current,'old')
    assert api.queued==['old']


def test_published_revision_must_belong_to_this_job_after_retry():
    from workbench.evaluation.pilot import published_build
    index={'active_revision':'r-retry','items':[{'id':'r-retry','job_id':'old','status':'ready'}]}
    assert published_build(index,'old')=='r-retry'
    with pytest.raises(ValueError,match='expected_index_not_published'):
        published_build(index,'unrelated')


def test_smoke_one_keeps_whole_library_and_does_not_mutate_twenty_question_plan(tmp_path):
    from workbench.evaluation.pilot import make_plan, execution_plan
    make_pack(tmp_path);parent=make_plan(tmp_path);before=json.dumps(parent,sort_keys=True)
    smoke=execution_plan(parent,True)
    assert smoke['documents']==34 and smoke['questions']==1
    assert len(smoke['datasets'])==1 and smoke['datasets'][0]['limit']==1
    assert smoke['datasets'][0]['case_ids']==['0']
    assert smoke['total_question_http_attempt_limit']==14 and smoke['judge_http_attempt_limit']==40
    assert json.dumps(parent,sort_keys=True)==before
    assert execution_plan(parent,False)==parent


@pytest.mark.parametrize('generator_url,generator_model', [
    ('https://api.siliconflow.cn/v1', 'deepseek-ai/DeepSeek-V4.1-Flash'),
    ('https://ark.cn-beijing.volces.com/api/plan/v3', 'deepseek-v4-1-flash-261017'),
])
def test_full_specialized_build_without_unused_legacy_reports_is_valid(monkeypatch, generator_url, generator_model):
    from types import SimpleNamespace as NS
    from workbench.evaluation.pilot import validate_runtime
    from workbench.models.providers import ProviderConfig
    values={'WORKBENCH_SPECIALIZED':'true','WORKBENCH_INDEX_POLICY':'full',
            'WORKBENCH_BUILD_PROFILE':'budgeted_index','WORKBENCH_COMMUNITY_REPORTS':'off',
            'WORKBENCH_BUILD_MAX_MODEL_CALLS':'600','RAGAS_JUDGE_BASE_URL':generator_url,
            'RAGAS_JUDGE_MODEL':generator_model,'RAGAS_JUDGE_API_KEY':'synthetic'}
    monkeypatch.setattr(ProviderConfig,'from_env',lambda role,env:NS(validate_ready=lambda:None,
        base_url='https://api.siliconflow.cn/v1' if role in ('embedding','rerank') else generator_url,
        model=generator_model,enable_thinking=role=='chat'))
    service=NS(startup_snapshot=lambda:(values,'r'),locked={},
        snapshot=lambda:{'apply_status':'applied','effective_revision':'r'})
    assert validate_runtime(service)[1]=='r'
    values['WORKBENCH_INDEX_POLICY']='tiered'
    with pytest.raises(ValueError,match='configuration_incomplete'):validate_runtime(service)


def test_smoke_attempts_preserve_prior_failed_answers(tmp_path):
    from workbench.evaluation.pilot import result_paths
    first,key1=result_paths(tmp_path,True,1)
    second,key2=result_paths(tmp_path,True,2)
    assert first==tmp_path/'smoke-one' and key1=='smoke_summary'
    assert second==tmp_path/'smoke-one-attempt-2' and key2=='smoke_summary_2'
    assert result_paths(tmp_path,False,1)==(tmp_path,'summary')
    with pytest.raises(ValueError):result_paths(tmp_path,False,2)


def rerun_fixture(tmp_path):
    from workbench.evaluation.pilot import make_plan
    root=tmp_path/'data';make_pack(root)
    for kind,_ in [('telequad',7),('multihop',7),('techqa',6)]:
        path=root/kind
        rows=[json.loads(line) for line in (path/'cases.jsonl').read_text().splitlines()]
        for row in rows:row.update(question='question '+row['case_id'],reference_answer='original gold',expected_status='answered',gold_evidence=[])
        if kind=='telequad':rows[0]['question']='What does F-TPICH carry?';rows[1]['question']='How are the parameters that the operator configures to be present divided?'
        if kind=='multihop':rows[0]['question']='Does TechCrunch report hiring at Starz?'
        (path/'cases.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
        manifest=json.loads((path/'manifest.json').read_text());manifest['artifacts']['cases.jsonl']=sha((path/'cases.jsonl').read_bytes())
        (path/'manifest.json').write_text(json.dumps(manifest))
    plan=make_plan(root);base=tmp_path/'baseline';base.mkdir();datasets={}
    for d in plan['datasets']:
        kind=d['dataset'];folder=base/kind/'answers/rows';folder.mkdir(parents=True)
        cases={r['case_id']:r for r in [json.loads(line) for line in (root/kind/'cases.jsonl').read_text().splitlines()]}
        for cid in d['case_ids']:
            c=cases[cid];(folder/(cid+'.json')).write_text(json.dumps({'case_id':cid,'dataset_id':kind,'run_id':kind+cid,'user_input':c['question'],'reference':c['reference_answer'],'reference_answers':[],'expected_status':'answered','gold_evidence':[],'status':'answered'}))
        docs=[json.loads(line) for line in (root/kind/'corpus.jsonl').read_text().splitlines()]
        datasets[kind]={'kb_id':'kb-'+kind,'uploads':{doc['upload_filename']:{'document_id':doc['doc_id'],'version_id':'v'+doc['doc_id']} for doc in docs},'summary':{'old_scores':'must not copy'}}
    (base/'state.json').write_text(json.dumps({'plan':plan,'datasets':datasets,'config_revision':'old'}))
    mapping={d['dataset']:'new-'+d['dataset'] for d in plan['datasets']}
    return root,base,mapping


def test_rerun_preserves_twenty_cases_all_sources_and_orders_diagnostics_first(tmp_path):
    from workbench.evaluation.pilot import prepare_rerun
    root,base,mapping=rerun_fixture(tmp_path)
    plan=prepare_rerun(root,base,mapping,'quality-v2')
    assert len(plan['execution_order'])==20 and plan['documents']==122
    assert [(x['dataset'],x['case_id']) for x in plan['execution_order'][:3]]==[('telequad','0'),('telequad','1'),('multihop','0')]
    assert all(d['kb_id']=='kb-'+k for k,d in plan['libraries'].items())
    assert sum(len(d['sources']) for d in plan['libraries'].values())==122
    assert 'old_scores' not in json.dumps(plan)
    assert not (base/'rerun').exists()
    (root/'telequad/documents/0.txt').write_text('tampered')
    with pytest.raises(ValueError,match='document_hash_mismatch'):prepare_rerun(root,base,mapping,'quality-v2')


def test_rerun_rejects_changed_source_manifest_and_missing_revision(tmp_path):
    from workbench.evaluation.pilot import prepare_rerun
    root,base,mapping=rerun_fixture(tmp_path)
    with pytest.raises(ValueError,match='revision_mapping'):prepare_rerun(root,base,{},'quality-v2')
    manifest=root/'telequad/manifest.json';data=json.loads(manifest.read_text());data['extra']='changed';manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError,match='baseline_dataset_changed'):prepare_rerun(root,base,mapping,'quality-v2')


def test_case_commands_pin_revision_and_never_upload_or_build(tmp_path):
    from workbench.evaluation.pilot import rerun_commands
    commands=rerun_commands(tmp_path/'source',tmp_path/'case','kb','r','case')
    answer=commands[0][1];judge=commands[1][1]
    assert answer[answer.index('--case-id')+1]=='case'
    assert answer[answer.index('--expected-revision')+1]=='r'
    assert answer[answer.index('--batch-model-budget')+1]=='14'
    assert judge[judge.index('--max-calls')+1]=='40'
    assert '--resume' not in answer and '--resume' not in judge
    (tmp_path/'case/answers').mkdir(parents=True);(tmp_path/'case/answers/batch.json').write_text('{}')
    assert '--resume' in rerun_commands(tmp_path/'source',tmp_path/'case','kb','r','case')[0][1]


def test_explicit_benchmark_case_selection_never_changes_source_questions():
    from workbench.evaluation.benchmark import select_cases
    rows=[{'case_id':'a','split':'evaluation','question':'original a'}, {'case_id':'z','split':'evaluation','question':'original z'}]
    assert select_cases(rows,'evaluation',1,'z')==[rows[1]]
    with pytest.raises(ValueError,match='case_not_in_split'):select_cases(rows,'development',1,'z')


def test_rerun_revision_inventory_matches_exact_versions_and_hashes():
    from workbench.evaluation.pilot import validate_revision_inventory
    library={'kb_id':'kb','revision_id':'new','sources':[{'filename':'a','document_id':'d','version_id':'v','sha256':'h'}]}
    actual=[{'document_id':'d','version_id':'v','sha256':'h','kb_id':'kb','deleted':False}]
    validate_revision_inventory(library,actual)
    for change in [{'sha256':'wrong'},{'version_id':'other'},{'kb_id':'other'},{'deleted':True}]:
        with pytest.raises(ValueError,match='source_inventory'):
            validate_revision_inventory(library,[{**actual[0],**change}])


@pytest.mark.parametrize('policy',[None,'usability-v1'])
def test_case_runner_continues_business_failure_and_resumes_without_new_requests(tmp_path,monkeypatch,policy):
    from workbench.evaluation.pilot import run_rerun_cases,prepare_rerun
    from workbench.tests.test_benchmark_data import sample
    root,base,mapping=rerun_fixture(tmp_path);plan=prepare_rerun(root,base,mapping,'quality-v2')
    if policy:plan.update(budget_policy=policy,verification_protocol='verification-v3.1',scoring_protocol='harness-eval-v4',diagnostic_case_ids=[i['case_id'] for i in plan['execution_order'][:5]],total_question_http_attempt_limit=480)
    out=tmp_path/'new';calls=[]
    def request(method,route):
        assert method=='GET' and route.endswith('/indexes')
        kind=route.split('/')[-2].removeprefix('kb-')
        return {'active_revision':mapping[kind]}
    def command(args,**kwargs):
        from workbench.evaluation.files import identity
        from workbench.evaluation.benchmark import config_for
        output=Path(args[args.index('--output')+1]);output.mkdir(parents=True,exist_ok=True)
        calls.append(args)
        if '--case-id' in args:
            cid=args[args.index('--case-id')+1];kind=Path(args[args.index('--dataset')+1]).name
            c=next(c for c in [json.loads(x) for x in (root/kind/'cases.jsonl').read_text().splitlines()] if c['case_id']==cid)
            row=sample();row.update(dataset_id=kind,case_id=cid,user_input=c['question'],reference=c['reference_answer'],gold_evidence=[],reference_answers=[])
            row['status']=('tool_error' if len(calls)==11 else 'refused') if policy else ('tool_error' if len(calls)==1 else 'answered')
            row['scope']={'revisions':{'kb-'+kind:mapping[kind]}}
            row['config']['retrieval']=config_for('Specialized',24 if policy else 14,False,600 if policy else 300,policy)
            row['usage']={'calls':[]}
            row['source_run']['verification']={'protocol':'verification-v3.1' if policy else 'verification-v2','final_claims':[],'status':'not_needed','reason':'empty_claims'}
            row['raw_retrieval']['execution_events']=[{'kind':'rerank_skipped','payload':{'reason':'reserved_final_answer_budget'}}]
            row['source_run'].update(question=row['user_input'],status=row['status'])
            row['source_run']['scope']=row['scope']
            (output/'samples.jsonl').write_text(json.dumps(row)+'\n');(output/'batch.json').write_text('{}')
        else:
            row=json.loads(Path(args[args.index('--samples')+1]).read_text())
            (output/'scores.jsonl').write_text(json.dumps({**row,'sample_hash':identity(row),'protocol_hash':'new','metrics':{m:{'value':None,'state':'skipped','reason':'fixture'} for m in ['faithfulness','reference_alignment','context_precision','context_recall']}})+'\n')
            (output/'summary.json').write_text(json.dumps({'judge_http_attempts_including_interrupted':2}))
            (output/'manifest.json').write_text(json.dumps({'protocol':{'version':'harness-eval-v4' if policy else 'legacy'},'protocol_hash':'new','samples_sha256':sha(Path(args[args.index('--samples')+1]).read_bytes())}))
            (output/'calls').mkdir()
            for i in range(2):(output/'calls'/f'{i}.request.json').write_text('{}')
    monkeypatch.setattr('workbench.evaluation.pilot.subprocess.run',command)
    result=run_rerun_cases(plan,root,out,request,{})
    assert result['completed']==20 and result['judge_http_attempts']==40
    assert result['statuses']['tool_error']==1 and len(calls)==40
    assert json.loads((out/'diagnostic-check.json').read_text())['passed'] is True
    again=run_rerun_cases(plan,root,out,request,{})
    assert again==result and len(calls)==40
    (out/'summary.json').unlink();(out/'comparison.json').unlink()
    def no_io(*a,**kw):raise AssertionError('completed recovery must not use HTTP or a paid command')
    monkeypatch.setattr('workbench.evaluation.pilot.subprocess.run',no_io)
    recovered=run_rerun_cases(plan,root,out,no_io,{},saved_only=True)
    assert recovered['completed']==20
    assert json.loads((out/'summary.json').read_text())['completed']==20
    assert (out/'comparison.json').exists()
    if policy:
        from workbench.evaluation.harness_v4_launch import completed_batch
        assert completed_batch(out,plan)
        assert json.loads((out/'progress.json').read_text())['status']=='completed'
    with pytest.raises(ValueError,match='published_revision_changed'):
        run_rerun_cases(plan,root,out,lambda *a:{'active_revision':'wrong'},{})


@pytest.mark.parametrize('policy',[None,'usability-v1'])
def test_unknown_diagnostic_outcomes_are_pending_and_do_not_admit_remaining_seventeen(tmp_path,monkeypatch,policy):
    import subprocess
    from workbench.evaluation.pilot import run_rerun_cases,prepare_rerun
    root,base,mapping=rerun_fixture(tmp_path);plan=prepare_rerun(root,base,mapping,'quality-v2');calls=[]
    if policy:plan.update(budget_policy=policy,verification_protocol='verification-v3.1',diagnostic_case_ids=['a','b','c','d','e'])
    def unknown(args,**kw):calls.append(args);raise subprocess.CalledProcessError(75,args)
    monkeypatch.setattr('workbench.evaluation.pilot.subprocess.run',unknown)
    result=run_rerun_cases(plan,root,tmp_path/'out',lambda method,route:{'active_revision':mapping[route.split('/')[-2].removeprefix('kb-')]},{})
    assert len(calls)==(1 if policy else 3) and result['completed']==0 and len(result['pending'])==(1 if policy else 3)
    assert result['answer_http_attempts']==0 and result['answer_attempt_count_incomplete'] is True
    assert result['judge_http_attempts']==0


def test_unknown_submission_reuses_request_key_and_revision_change_stops_resume(tmp_path,monkeypatch):
    import httpx,sys
    from workbench.evaluation.benchmark import main
    from workbench.tests.test_benchmark_data import sample
    data=tmp_path/'data';data.mkdir()
    case={'case_id':'q1','split':'evaluation','question':'q','reference_answer':'a','expected_status':'answered','gold_doc_ids':['doc'],'gold_evidence':[]}
    corpus={'doc_id':'doc','upload_filename':'doc.txt','body':'source text'}
    (data/'cases.jsonl').write_text(json.dumps(case)+'\n');(data/'corpus.jsonl').write_text(json.dumps(corpus)+'\n')
    (data/'manifest.json').write_text(json.dumps({'dataset_id':'dataset','artifacts':{p:sha((data/p).read_bytes()) for p in ['cases.jsonl','corpus.jsonl']}}))
    row=sample();keys=[];active=['r']
    def handler(request):
        if request.method=='POST':
            body=json.loads(request.content);keys.append(body['request_key'])
            assert set(body)=={'question','kb_ids','config','request_key','engine','agent_config'}
            assert body['engine']=='legacy' and body['agent_config'] is None
            if len(keys)==1:raise httpx.ReadTimeout('unknown after accepted',request=request)
            return httpx.Response(202,json={'run_id':'r1'})
        if request.url.path.endswith('/indexes'):return httpx.Response(200,json={'active_revision':active[0]})
        return httpx.Response(200,json=row['raw_retrieval'] if request.url.path.endswith('/retrieval') else row['source_run'])
    client=httpx.Client;monkeypatch.setattr(httpx,'Client',lambda **kw:client(transport=httpx.MockTransport(handler),**kw))
    monkeypatch.setenv('RAG_BENCH_SESSION','synthetic')
    args=['bench','--dataset',str(data),'--output',str(tmp_path/'out'),'--kb-id','kb','--expected-revision','r','--case-id','q1','--strategy','H','--execute','--batch-model-budget','6']
    monkeypatch.setattr(sys,'argv',args)
    with pytest.raises(SystemExit) as exc:main()
    assert exc.value.code==75
    monkeypatch.setattr(sys,'argv',args+['--resume']);main()
    assert len(keys)==2 and keys[0]==keys[1]
    main();assert len(keys)==2
    active[0]='changed'
    with pytest.raises(ValueError,match='published_revision_changed'):main()
    assert len(keys)==2


def test_diagnostic_gate_checks_protocol_citations_rerank_and_attempts():
    from workbench.evaluation.pilot import diagnostic_check
    from workbench.tests.test_benchmark_data import sample
    from copy import deepcopy
    row=sample();row['usage']={'calls':[{'id':'c','purpose':'rerank','status':'received','attempts':1}]}
    row['source_run']['verification']={'protocol':'verification-v2','final_claims':[{'text':'a','citations':['E1']}]}
    assert diagnostic_check([row])['passed']
    for change in ['legacy','foreign','budget','rerank']:
        bad=deepcopy(row)
        if change=='legacy':bad['source_run']['verification']['protocol']='old'
        if change=='foreign':bad['source_run']['verification']['final_claims'][0]['citations']=['EX']
        if change=='budget':bad['usage']['calls'][0]['attempts']=15
        if change=='rerank':bad['usage']['calls']=[]
        assert not diagnostic_check([bad])['passed']


def test_shared_provider_rejection_stops_even_when_answer_used_fallback():
    from workbench.evaluation.pilot import assert_provider_health
    for status in [401,403,429]:
        with pytest.raises(ValueError,match='shared_provider_failure'):
            assert_provider_health({'usage':{'calls':[{'status':'rejected','http_status':status}]}})
    assert_provider_health({'usage':{'calls':[{'status':'received','http_status':200}]}})
    with pytest.raises(ValueError,match='shared_provider_failure'):
        assert_provider_health({'source_run':{'stop_reason':'embedding_not_configured'}})


def test_published_source_preflight_checks_real_revision_rows_and_asset_bytes(tmp_path):
    from workbench.storage.database import Database
    from workbench.storage.schema import Base,User,KnowledgeBase,Document,DocumentVersion,ContentRevision,IndexRevision,RevisionDocument
    from workbench.evaluation.pilot import verify_rerun_sources
    database=Database('sqlite:///'+str(tmp_path/'source.db'));Base.metadata.create_all(database.engine)
    asset=tmp_path/'original.txt';asset.write_text('original bytes');digest=sha(asset.read_bytes())
    with database.transaction() as db:
        db.add(User(id='u',email='synthetic@example.invalid',password_hash='not-a-real-hash'));db.flush()
        db.add(KnowledgeBase(id='kb',name='synthetic',created_by='u'));db.flush()
        db.add(Document(id='d',kb_id='kb',name='original.txt'));db.flush()
        db.add(DocumentVersion(id='v',document_id='d',kb_id='kb',number=1,sha256=digest,asset_path='original.txt',byte_size=14,media_type='text/plain'));db.flush()
        db.add(ContentRevision(id='c',document_version_id='v',config_fingerprint='config',parser_config={},content_hash='content'));db.flush()
        db.add(IndexRevision(id='r',kb_id='kb',source_generation=0,status='ready',manifest={},config_fingerprint='config',storage_path='synthetic'));db.flush()
        db.add(RevisionDocument(revision_id='r',document_id='d',document_version_id='v',content_revision_id='c'))
        db.get(KnowledgeBase,'kb').active_index_revision_id='r'
    plan={'libraries':{'test':{'kb_id':'kb','revision_id':'r','sources':[{'document_id':'d','version_id':'v','sha256':digest}]}}}
    verify_rerun_sources(database,plan,tmp_path)
    asset.write_text('tampered bytes')
    with pytest.raises(ValueError,match='source_hash'):verify_rerun_sources(database,plan,tmp_path)
    asset.write_text('original bytes')
    with database.transaction() as db:db.get(IndexRevision,'r').status='invalidated'
    with pytest.raises(ValueError,match='not_published'):verify_rerun_sources(database,plan,tmp_path)
    database.engine.dispose()


def new_layout_fixture(tmp_path):
    from workbench.evaluation.pilot import prepare_rerun
    root,old,mapping=rerun_fixture(tmp_path)
    plan=prepare_rerun(root,old,mapping,'baseline-v2')
    base=tmp_path/'new-baseline';base.mkdir()
    (base/'state.json').write_text(json.dumps({'plan':plan}))
    for kind,_ in [('telequad',7),('multihop',7),('techqa',6)]:
        for path in (old/kind/'answers/rows').glob('*.json'):
            row=json.loads(path.read_text());folder=base/'cases'/kind/sha(row['case_id'])[:32]/'answers';folder.mkdir(parents=True)
            (folder/'samples.jsonl').write_text(json.dumps(row)+'\n')
    return root,base,mapping


def test_new_baseline_layout_loads_original_cases_sources_without_copying_answers(tmp_path):
    from workbench.evaluation.pilot import load_baseline_snapshot,prepare_rerun
    root,base,mapping=new_layout_fixture(tmp_path)
    snapshot=load_baseline_snapshot(base)
    assert len(snapshot['rows'])==20
    assert sum(len(x['sources']) for x in snapshot['libraries'].values())==122
    plan=prepare_rerun(root,base,mapping,'harness-v3')
    assert len(plan['execution_order'])==20 and plan['baseline']==str(base.resolve())
    assert not (tmp_path/'output').exists()


def test_new_layout_rejects_missing_duplicate_and_source_hash_change(tmp_path):
    from workbench.evaluation.pilot import prepare_rerun
    root,base,mapping=new_layout_fixture(tmp_path)
    state=json.loads((base/'state.json').read_text());state['plan']['libraries']['telequad']['sources'][0]['sha256']='bad'
    (base/'state.json').write_text(json.dumps(state))
    with pytest.raises(ValueError,match='source.*hash'):prepare_rerun(root,base,mapping,'v3')


def test_diagnostic_id_list_rejects_ambiguous_duplicate_or_foreign_ids(tmp_path):
    from workbench.evaluation.pilot import prepare_rerun
    root,base,mapping=rerun_fixture(tmp_path)
    for ids in [['not-fixed'],['0','0'],['0']]:
        with pytest.raises(ValueError,match='diagnostic'):prepare_rerun(root,base,mapping,'v3',diagnostic_case_ids=ids)


def test_harness_launcher_defaults_to_preflight_and_requires_explicit_execute(tmp_path):
    import subprocess
    import os
    fake=tmp_path/'python';capture=tmp_path/'args'
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CAPTURE"\n');fake.chmod(0o700)
    script=Path(__file__).resolve().parents[2]/'scripts/run_eval20_harness_v3.sh'
    env={**os.environ,'WORKBENCH_PYTHON':str(fake),'CAPTURE':str(capture)}
    first=subprocess.run(['bash',str(script)],env=env,capture_output=True,text=True)
    assert first.returncode==0,first.stderr
    assert '--execute' not in capture.read_text().splitlines()
    second=subprocess.run(['bash',str(script),'--execute'],env=env,capture_output=True,text=True)
    assert second.returncode==0 and '--execute' in capture.read_text().splitlines()


def test_completed_harness_batch_does_not_need_runtime_or_models(tmp_path):
    from workbench.evaluation.harness_launch import completed_batch
    plan={'execution_order':[{'dataset':'d','case_id':str(i)} for i in range(20)]}
    assert not completed_batch(tmp_path,plan)
    for item in plan['execution_order']:
        folder=tmp_path/'cases'/'d'/sha(item['case_id'])[:32]
        for label,name in [('answers','samples'),('scores','scores')]:
            (folder/label).mkdir(parents=True)
            (folder/label/(name+'.jsonl')).write_text(json.dumps({'case_id':item['case_id']})+'\n')
    # Completion needs valid provenance, not file count alone.
    with pytest.raises(ValueError):completed_batch(tmp_path,plan)


def test_frozen_guard_runs_before_each_new_case_spend(tmp_path,monkeypatch):
    from workbench.evaluation.pilot import run_rerun_cases,prepare_rerun
    root,base,mapping=rerun_fixture(tmp_path);plan=prepare_rerun(root,base,mapping,'test')
    calls=[]
    monkeypatch.setattr('workbench.evaluation.pilot.subprocess.run',lambda *a,**kw:calls.append(a))
    def guard():raise ValueError('frozen_source_changed')
    with pytest.raises(ValueError,match='frozen_source_changed'):
        run_rerun_cases(plan,root,tmp_path/'out',lambda *a:{'active_revision':'x'},{},frozen_guard=guard)
    assert calls==[]


def test_historical_not_indexed_runs_do_not_block_idle_detection(tmp_path):
    from workbench.evaluation.harness_launch import active_tasks
    from workbench.storage.database import Database
    from workbench.storage.schema import Base,QueryRun,Job,RagasTask
    from sqlalchemy import event
    database=Database('sqlite:///'+str(tmp_path/'tasks.db'));Base.metadata.create_all(database.engine)
    @event.listens_for(database.engine,'before_cursor_execute',retval=True)
    def postgres_read_only_statement(connection,cursor,statement,parameters,context,many):
        return ('SELECT 1',parameters) if statement=='SET TRANSACTION READ ONLY' else (statement,parameters)
    from workbench.storage.schema import User,Conversation
    with database.transaction() as db:
        db.add(User(id='u',email='operator@example.invalid',password_hash='unused'));db.flush()
        db.add(Conversation(id='c',user_id='u',title='fixture'));db.flush()
        db.add(QueryRun(id='r',user_id='u',conversation_id='c',request_key='key',question='q',status='not_indexed',scope={},config={}))
    assert active_tasks(database)['QueryRun']==0
    with database.transaction() as db:db.get(QueryRun,'r').status='running'
    assert active_tasks(database)['QueryRun']==1
    database.engine.dispose()


def test_legacy_execute_prepares_answers_and_scores_after_reused_index(tmp_path,monkeypatch):
    import contextlib,httpx
    from types import SimpleNamespace as NS
    from workbench.evaluation import pilot
    from workbench.storage.database import Database
    from workbench.storage.schema import Base,User
    from workbench.configuration.service import ConfigService
    root,base,mapping=rerun_fixture(tmp_path);plan=pilot.make_plan(root)
    database=Database('sqlite:///'+str(tmp_path/'db'));Base.metadata.create_all(database.engine)
    with database.transaction() as db:db.add(User(id='u',email='operator@example.invalid',password_hash='unused'))
    service=NS(_lock=contextlib.nullcontext,_json=lambda *a:['u'])
    monkeypatch.setattr('workbench.configuration.service.ConfigService',lambda:service)
    monkeypatch.setattr('workbench.configuration.runtime.effective_key',lambda *a:'effective')
    monkeypatch.setattr('workbench.storage.database.Database',lambda *a:database)
    monkeypatch.setattr(pilot,'ROOT',tmp_path)
    values={'WORKBENCH_DATABASE_URL':'unused','WORKBENCH_BUILD_PROFILE':'budgeted_index','WORKBENCH_INDEX_POLICY':'full','WORKBENCH_COMMUNITY_REPORTS':'off'}
    monkeypatch.setattr(pilot,'validate_runtime',lambda *a:(values,'revision'))
    output=tmp_path/'output';output.mkdir()
    original=json.loads((base/'state.json').read_text());current=original['datasets']['telequad']
    for upload in current['uploads'].values():upload['job_id']='j'
    current['build']={'job_id':'build','revision_id':'r'}
    (output/'state.json').write_text(json.dumps({'plan':plan,'config_revision':'revision','effective_key':'effective','datasets':{'telequad':current}}))
    def handler(request):
        if '/api/jobs/' in request.url.path:value={'status':'succeeded'}
        elif request.url.path.endswith('/documents'):value={'total':34}
        elif request.url.path.endswith('/indexes'):value={'active_revision':'r','items':[{'id':'r','job_id':'build','status':'ready'}]}
        else:raise AssertionError(str(request.url))
        return httpx.Response(200,json=value)
    real=httpx.Client;monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))
    commands=[]
    def invoke(command,**kw):
        commands.append(command);dest=Path(command[command.index('--output')+1]);dest.mkdir(parents=True,exist_ok=True)
        (dest/('summary.json' if '--samples' in command else 'samples.jsonl')).write_text('{}')
    monkeypatch.setattr(pilot.subprocess,'run',invoke)
    args=NS(dataset=root,output=output,smoke_one=True,smoke_attempt=1,user_id='u',retry_failed_build=None)
    pilot.execute(args,plan)
    assert len(commands)==2 and '--samples' in commands[1]
