from workbench.tests.test_specialized import artifact, ev
from workbench.agent.source_verifier import conflict_candidates, claim_diagnostics
from workbench.agent.verification import Answer, Claim


def test_different_service_values_are_not_contradictions():
    a=artifact().facts[0].model_copy(update={'value':'data service','polarity':'positive'})
    b=a.model_copy(update={'id':'b','value':'VoLTE','polarity':'negative','source_ids':['two']})
    pair=conflict_candidates([a,b])[0]
    assert pair['kind']=='value_difference' and pair['diagnostic_only']
    assert pair['facts'][1]['value']=='VoLTE'
    assert 'resolution' not in pair


def test_same_value_opposite_polarity_retains_potential_counterevidence():
    a=artifact().facts[0];b=a.model_copy(update={'id':'b','polarity':'negative','source_ids':['two']})
    assert conflict_candidates([a,b])[0]['kind']=='potential_contradiction'
    b=b.model_copy(update={'business_version':'4'})
    assert conflict_candidates([a,b])[0]['kind']=='version_difference'


def test_uncited_context_remains_counterevidence_only():
    answer=Answer(status='answered',claims=[Claim(text='fact',citations=['Eone'])])
    result=claim_diagnostics(answer,[ev('one'),ev('two')],artifact().facts)[0]
    assert [x['evidence_id'] for x in result['cited_sources']]==['Eone']
    assert [x['evidence_id'] for x in result['counterevidence']]==['Etwo']
    assert result['counterevidence_positive_support_allowed'] is False
