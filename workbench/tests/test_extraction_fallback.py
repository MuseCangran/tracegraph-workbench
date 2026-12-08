import json
from types import SimpleNamespace as NS

import pytest

from workbench.domain.knowledge import Ontology
from workbench.models.providers import ModelError
from workbench.tests.test_extraction_protocol import DraftProvider
from workbench.tests.test_extraction_recovery import context, draft


def run(provider, source=None):
    from workbench.ingestion.specialized import extract_artifact
    parent,leaves,blocks=source or context()
    payload={'blocks':[{'id':'b0','text':parent.text}]}
    return extract_artifact(provider,payload,{'failure_policy':'source_only_v1'},parent,leaves,
                            blocks,'document',Ontology(),'hash')


def test_bad_model_entity_degrades_to_original_source_without_accepting_facts():
    provider=DraftProvider(draft('Invented setup').model_dump())
    artifact=run(provider)
    assert not artifact.facts and not artifact.entities and not artifact.relations
    assert artifact.propositions[0].text=='Test setup requires Simulator. Unrelated Device.'
    assert artifact.quality['status']=='degraded'
    assert artifact.quality['fallback_chunks']==['p']
    assert provider.validations[-1]['status']=='source_only_fallback'
    assert artifact.propositions[0].bindings[0].quote==artifact.propositions[0].text
    # Metadata must survive cache/save/load and contain no rejected source text.
    assert type(artifact).model_validate_json(artifact.model_dump_json()).quality==artifact.quality
    assert 'Invented setup' not in json.dumps(artifact.quality)


def test_invalid_json_is_a_recorded_quality_failure():
    artifact=run(DraftProvider('not JSON'))
    assert artifact.quality['errors'][0]['code']=='extraction_format_error'
    assert artifact.propositions


def test_valid_extraction_keeps_graph_and_has_no_degradation():
    artifact=run(DraftProvider(draft().model_dump()))
    assert len(artifact.facts)==1 and artifact.quality=={}


@pytest.mark.parametrize('code',['model_http_error','prior_request_outcome_unknown','model_call_budget_exceeded'])
def test_infrastructure_unknown_outcome_and_budget_are_not_quality_fallbacks(code):
    class Failed(DraftProvider):
        def chat(self,*args,**kwargs):raise ModelError(code)
    with pytest.raises(ModelError,match=code):run(Failed())


def test_truncated_known_model_response_can_degrade_without_a_second_request():
    class Truncated(DraftProvider):
        def chat(self,*args,**kwargs):raise ModelError('chat_output_truncated')
    assert run(Truncated()).quality['status']=='degraded'


def test_incomplete_source_coverage_is_still_fatal():
    parent,leaves,blocks=context()
    leaves[0].source_spans=[{'block_id':'b','start':0,'end':3}]
    with pytest.raises(ValueError,match='incomplete_parent_source_coverage'):
        run(DraftProvider(draft().model_dump()),(parent,leaves,blocks))


def test_source_fallback_covers_more_than_twenty_blocks_without_truncation():
    texts=['source block '+str(i) for i in range(45)]
    spans=[dict(block_id=str(i),start=0,end=len(t)) for i,t in enumerate(texts)]
    parent=NS(id='p',text='\n\n'.join(texts),source_spans=spans)
    leaf=NS(id='l',document_version_id='v',content_revision_id='r',source_spans=spans)
    blocks={str(i):NS(id=str(i),text=t) for i,t in enumerate(texts)}
    artifact=run(DraftProvider('not JSON'),(parent,[leaf],blocks))
    assert '\n\n'.join(p.text for p in artifact.propositions)=='\n\n'.join(texts)


def test_one_invalid_fact_keeps_two_valid_facts_and_source_text():
    value=draft().model_dump()
    p=value['propositions'][0]
    p['relations']=[]
    p['facts']=[p['facts'][0],dict(p['facts'][0],subject='Invented setup'),
                dict(p['facts'][0],value='Simulator again')]
    artifact=run(DraftProvider(value))
    assert len(artifact.facts)==2
    assert artifact.quality['status']=='degraded'
    assert artifact.quality['errors'][0]['field']=='facts'
    assert artifact.propositions[0].text=='Test setup requires Simulator.'


def test_malformed_nested_fact_and_bad_proposition_do_not_erase_valid_siblings():
    value=draft().model_dump()
    value['propositions'][0]['relations']=[]
    value['propositions'][0]['facts'].append({'polarity':'sideways'})
    value['propositions'].append({'text':'invalid','entities':[],'quotes':['invented']})
    artifact=run(DraftProvider(value))
    assert len(artifact.facts)==1
    assert any(p.text=='Test setup requires Simulator.' for p in artifact.propositions)
    assert len(artifact.quality['errors'])==2


def test_compact_partial_error_keeps_valid_facts_without_repair_call():
    from workbench.ingestion.specialized import extract_artifact
    from workbench.tests.test_extraction_protocol import compact_fixture
    from workbench.ingestion.specialized import configuration
    payload,value=compact_fixture()
    value['propositions'][0]['facts'].append(dict(value['propositions'][0]['facts'][0],subject=9))
    source=context(payload['blocks'][0]['text'])
    provider=DraftProvider(value)
    config=configuration({'WORKBENCH_SPECIALIZED_PROTOCOL':'compact_v2'})
    artifact=extract_artifact(provider,payload,config,*source,'document',Ontology(),'h')
    assert len(artifact.facts)==1
    assert artifact.quality['errors'][0]['field']=='facts'
    assert len(provider.calls)==1


def test_compact_source_coverage_corruption_never_becomes_source_only():
    from workbench.ingestion.specialized import extract_artifact, configuration
    from workbench.tests.test_extraction_protocol import compact_fixture
    payload,value=compact_fixture()
    payload['blocks'].append({'id':'b1','text':'An omitted condition.'})
    config=configuration({'WORKBENCH_SPECIALIZED_PROTOCOL':'compact_v2'})
    with pytest.raises(ValueError,match='coverage_error'):
        extract_artifact(DraftProvider(value),payload,config,*context(),'document',Ontology(),'h')


def test_local_isolation_does_not_merge_unreviewed_same_name_across_propositions():
    value=draft().model_dump()
    value['propositions'].append(value['propositions'][0].copy())
    artifact=run(DraftProvider(value))
    assert len(artifact.propositions)==2
    assert len(artifact.entities)==4
    assert set(artifact.propositions[0].entities).isdisjoint(artifact.propositions[1].entities)
