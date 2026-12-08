"""Bounded harness recovery: synthetic replies prove control flow, not quality."""
import json
import pytest
from workbench.agent.claim_review import validate_review_v31, decide_answer_v3
from workbench.agent.verification import Answer
from workbench.tests.test_verification_v2 import engine, state, answer, verdict
from workbench.tests.test_specialized import ev


def test_partial_core_retains_only_verified_relevant_content():
    draft=Answer.model_validate(answer('Apache 2.2 workaround; Apache 2.4 applicability unconfirmed.'))
    raw=verdict('supported'); raw['requirements'][0]['status']='partial'
    review,errors=validate_review_v31(json.dumps(raw),draft,{'E1':ev('1','F-TPICH')})
    result=decide_answer_v3(draft,review,{'E1'})
    assert result.status=='partial' and result.claims==draft.claims and not errors
    raw['requirements'][0]['status']='almost_fulfilled'
    review,errors=validate_review_v31(json.dumps(raw),draft,{'E1':ev('1','F-TPICH')})
    assert decide_answer_v3(draft,review,{'E1'}).status=='refused' and errors


def test_redundant_invalid_claim_gets_coverage_review_not_any_claim_gate():
    initial=verdict('supported','supported')
    initial['claims'][0]['anchors']=[{'evidence_id':'FOREIGN','quote':'F-TPICH'}]
    initial['requirements'][0]['claim_indexes']=[0,1]
    coverage={'claims':[],'requirements':[{'text':'core','status':'fulfilled','claim_indexes':[1],'reason':'Remaining claim independently answers the entire question.'}],'gaps':[]}
    q,chat=engine({'verification':[initial,coverage]},room=True)
    result=q.verify(state(answer('Broken redundant detail.','Complete independent answer.')))
    assert result['status']=='answered' and len(result['draft']['claims'])==1
    assert [p for p,_ in chat.calls]==['verification','verification']
    sent=json.loads(chat.calls[1][1][-1]['content'])
    assert sent['coverage_only'] and sent['received_claims'][0]['support']=='unknown'
    assert result['verification']['recovery']['kind']=='coverage'


def test_missing_joint_premise_stays_partial_after_coverage():
    initial=verdict('supported','unsupported'); initial['requirements'][0]['claim_indexes']=[0,1]
    coverage={'claims':[],'requirements':[{'text':'Both premises required','status':'partial','claim_indexes':[0],'reason':'Second necessary premise missing.'}],'gaps':[]}
    q,chat=engine({'verification':[initial,coverage]},room=True)
    result=q.verify(state(answer('First premise.','Unsupported second premise.')))
    assert result['status']=='partial' and len(result['draft']['claims'])==1 and len(chat.calls)==2


def test_unasked_requirement_reassessed_without_rewriting_supported_answer():
    initial=verdict('supported',answerability='partial')
    coverage={'claims':[],'requirements':[{'text':'core','status':'fulfilled','claim_indexes':[0],'reason':'Complete answer.'},
        {'text':'Unasked complete catalog','status':'not_required','claim_indexes':[],'reason':'Not requested.'}],'gaps':[]}
    q,chat=engine({'verification':[initial,coverage]},room=True)
    result=q.verify(state(answer('Core answer.')))
    assert result['status']=='answered' and len(chat.calls)==2
    assert all(p=='verification' for p,_ in chat.calls)


def test_empty_initial_refusal_is_reviewed_once_against_available_evidence():
    q,chat=engine({'answer_repair':[answer('F-TPICH carries an indicator.')],'verification':[verdict('supported')]},room=True)
    result=q.verify(state(answer()))
    assert result['status']=='answered' and len(chat.calls)==2
    assert result['verification']['recovery']['kind']=='refusal_review'


def test_confirmed_empty_refusal_does_not_loop():
    q,chat=engine({'answer_repair':[answer()]},room=True)
    result=q.verify(state(answer()))
    assert result['status']=='refused' and len(chat.calls)==1
    assert result['verification']['recovery']['kind']=='refusal_review'


def test_repair_empty_cannot_discard_previously_publishable_answer():
    q,chat=engine({'verification':[verdict('supported','unsupported',answerability='partial')],'answer_repair':[answer()]},room=True)
    result=q.verify(state(answer('Core.','Unneeded bad detail.')))
    assert result['status']=='partial' and result['draft']['claims'][0]['text']=='Core.'
    assert [p for p,_ in chat.calls]==['verification','answer_repair']


def test_bad_coverage_protocol_is_not_evidence_insufficiency():
    initial=verdict('supported'); initial['requirements']=[{'bad':'core'}]
    q,chat=engine({'verification':['not JSON']},room=True)
    q.protocol='verification-v3.2'
    # Use item-local validation without requiring the production Provider fixture.
    q.check_support=lambda a,c,d,e: validate_review_v31(json.dumps(initial),a,e)
    result=q.verify(state(answer('Core.')))
    assert result['status']=='refused'
    assert result['verification']['refusal_category']=='format'
    assert result['stop']=='verification_format_error'


