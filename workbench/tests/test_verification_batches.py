import json
import pytest
from workbench.agent.claim_review import validate_review_v3,decide_answer_v3
from workbench.agent.verification import Answer
from workbench.tests.test_specialized import ev


def answer_fixture():
    answer=Answer(status='answered',claims=[{'text':'one','citations':['Ea']}],missing=[])
    raw={'claims':[{'index':0,'support':'supported','kind':'domain_fact','anchors':[{'evidence_id':'Ea','quote':'one'}],'reason':'same source'}],
         'requirements':[{'text':'core','status':'fulfilled','claim_indexes':[0],'reason':'covered'}], 'gaps':[]}
    return answer,raw,{'Ea':ev('a','one')}


def test_requirements_and_gaps_downgrade_locally():
    answer,raw,evidence=answer_fixture()
    raw['requirements'].append({'bad':'requirement'})
    # Existing public validator is the baseline; v3.1 opt-in activates local recovery.
    from workbench.agent import claim_review
    validator=getattr(claim_review,'validate_review_v31',validate_review_v3)
    review,errors=validator(json.dumps(raw),answer,evidence)
    assert review.claims[0].support=='supported'
    assert decide_answer_v3(answer,review,set(evidence)).status=='partial'
    assert errors


def test_partial_requires_valid_core_mapping():
    answer,raw,evidence=answer_fixture();raw['requirements']=[{'bad':'core'}]
    from workbench.agent import claim_review
    validator=getattr(claim_review,'validate_review_v31',validate_review_v3)
    review,errors=validator(json.dumps(raw),answer,evidence)
    assert decide_answer_v3(answer,review,set(evidence)).status=='refused'
    assert errors


def test_three_shards_keep_all_counter_sources():
    from workbench.agent.verification_payload import build_verification_payload
    from workbench.agent.verification_batches import plan_verification_batches,batch_request
    answer,raw,evidence=answer_fixture();evidence['Eb']=ev('b','counterevidence')
    answer=Answer(status='answered',claims=[{'text':str(i)+'x'*1600,'citations':['Ea']} for i in range(3)],missing=[])
    payload=build_verification_payload('q',answer,evidence,{'unknown_candidate':{'conditions':['AND','except DR']}})
    # Restored verifier rules add prompt bytes; this remains a three-shard fixture.
    limits={'max_input_bytes':10000,'max_output_tokens':8192,'proxy_input_tokens':100000}
    batches=plan_verification_batches(payload,limits)
    assert len(batches)==3
    assert [i for b in batches for i in b['original_indexes']]==[0,1,2]
    for batch in batches:
        assert batch['source_table']==payload['source_table']
        assert batch['source_diagnostics']==payload['source_diagnostics']
        assert batch_request(batch,limits)['manifest']['allowed']
    with pytest.raises(ValueError,match='capacity'):
        plan_verification_batches(payload,{**limits,'max_input_bytes':2000})


def test_coverage_cannot_publish_uncited_support():
    from workbench.agent.verification_batches import merge_verification_batches
    from workbench.domain.contracts import fingerprint
    answer,raw,evidence=answer_fixture()
    raw['claims'][0]['support']='unknown';raw['claims'][0]['anchors']=[]
    receipt={'payload_hash':'p','source_hash':'s','run_binding':'r','original_indexes':[0],
             'claim_hashes':[fingerprint(answer.claims[0].model_dump())],'review':raw}
    merged=merge_verification_batches(answer,[receipt],{**receipt,'review':{**raw,'claims':[]}})
    from workbench.agent.claim_review import validate_review_v31
    review,_=validate_review_v31(json.dumps(merged),answer,evidence)
    assert decide_answer_v3(answer,review,set(evidence)).status=='refused'
    with pytest.raises(ValueError,match='stale'):
        merge_verification_batches(answer,[receipt],{**receipt,'source_hash':'old'})


def test_shard_manifest_matches_prompt_mode_wire(monkeypatch):
    import hashlib,httpx
    from types import SimpleNamespace as NS
    from workbench.tests.test_model_providers import mock_http
    from workbench.models.providers import Provider,ProviderConfig
    from workbench.agent.answering import QueryAnswering
    from workbench.domain.contracts import RetrievalConfig,QueryScope
    answer,raw,evidence=answer_fixture();sent=[]
    def respond(request):
        sent.append(request.content)
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(raw)},'finish_reason':'stop'}]})
    mock_http(monkeypatch,respond)
    provider=Provider(ProviderConfig('chat','http://fixture.invalid','m',json_mode='prompt'),request_policy={'profile':'standard'})
    run=NS(run_id='r',spec=NS(question='q',config=RetrievalConfig(budget_policy='usability-v1',profile='standard'),
        scope=QueryScope(user_id='u',revisions={},permission_epochs={})))
    answering=QueryAnswering(run,provider)
    answering.check_support_batches(answer,{},evidence)
    assert answering.batch_receipts[0]['request_manifest']['request_hash']==hashlib.sha256(sent[0]).hexdigest()


def test_coverage_keeps_original_sources_without_reintroducing_claim_duplication(monkeypatch):
    """Mock verdicts exercise envelope capacity only, not semantic entailment."""
    import httpx
    from types import SimpleNamespace as NS
    from workbench.tests.test_model_providers import mock_http
    from workbench.models.providers import Provider,ProviderConfig
    from workbench.agent.answering import QueryAnswering
    from workbench.domain.contracts import RetrievalConfig,QueryScope
    answer=Answer(status='answered',claims=[{'text':str(i)+'x'*1999,'citations':['Ea']} for i in range(10)],missing=[])
    evidence={'Ea':ev('a','one')};sent=[]
    def respond(request):
        payload=json.loads(json.loads(request.content)['messages'][-1]['content']);sent.append(payload)
        reviews=[] if payload.get('coverage_only') else [
            {'index':i,'support':'supported','kind':'domain_fact','anchors':[{'evidence_id':'Ea','quote':'one'}],'reason':'fixture'}
            for i in range(len(payload['answer']['claims']))]
        raw={'claims':reviews,'requirements':[{'text':'core','status':'fulfilled','claim_indexes':[0],'reason':'fixture'}],'gaps':[]}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(raw)},'finish_reason':'stop'}]})
    mock_http(monkeypatch,respond)
    provider=Provider(ProviderConfig('chat','http://fixture.invalid','m'),request_policy={'profile':'deep'})
    run=NS(run_id='r',spec=NS(question='q',config=RetrievalConfig(budget_policy='usability-v1',profile='deep'),
        scope=QueryScope(user_id='u',revisions={},permission_epochs={})))
    QueryAnswering(run,provider).check_support_batches(answer,{'unknown_candidate':' information '*16950},evidence)
    assert 2<len(sent)<=4 and sent[-1]['coverage_only']
    assert all(p['source_table']['Ea']['text']=='one' for p in sent)
