"""Auditable offline scoring; synthetic reviewer fixtures are not human gold."""
import json
import pytest
from workbench.evaluation.agent_portfolio import DatasetCase,score_case,summarize_scores,variant_policy,case_hash,artifact_hash

def case(**changes):
    return DatasetCase.model_validate({'case_id':'q','document_family':'f','split':'dev','category':'text','question':'q',
        'reference_facts':['fact'],'evidence_groups':[[{'document_id':'a','locator':{'page':1}},{'document_id':'b','locator':{'page':2}}],[{'document_id':'c','locator':{'page':3}}]],
        'needs_vision':False,'expected_status':'answer','review_status':'single_reviewed',**changes})

def artifact(**changes):
    return {'case_id':'q','status':'answered','answer':'fact','claims':[{'text':'fact','citations':['E1']}],
        'sources':[{'document_id':'a','locator':{'page':1}}],'model_calls':[{'status':'received','usage':{'total_tokens':12}},{'status':'response_unknown','usage':None}],
        'events':[],'source_open_results':[True],**changes}

def review(c,a,**changes):
    return {'gold':{'reviewer_id':'synthetic-review-fixture','case_hash':case_hash(c),'approved':True},
        'run':{'reviewer_id':'synthetic-review-fixture','artifact_hash':artifact_hash(a),'correctness':1.,'claim_support':[True],**changes}}

def test_sources_are_and_within_group_and_or_across_alternatives():
    c=case();a=artifact()
    assert score_case(c,a,review(c,a))['complete_source_group']==0
    a['sources'].append({'document_id':'b','locator':{'page':2}})
    assert score_case(c,a,review(c,a))['complete_source_group']==1
    a['sources']=[{'document_id':'c','locator':{'page':3}}]
    assert score_case(c,a,review(c,a))['complete_source_group']==1

def test_missing_or_stale_human_review_stays_null_and_refusal_counts_zero():
    c=case();a=artifact(status='refused',answer='')
    assert score_case(c,a,None)['answer_correctness'] is None
    assert score_case(c,a,review(c,a))['answer_correctness']==0
    r=review(c,a);r['run']['artifact_hash']='stale'
    with pytest.raises(ValueError,match='review_artifact_mismatch'):score_case(c,a,r)

def test_failed_requests_count_and_unknown_usage_never_becomes_zero():
    c=case();a=artifact();score=score_case(c,a,review(c,a))
    assert score['model_calls']==2 and score['unknown_usage_calls']==1
    assert score['total_tokens'] is None and score['known_tokens']==12

def test_text_vision_and_unreadable_denominators_are_separate():
    text=case();a=artifact(events=[{'kind':'tool_started','payload':{'tool':'read_image'}}])
    visual=case(case_id='v',needs_vision=True,category='visual',expected_status='unreadable');b=artifact(case_id='v',status='refused')
    scores=[score_case(text,a,review(text,a)),score_case(visual,b,review(visual,b))]
    total=summarize_scores(scores)
    assert total['unnecessary_vision']['denominator']==1 and total['unnecessary_vision']['value']==1
    assert total['unreadable']['denominator']==1

@pytest.mark.parametrize('variant',['B0','B1','B2','B3','B4'])
def test_variants_are_executable_distinct_policies(variant):
    policy=variant_policy(variant)
    from workbench.api.chat import Submit
    body={**policy['request'],'question':'synthetic','kb_ids':['kb'],'request_key':'fixture-request'}
    Submit.model_validate(body)
    assert body['config']['max_model_calls']==14
    assert body['config']['image_policy']==('off' if variant in {'B0','B1'} else 'fixed' if variant=='B2' else 'auto')

def test_cli_zero_budget_never_constructs_http_client(tmp_path,monkeypatch):
    import httpx
    from scripts.run_agent_portfolio import main
    monkeypatch.setattr(httpx,'Client',lambda *a,**k:pytest.fail('zero budget cannot use network'))
    out=tmp_path/'report'
    assert main(['--manifest','examples/agent-demo/manifest.json','--variant','B4','--max-model-calls','0','--output',str(out)])==0
    report=json.loads((out/'report.json').read_text())
    assert report['mode']=='plan_only_no_network' and report['model_calls']==0
    assert report['quality']['answer_correctness'] is None

def test_fixed_vision_policy_uses_known_assets_without_a_model_choice(tool_context):
    from workbench.agent.controller import run_controller
    from workbench.domain.contracts import AgentConfig,RetrievalConfig
    from workbench.agent.tool_contracts import ActionDecision,ToolResult
    tool_context.config=RetrievalConfig(image_policy='fixed');tool_context.agent_config=AgentConfig();tool_context.question='Inspect synthetic'
    tool_context.scope=tool_context.scope.model_copy(update={'attachment_ids':['asset']})
    # Authorization is separately exercised by the real execute_tool tests.
    tool_context.scope=tool_context.scope.model_copy(update={'attachment_ids':[]})
    calls=[];choices=iter([ActionDecision(action='search_text',task_id='original',arguments={'query':'q'}),ActionDecision(action='answer',task_id='original')])
    def execute(context,action):
        calls.append(action.name)
        return ToolResult(tool_call_id=str(len(calls)),evidence_ids=['E'+str(len(calls))],evidence=[{'evidence_id':'E'+str(len(calls)),
            'source_kind':'image' if action.name=='read_image' else 'text','chunk_id':str(len(calls)),'asset_refs':['asset'],'spans':[]}])
    state=run_controller(tool_context,decide=lambda *a:next(choices),execute=execute)
    assert calls==['search_text','read_image'] and state.stop_reason=='answer_ready'

