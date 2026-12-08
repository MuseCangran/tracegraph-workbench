"""Engine identity and actual trace are part of the evaluation contract."""
import json
from pathlib import Path
import pytest
from workbench.evaluation import benchmark, pilot


def test_request_explicitly_selects_agent_and_freezes_complete_standard_budget():
    config=benchmark.config_for('Specialized',budget_policy='usability-v1')
    agent=benchmark.agent_config_for('agent-v1','standard','usability-v1',24,600)
    plan={'config':config,'engine':'agent-v1','agent_config':agent,'kb_id':'kb'}
    body=benchmark.request_body({'case_id':'case','question':'Question?','reference_answer':'SECRET','gold_doc_ids':['SECRET']},plan,'batch')
    assert body['engine']=='agent-v1' and body['agent_config']==agent
    assert agent['profile']=='standard'
    assert (agent['max_model_calls'],agent['deadline_seconds'],agent['max_actions'],agent['max_search_rounds'])==(24,600,12,4)
    assert 'SECRET' not in json.dumps(body)
    from workbench.api.chat import Submit
    parsed=Submit.model_validate(body)
    assert parsed.agent_config.model_dump()==agent


def test_engine_and_agent_config_are_part_of_frozen_signature():
    common={'providers':{},'retrieval':{'verify':True}}
    legacy=benchmark.requested_config({**common,'engine':'legacy','agent_config':None})
    agent=benchmark.requested_config({**common,'engine':'agent-v1','agent_config':{'profile':'standard'}})
    assert legacy!=agent


def test_actual_engine_and_trace_fail_closed():
    expected=benchmark.agent_config_for('agent-v1','standard','usability-v1',24,600)
    plan={'engine':'agent-v1','agent_config':expected}
    run={'config':{'engine':'legacy','agent_config':None}}
    with pytest.raises(ValueError,match='engine_config_mismatch'):
        benchmark.assert_engine_identity(run,plan)
    run['config']={'engine':'agent-v1','agent_config':expected}
    benchmark.assert_engine_identity(run,plan)
    with pytest.raises(ValueError,match='agent_execution_trace_missing'):
        benchmark.assert_agent_trace(run,{'execution_events':[{'kind':'task_plan'},{'kind':'task_assessment'}]})
    benchmark.assert_agent_trace(run,{'execution_events':[{'kind':'agent_decision'},{'kind':'agent_observation'}]})


def test_rerun_command_explicit_engine_profile_and_hard_ceiling(tmp_path):
    command=pilot.rerun_commands(tmp_path,tmp_path/'case','kb','revision','case','harness-eval-v4','usability-v1',engine='agent-v1',agent_profile='standard')[0][1]
    for flag,value in {'--engine':'agent-v1','--agent-profile':'standard','--model-budget':'24','--batch-model-budget':'24','--deadline-seconds':'600'}.items():
        assert command[command.index(flag)+1]==value


def test_legacy_remains_explicit_and_cannot_accept_agent_config():
    assert benchmark.agent_config_for('legacy') is None
    body=benchmark.request_body({'case_id':'c','question':'q'},{'kb_id':'k','config':{},'engine':'legacy','agent_config':None},'b')
    assert body['engine']=='legacy' and body['agent_config'] is None


def test_new_launcher_fixed_identity_has_one_twenty_case_batch():
    from workbench.evaluation.harness_v5_launch import configure_agent_plan
    plan=configure_agent_plan({'execution_order':[{}]*20})
    assert plan['engine']=='agent-v1' and plan['agent_config']['profile']=='standard'
    assert plan['question_http_attempt_limit']==24 and plan['total_question_http_attempt_limit']==480
    assert plan['judge_per_case']==40 and plan['judge_http_attempt_limit']==800
    assert plan['verification_protocol']=='verification-v3.2'
    assert plan['question_deadline_seconds']==600
    with pytest.raises(ValueError,match='fixed20_required'):
        configure_agent_plan({'execution_order':[{}]*21})


def test_original_document_scope_and_source_manifest_are_frozen_in_request():
    plan={'kb_id':'kb','config':{},'engine':'agent-v1','agent_config':{},
          'document_ids':['document-a'],'source_manifest_id':'a'*64}
    body=benchmark.request_body({'case_id':'c','question':'What is this document about?','gold_doc_ids':['not-used']},plan,'batch')
    assert body['document_ids']==['document-a']
    assert body['source_manifest_id']=='a'*64
    assert 'not-used' not in json.dumps(body)
    run={'scope':{'document_ids':['document-b'],'source_manifest_id':'a'*64}}
    with pytest.raises(ValueError,match='run_input_scope_mismatch'):
        benchmark.assert_input_scope(run,plan)


def test_valid_no_tool_stop_preserves_refusal_but_does_not_claim_observation():
    run={'status':'refused','config':{'engine':'agent-v1'}}
    trace={'execution_events':[{'kind':'agent_decision','payload':{'action':'stop'}},
                               {'kind':'agent_stopped','payload':{'action_step':0}}]}
    assert benchmark.assert_agent_trace(run,trace)=={'engine':'agent-v1','decision_observed':True,'observation_observed':False,'outcome':'stopped_without_tool'}