def test_refusal_review_budget_exhaustion_is_explicit():
    q,chat=engine({},room=False)
    result=q.verify(state(answer()))
    assert result['status']=='refused' and not chat.calls
    assert result['stop']=='repair_budget_exhausted'


def test_actual_batch_prompt_retains_support_and_scope_rules():
    from workbench.agent.verification_batches import PROMPT
    for rule in ['不要新增用户未问', '简单数值比较', 'user_scenario', '非核心删除不能强制partial', 'partial', '必要前提']:
        assert rule in PROMPT


def test_metadata_anchor_is_explicit_exact_and_cannot_masquerade_as_body():
    from workbench.tests.test_verification_batches import answer_fixture
    draft,raw,evidence=answer_fixture()
    evidence['Ea']=evidence['Ea'].model_copy(update={'source_metadata':{'source':'Fortune'}})
    raw['claims'][0]['anchors']=[{'evidence_id':'Ea','quote':'Fortune'}]
    review,errors=validate_review_v31(json.dumps(raw),draft,evidence)
    assert review.claims[0].support=='unknown'
    raw['claims'][0]['anchors'][0]['metadata_field']='source'
    review,errors=validate_review_v31(json.dumps(raw),draft,evidence)
    assert review.claims[0].support=='supported' and not errors
    raw['claims'][0]['anchors'][0]['quote']='Fort'
    review,errors=validate_review_v31(json.dumps(raw),draft,evidence)
    assert review.claims[0].support=='unknown'


@pytest.mark.parametrize('malformed', [[],[0,1]])
def test_coverage_cannot_upgrade_rejected_claims_or_incomplete_joint_support(malformed):
    initial=verdict('supported','unsupported');initial['requirements'][0]['claim_indexes']=[0,1]
    coverage={'claims':[], 'requirements':[{'text':'Needs both','status':'fulfilled','claim_indexes':malformed,'reason':'Unjustified.'}],'gaps':[]}
    q,chat=engine({'verification':[initial,coverage]},room=True)
    result=q.verify(state(answer('Valid premise.','False other premise.')))
    assert result['status']=='refused' and len(chat.calls)==2


def test_protocol_retry_does_not_rewrite_answer():
    q,chat=engine({'verification':['invalid JSON',verdict('supported')]},room=True)
    result=q.verify(state(answer('Core.')))
    assert result['status']=='answered' and [p for p,_ in chat.calls]==['verification','verification']
    assert result['verification']['recovery']['kind']=='protocol'


@pytest.mark.parametrize('stage',['answer_repair','reverification'])
@pytest.mark.parametrize('code',['model_rate_limited','model_http_error','model_timeout_response_unknown','model_connection_failed'])
def test_actual_v32_service_failure_retains_verified_partial_and_stops(stage,code):
    from workbench.models.providers import ModelError
    initial=verdict('supported','unsupported',answerability='partial')
    q,chat=engine({'answer_repair':[ModelError(code) if stage=='answer_repair' else answer('Revised core.')]},room=True)
    q.protocol='verification-v3.2'
    checked=[]
    def support(draft,context,diagnostics,evidence):
        checked.append(draft)
        if len(checked)>1:raise ModelError(code)
        return validate_review_v31(json.dumps(initial),draft,evidence)
    q.check_support=support
    result=q.verify(state(answer('Verified core.','Unsupported extra.')))
    assert result['status']=='partial'
    assert [c['text'] for c in result['draft']['claims']]==['Verified core.']
    assert result['stop']==code
    assert result['verification']['error']==code
    assert result['verification']['service_error'] is True
    assert [purpose for purpose,_ in chat.calls]==['answer_repair']


def test_coverage_capacity_failure_keeps_service_category_and_exact_stop():
    from workbench.models.providers import ModelError
    q,chat=engine({},room=True)
    q.protocol='verification-v3.2'
    initial=verdict('supported',answerability='partial')
    q.check_support=lambda a,c,d,e: validate_review_v31(json.dumps(initial),a,e)
    def fail(*args):raise ModelError('case_input_capacity_exceeded')
    q.reassess_coverage=fail
    result=q.verify(state(answer('Verified core.')))
    assert result['status']=='partial'
    assert result['stop']=='case_input_capacity_exceeded'
    assert result['verification']['error']=='case_input_capacity_exceeded'
    assert result['verification']['service_error'] is True
    assert result['verification']['refusal_category']=='service'


def test_malformed_coverage_retains_original_partial_with_format_diagnostic():
    initial=verdict('supported',answerability='partial')
    bad={'claims':[],'requirements':[{'broken':'core'}],'gaps':[]}
    q,chat=engine({'verification':[initial,bad]},room=True)
    result=q.verify(state(answer('Core.')))
    assert result['status']=='partial' and result['draft']['claims']
    assert result['stop']=='verification_format_error'
    assert result['verification']['recovery']['error']=='verification_format_error'


def test_complete_core_drops_noncore_error_without_repair_cost():
    q,chat=engine({'verification':[verdict('supported','unsupported')]},room=True)
    result=q.verify(state(answer('Core.','Unneeded bad detail.')))
    assert result['status']=='answered' and len(chat.calls)==1