from workbench.tests.test_agent_media_tools import tool_context
from workbench.tests.test_media_contracts import media_platform

def test_benchmark_and_ragas_reconstruct_visual_observation_instead_of_empty_excerpt():
    from workbench.tests.test_benchmark_data import sample
    from workbench.evaluation.benchmark import sample_from_run
    from workbench.evaluation.ragas_runner import validate_samples
    from workbench.evaluation.files import sha
    row=sample();run=row['source_run'];diag=row['raw_retrieval'];e=diag['evidence'][0]
    e.update(source_kind='image',excerpt='',observations=[{'method':'vision','uncertainty':'high','text':'Visible synthetic arrow'}])
    unit='[E1] doc.txt\nDerived vision observation (uncertainty=high): Visible synthetic arrow\n'
    run['context_bundle'].update(sent_text=unit,sent_text_hash=sha(unit))
    c={'case_id':'q1','question':'q','reference_answer':'a','expected_status':'answered','gold_doc_ids':['doc'],'gold_evidence':[]}
    new=sample_from_run(c,run,diag,[{'doc_id':'doc','upload_filename':'doc.txt','body':'source'}],'dataset','B4')
    assert new['retrieved_contexts']==[unit]
    validate_samples([new])

def test_partial_usage_is_not_complete_accounting():
    c=case();a=artifact(model_calls=[{'status':'received','usage':{'completion_tokens':3}}])
    result=score_case(c,a,review(c,a))
    assert result['total_tokens'] is None and result['known_tokens']==3 and result['unknown_usage_calls']==1

def test_zero_budget_execute_is_rejected_before_network(tmp_path,monkeypatch):
    import httpx
    from scripts.run_agent_portfolio import main
    monkeypatch.setattr(httpx,'Client',lambda **kw:pytest.fail('zero budget cannot create a client'))
    with pytest.raises(SystemExit):main(['--manifest','examples/agent-demo/manifest.json','--variant','B4','--max-model-calls','0',
        '--output',str(tmp_path/'out'),'--execute','--base-url','http://fixture.invalid','--bindings',str(tmp_path/'binding'),
        '--cookie-file',str(tmp_path/'cookie'),'--allow-unreviewed-dev'])

def test_flat_top_k_ablation_is_explicit_and_does_not_mutate_source_groups():
    from workbench.retrieval.context import build_flat_context,build_context
    from workbench.tests.test_specialized import ev
    evidence=ev('one',graph_paths=[{'sources':['one','two']}])
    assert build_context([evidence],1000).evidence_ids==[]
    result=build_flat_context([evidence],1000,1)
    assert result.evidence_ids==['Eone'] and result.renderer=='flat-top-k-ablation-v1'
    assert evidence.graph_paths[0]['sources']==['one','two']

def test_collector_sends_no_gold_and_preserves_failed_model_attempts(tmp_path):
    import httpx
    from scripts.run_agent_portfolio import collect
    c=case();requests=[];policy=variant_policy('B4')
    run={'id':'run','status':'answered','question':'q','answer':'fact','created_at':'2026-01-01T00:00:00',
        'scope':{'revisions':{'kb':'rev'}},'config':{'providers':{'chat':'fingerprint'}},'citations':['E1'],
        'verification':{'final_claims':[{'text':'fact','citations':['E1']}]},
        'usage':{'calls':[{'status':'rejected','usage':None},{'status':'received','usage':{'total_tokens':12}}]}}
    def respond(request):
        if request.method=='POST':requests.append(json.loads(request.content));return httpx.Response(202,json={'run_id':'run'})
        if request.url.path.endswith('/retrieval'):return httpx.Response(200,json={'evidence':[{'evidence_id':'E1','in_context':True}],
            'execution_events':[],'raw_events':[]})
        if '/sources/' in request.url.path:return httpx.Response(200,json={'document_id':'actual','spans':[{'locator':{'page':1}}]})
        return httpx.Response(200,json=run)
    with httpx.Client(base_url='http://fixture.invalid',transport=httpx.MockTransport(respond)) as client:
        a=collect(client,c,{'kb_ids':['kb'],'revisions':{'kb':'rev'},'document_ids':{'actual':'a'}},policy,tmp_path/'row',{'chat':'fingerprint'})
    assert requests[0]['question']=='q' and 'reference_facts' not in requests[0]
    assert a['model_calls'][0]['status']=='rejected' and a['sources'][0]['document_id']=='a'
    assert (tmp_path/'row'/'request.json').exists()

def test_paired_analysis_excludes_missing_reviews_and_keeps_family_unit():
    from workbench.evaluation.agent_portfolio import paired_comparison
    a={'case_id':'q','case_hash':'same','document_family':'family','answer_correctness':0.5}
    b={**a,'answer_correctness':1.}
    assert paired_comparison([a],[b])=={'paired_families':1,'mean_delta':0.5,'ci95':None}
    assert paired_comparison([a],[{**b,'answer_correctness':None}])['mean_delta'] is None
    with pytest.raises(ValueError,match='paired_gold_mismatch'):paired_comparison([a],[{**b,'case_hash':'changed'}])