def test_failed_controller_before_decision_remains_failure_not_engine_proof():
    run={'status':'tool_error','config':{'engine':'agent-v1'}}
    trace={'execution_events':[{'kind':'agent_stopped','payload':{'action_step':0,'reason':'model_call_budget_exceeded'}}]}
    assert benchmark.assert_agent_trace(run,trace)['outcome']=='controller_stopped_before_decision'
    assert not benchmark.assert_agent_trace(run,trace)['decision_observed']


def test_executed_tool_without_observation_is_invalid():
    run={'config':{'engine':'agent-v1'}}
    trace={'execution_events':[{'kind':'agent_decision','payload':{'action':'search_text'}},
                               {'kind':'agent_stopped','payload':{'action_step':1}}]}
    with pytest.raises(ValueError,match='agent_execution_trace_missing'):
        benchmark.assert_agent_trace(run,trace)


def test_benchmark_cli_transmits_and_checks_actual_agent_engine(tmp_path,monkeypatch):
    import httpx,sys
    from workbench.evaluation.files import sha
    from workbench.tests.test_benchmark_data import sample
    data=tmp_path/'data';data.mkdir()
    case={'case_id':'q1','split':'evaluation','question':'q','reference_answer':'a','expected_status':'answered','gold_doc_ids':['doc'],'gold_evidence':[]}
    corpus={'doc_id':'doc','upload_filename':'doc.txt','body':'source text'}
    for name,value in [('cases.jsonl',case),('corpus.jsonl',corpus)]:
        (data/name).write_text(json.dumps(value)+'\n')
    (data/'manifest.json').write_text(json.dumps({'dataset_id':'dataset','artifacts':{p:sha((data/p).read_bytes()) for p in ['cases.jsonl','corpus.jsonl']}}))
    row=sample();agent=benchmark.agent_config_for('agent-v1','standard','usability-v1',24,600)
    config=benchmark.config_for('Specialized',24,False,600,'usability-v1')
    row['source_run']['config'].update(engine='agent-v1',agent_config=agent,retrieval=config,requested_retrieval=config)
    row['raw_retrieval']['execution_events']=[{'kind':'agent_decision'},{'kind':'agent_observation'}]
    requests=[]
    def handler(request):
        if request.method=='POST':
            body=json.loads(request.content);requests.append(body)
            assert body['engine']=='agent-v1' and body['agent_config']==agent
            return httpx.Response(202,json={'run_id':'r1'})
        if request.url.path.endswith('/indexes'):return httpx.Response(200,json={'active_revision':'r'})
        return httpx.Response(200,json=row['raw_retrieval'] if request.url.path.endswith('/retrieval') else row['source_run'])
    client=httpx.Client;monkeypatch.setattr(httpx,'Client',lambda **kw:client(transport=httpx.MockTransport(handler),**kw))
    monkeypatch.setenv('RAG_BENCH_SESSION','synthetic')
    args=['bench','--dataset',str(data),'--output',str(tmp_path/'out'),'--kb-id','kb','--expected-revision','r','--case-id','q1','--strategy','Specialized','--execute','--batch-model-budget','24','--model-budget','24','--deadline-seconds','600','--budget-policy','usability-v1','--engine','agent-v1','--agent-profile','standard']
    monkeypatch.setattr(sys,'argv',args);benchmark.main()
    saved=json.loads((tmp_path/'out/samples.jsonl').read_text())
    assert saved['config']['engine']=='agent-v1'
    assert saved['engine_validation']['outcome']=='decision_and_observation'
    frozen=json.loads((tmp_path/'out/batch.json').read_text())['plan']
    assert frozen['agent_config']==agent and frozen['engine']=='agent-v1'
    monkeypatch.setattr(sys,'argv',args+['--resume']);benchmark.main()
    assert len(requests)==1


def test_confirmed_refusal_passes_structure_gate_only_with_actual_recovery_attempt():
    from workbench.tests.test_benchmark_data import sample
    row=sample();row['status']='refused';row['usage']={'calls':[{'id':'a','purpose':'answer_repair','status':'received','attempts':1},{'id':'r','purpose':'rerank','status':'received','attempts':1}]}
    row['source_run']['verification']={'protocol':'verification-v3.2','status':'model_confirmed_refusal','reason':'empty_claims','recovery':{'kind':'refusal_review','attempted':True}}
    assert pilot.diagnostic_check([row],'verification-v3.2')['passed']
    row['source_run']['verification']['recovery']['attempted']=False
    assert not pilot.diagnostic_check([row],'verification-v3.2')['passed']


def test_v32_true_empty_evidence_is_business_outcome_not_protocol_failure():
    row={'case_id':'empty','run_id':'r','status':'no_evidence','usage':{'calls':[]},
         'source_run':{'verification':{},'context_bundle':{'evidence_ids':[]}},'raw_retrieval':{'evidence':[]}}
    assert pilot.diagnostic_check([row],'verification-v3.2')['passed']
    row['source_run']['verification']={'service_error':True,'error':'verification_format_error'}
    assert not pilot.diagnostic_check([row],'verification-v3.2')['passed']
    row['source_run']['verification']={}
    row['source_run']['context_bundle']['evidence_ids']=['e1']
    assert not pilot.diagnostic_check([row],'verification-v3.2')['passed']
