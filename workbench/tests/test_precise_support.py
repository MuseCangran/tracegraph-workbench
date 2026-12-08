from types import SimpleNamespace as NS
from workbench.ingestion.specialized import Extraction,materialize
from workbench.domain.knowledge import Ontology


def setup_source(texts):
    blocks={str(i):NS(id=str(i),text=t) for i,t in enumerate(texts)}
    spans=[{'block_id':str(i),'start':0,'end':len(t)} for i,t in enumerate(texts)]
    parent=NS(id='p',text='\n\n'.join(texts),source_spans=spans)
    leaves=[NS(id='l'+str(i),document_version_id='v',content_revision_id='c',source_spans=[s]) for i,s in enumerate(spans)]
    draft=Extraction.model_validate({'propositions':[{'text':texts[0],'entities':[],'quotes':[texts[0]],'facts':[]}]})
    return draft,parent,leaves,blocks


def test_unrelated_paragraphs_do_not_expand_required_support():
    args=setup_source(['Alpha is blue.','Beta is red.','Gamma is green.'])
    a=materialize(*args,'doc',Ontology(),'hash')
    assert a.propositions[0].source_ids==['l0']


def test_neighbor_exception_keeps_wide_support():
    args=setup_source(['Alpha is blue.','Except when disabled.','Gamma is green.'])
    a=materialize(*args,'doc',Ontology(),'hash')
    assert a.propositions[0].source_ids==['l0','l1','l2']


def test_repeated_quote_keeps_all_support():
    args=setup_source(['Alpha is blue.','Beta is red.','Alpha is blue.'])
    a=materialize(*args,'doc',Ontology(),'hash')
    assert a.propositions[0].source_ids==['l0','l1','l2']


import pytest

@pytest.mark.parametrize('condition',['When enabled.','Provided the clock runs.','如果开启。','During maintenance.'])
def test_adjacent_condition_is_never_dropped(condition):
    args=setup_source(['Alpha is blue.',condition,'Gamma is green.'])
    a=materialize(*args,'doc',Ontology(),'hash')
    assert a.propositions[0].source_ids==['l0','l1','l2']


def test_complete_paragraph_support_spans_two_actual_leaves():
    draft,parent,leaves,blocks=setup_source(['Alpha is blue. Unless disabled.','Beta is red.'])
    draft.propositions[0].quotes[:]=['Alpha is blue.']
    leaves[0].source_spans[0]['end']=14
    leaves.insert(1,NS(id='l-condition',document_version_id='v',content_revision_id='c',
                      source_spans=[dict(block_id='0',start=14,end=len(blocks['0'].text))]))
    parent.source_spans[0]=dict(block_id='0',start=0,end=len(blocks['0'].text))
    a=materialize(draft,parent,leaves,blocks,'doc',Ontology(),'h')
    assert set(a.propositions[0].source_ids)=={'l0','l-condition'}
    assert ''.join(b.quote for b in a.propositions[0].bindings)==blocks['0'].text


@pytest.mark.parametrize('fragment',['With cooling enabled:','For release v3:','Under maintenance:', '启用时', 'Version scope'])
def test_adjacent_scope_fragment_keeps_wide_support(fragment):
    args=setup_source(['Alpha is blue.',fragment,'Gamma is green.'])
    assert materialize(*args,'doc',Ontology(),'h').propositions[0].source_ids==['l0','l1','l2']


def test_adjacent_paragraph_about_same_entity_is_not_proven_unrelated():
    from workbench.ingestion.specialized import DraftEntity
    args=setup_source(['Alpha is blue.','Alpha has a narrower scope in release B.','Gamma is green.'])
    args[0].propositions[0].entities.append(DraftEntity(name='Alpha',type='product'))
    artifact=materialize(*args,'doc',Ontology(),'h')
    assert artifact.propositions[0].source_ids==['l0','l1','l2']


@pytest.mark.parametrize('condition',['Availability is limited to licensed installations.',
    'Requires an active subscription.', 'Licensed installations receive this behavior.',
    'Availability depends on the deployment profile.'])
def test_unresolved_neighbor_is_not_assumed_to_be_independent(condition):
    args=setup_source(['Alpha is blue.',condition,'Gamma is green.'])
    assert materialize(*args,'doc',Ontology(),'h').propositions[0].source_ids==['l0','l1','l2']
