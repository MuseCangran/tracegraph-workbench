"""Source-grounded repairs; synthetic fixtures, no model calls."""
from types import SimpleNamespace as NS

import pytest

from workbench.domain.knowledge import Ontology
from workbench.ingestion.extraction_v2 import ExtractionError
from workbench.ingestion.specialized import Extraction, materialize


def context(text='Test setup requires Simulator. Unrelated Device.'):
    spans=[dict(block_id='b',start=0,end=len(text))]
    parent=NS(id='p',text=text,source_spans=spans)
    leaf=NS(id='c',document_version_id='v',content_revision_id='r',source_spans=spans)
    return parent,[leaf],{'b':NS(id='b',text=text)}


def draft(subject='Test setup'):
    return Extraction.model_validate({'propositions':[{
        'text':'Test setup requires Simulator.', 'quotes':['Test setup requires Simulator.'],
        'entities':[{'name':'Simulator','type':'component'}],
        'facts':[{'subject':subject,'predicate':'requires','value':'Simulator'}],
        'relations':[{'source':subject,'target':'Simulator','predicate':'requires'}]}]})


def test_undeclared_source_bound_endpoint_is_registered_without_losing_facts():
    value=draft()
    artifact=materialize(value,*context(),'document',Ontology(),'hash')
    assert len(artifact.facts)==1 and len(artifact.relations)==1
    entities={e.name:e for e in artifact.entities}
    assert entities['Test setup'].type=='other'
    assert artifact.facts[0].subject==entities['Test setup'].id
    assert artifact.relations[0].source==entities['Test setup'].id
    assert len(value.propositions[0].entities)==1  # Original model draft retained.
    assert value._repairs==[{'index':0,'code':'registered_source_bound_endpoint','entity_index':1}]


@pytest.mark.parametrize('subject',['Invented setup','Unrelated Device'])
def test_missing_endpoint_must_occur_in_its_own_validated_quote(subject):
    with pytest.raises(ExtractionError) as error:
        materialize(draft(subject),*context(),'document',Ontology(),'hash')
    assert error.value.issues==[{'index':0,'code':'fact_subject_outside_proposition'}]


def test_invented_quote_is_rejected_with_location_before_endpoint_registration():
    value=draft();value.propositions[0].quotes[:]=['Invented setup requires Simulator.']
    with pytest.raises(ExtractionError) as error:
        materialize(value,*context(),'document',Ontology(),'hash')
    assert error.value.issues==[{'index':0,'code':'extraction_quote_not_in_source','quote_index':0}]


def test_missing_endpoint_does_not_invent_an_ontology_type():
    with pytest.raises(ExtractionError):
        materialize(draft(),*context(),'document',Ontology(entity_types=['component']),'hash')


def test_existing_entity_names_are_not_merged_or_retyped():
    value=draft();value.propositions[0].entities.append(value.propositions[0].entities[0].model_copy())
    with pytest.raises(ExtractionError) as error:
        materialize(value,*context(),'document',Ontology(),'hash')
    assert error.value.issues[0]['code']=='ambiguous_repeated_entity_name_requires_source_qualifier'


def test_reviewed_alias_endpoint_retains_existing_identity_without_registration():
    value=draft('Bench')
    value.propositions[0].quotes[:]=['Test setup (Bench) requires Simulator.']
    from workbench.ingestion.specialized import DraftEntity
    value.propositions[0].entities.append(DraftEntity(name='Test setup',type='component',aliases=['Bench']))
    ontology=Ontology(identity_bindings={'document:Test setup':'reviewed-setup','document:Bench':'reviewed-setup'},
                      identity_reviews={'document:Test setup':'review-1','document:Bench':'review-1'})
    artifact=materialize(value,*context('Test setup (Bench) requires Simulator.'),'document',ontology,'hash')
    assert len(artifact.entities)==2
    entity=next(e for e in artifact.entities if e.name=='Test setup')
    assert entity.aliases==['Bench'] and artifact.facts[0].subject==entity.id
    assert value._repairs==[]


@pytest.mark.parametrize('field',['facts','relations'])
def test_invalid_polarity_fails_draft_validation_before_materialization(field):
    from pydantic import ValidationError
    value=draft().model_dump()
    value['propositions'][0][field][0]['polarity']='unknown'
    with pytest.raises(ValidationError):
        Extraction.model_validate(value)
