import json
import pytest
from workbench.agent.claim_review import validate_review_v3, decide_answer_v3, quote_spans
from workbench.agent.verification import Answer
from workbench.tests.test_specialized import ev


def draft(n=2,status='partial'):
    return Answer.model_validate({'status':status,'claims':[{'text':f'fact {i}','citations':['Ea']} for i in range(n)],'missing':['old gap']})


def review(n=2):
    return {'claims':[{'index':i,'support':'supported','kind':'domain_fact','reason':'original supports claim',
        'anchors':[{'evidence_id':'Ea','quote':'original'}]} for i in range(n)],
        'requirements':[{'text':'core','status':'fulfilled','claim_indexes':[0],'reason':'covered'}],'gaps':[]}


def checked(raw,answer=None):
    return validate_review_v3(json.dumps(raw),answer or draft(),{'Ea':ev('a','original original'),'Eb':ev('b','elsewhere')})


def test_support_from_uncited_chunk_cannot_pass():
    raw=review();raw['claims'][0]['anchors']=[{'evidence_id':'Eb','quote':'elsewhere'}]
    result,errors=checked(raw)
    assert result.claims[0].support=='unknown' and result.claims[1].support=='supported'
    assert errors


@pytest.mark.parametrize('bad',[{'index':True},{'index':-1},{'index':99},{'index':0,'support':'nonsense'},{'index':0,'anchors':[]}])
def test_bad_item_degrades_locally(bad):
    raw=review();raw['claims'][0].update(bad)
    result,errors=checked(raw)
    assert result.claims[0].support=='unknown' and result.claims[1].support=='supported'
    assert errors


def test_duplicate_index_only_invalidates_that_claim():
    raw=review();raw['claims'].append(raw['claims'][0])
    result,_=checked(raw)
    assert [c.support for c in result.claims]==['unknown','supported']


def test_quote_whitespace_maps_all_original_occurrences_without_semantic_changes():
    assert quote_spans('a  b\na b','a b')==[(0,4),(5,8)]
    assert quote_spans('not supported','supported at all')==[]
    assert quote_spans('6 ms','6 s')==[]


def test_partial_draft_noncore_removal_does_not_lock_status():
    raw=review();raw['claims'][1]['support']='unsupported'
    result,_=checked(raw)
    decided=decide_answer_v3(draft(),result,{'Ea'})
    assert decided.status=='answered' and len(decided.claims)==1 and decided.missing==[]


@pytest.mark.parametrize('indexes',[[],[1],[99]])
def test_unsupported_or_gap_claim_cannot_fulfill_core(indexes):
    raw=review();raw['claims'][1]['kind']='evidence_gap';raw['requirements'][0]['claim_indexes']=indexes
    result,_=checked(raw)
    assert decide_answer_v3(draft(),result,{'Ea'}).status=='refused'


def test_noncore_summary_cannot_make_partial():
    raw=review();raw['requirements'][0]['status']='not_required'
    result,_=checked(raw)
    assert decide_answer_v3(draft(),result,{'Ea'}).status=='refused'


def test_missing_core_is_partial_but_unclassified_gap_does_not_veto():
    raw=review();raw['requirements'].append({'text':'second core','status':'missing','claim_indexes':[],'reason':'absent'})
    result,_=checked(raw)
    assert decide_answer_v3(draft(),result,{'Ea'}).status=='partial'
    raw['requirements'].pop();raw['gaps']=[{'text':'unclassified','kind':'unclassified','requirement_indexes':[]}]
    result,_=checked(raw)
    assert decide_answer_v3(draft(),result,{'Ea'}).status=='answered'


@pytest.mark.parametrize('change',[{'claims':[None]*31},{'requirements':[]},{'requirements':[None]},{'answerability':'complete'}])
def test_top_level_or_core_protocol_does_not_authorize(change):
    raw={**review(),**change}
    if change=={'requirements':[]}:
        result,_=checked(raw);assert decide_answer_v3(draft(),result,{'Ea'}).status=='refused'
    else:
        with pytest.raises(ValueError):checked(raw)


def test_wrong_subject_and_missing_condition_are_not_proved_by_anchor():
    raw=review();raw['claims'][0].update(support='unsupported',reason='model is not demo; condition not established')
    result,_=checked(raw)
    assert decide_answer_v3(draft(),result,{'Ea'}).status=='refused'
    # Supplied model verdict tests the gate only, never model reasoning quality.


def test_verification_input_shares_full_context_without_uncited_positive_support():
    from workbench.agent.claim_review import verification_input
    payload=verification_input('question',draft(),{'Ea':ev('a','original'),'Eb':ev('b','counter')},{})
    assert payload['source_context']['Eb']['text']=='counter'
    assert payload['claims'][0]['cited_sources']==['Ea']
    assert payload['claims'][0]['counterevidence']==['Eb']
    assert payload['claims'][0]['counterevidence_positive_support_allowed'] is False
    assert json.dumps(payload).count('"text": "counter"')==1


def test_duplicate_identity_is_one_record_and_contrary_verdict_prevents_publication():
    from workbench.tests.test_verification_v2 import engine,state,answer,verdict
    from workbench.agent.claim_review import claim_hash
    from workbench.evaluation.scoring_view import build_scoring_view
    d=answer('same','same');q,_=engine({'verification':[verdict('supported','supported')]})
    q.run.run_id='r'
    result=q.verify(state(d))
    assert len(result['draft']['claims'])==len(result['verification']['final_claim_reviews'])==1
    record=result['verification']['final_claim_reviews'][0]
    assert record['source_indexes']==[0,1]
    row={'user_input':'q','reference':'same','run_id':'r','sent_text':state(d)['context']['sent_text'],
         'scope':{'revisions':{}},'source_run':{'verification':{**result['verification'],'final_claims':result['draft']['claims']}}}
    assert build_scoring_view(row)['factual_response']=='same'
    v=review();a=draft();a.claims[1]=a.claims[0];v['claims'][1]['support']='unsupported'
    checked_review,errors=checked(v,a)
    assert decide_answer_v3(a,checked_review,{'Ea'}).status=='refused'
    assert any(e['code']=='conflicting_claim_identity' for e in errors)


def test_incomplete_structural_support_reaches_verifier_without_uncited_positive_text():
    from workbench.agent.claim_review import verification_input
    e=ev('a','rule').model_copy(update={'graph_paths':[{'kind':'proposition','group_id':'p',
        'sources':['a','b'],'propositions':['p'],'items':['p']}]})
    payload=verification_input('question',draft(1),{'Ea':e},{})
    group=payload['structural_support'][0]
    assert group['complete'] is False
    assert group['missing_source_ids']==['Eb']
    assert 'Eb' not in payload['source_context']
