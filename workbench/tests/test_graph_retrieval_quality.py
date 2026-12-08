from workbench.tests.test_specialized import artifact
from workbench.graph.specialized import project
from workbench.graph.algorithms import proposition_search


def test_disconnected_initial_candidates_never_form_path():
    a=artifact();a=a.model_copy(update={'propositions':[a.propositions[0],a.propositions[1].model_copy(update={'entities':['C']})],'relations':[]})
    _,paths,_=proposition_search(a,project(a),['p0','p1'],{'p0':[1.,0.],'p1':[1.,0.]},[1.,0.])
    assert all(p['connected'] for p in paths)
    assert all(len(p['propositions'])==1 for p in paths)


def test_zero_entity_mass_does_not_rank_arbitrary_passages():
    a=artifact();a=a.model_copy(update={'entities':[],'relations':[],'propositions':[p.model_copy(update={'entities':[]}) for p in a.propositions]})
    ranked,paths,trace=proposition_search(a,project(a),['p0'],{'p0':[1.,0.],'p1':[1.,0.]},[1.,0.])
    assert ranked==[] and paths==[]


def test_candidate_associations_are_scoped_typed_bounded_and_not_identity():
    from workbench.retrieval.entity_candidates import candidate_entity_links
    entities=[{'id':str(i),'name':'Google','type':'organization'} for i in range(10)]+[{'id':'generic','name':'company','type':'organization'}]
    meta={str(i):{'kb_id':'k','index_revision':'r','document_id':str(i),'relevance':i} for i in range(10)}
    meta['generic']={'kb_id':'k','index_revision':'r','document_id':'g','relevance':100}
    links=candidate_entity_links(entities,['Google','company'],meta)
    assert len(links)==8
    assert links[0]['entity_id']=='9'
    assert all(x['association_only'] and x['name']=='Google' for x in links)
    assert {e['id'] for e in entities}=={str(i) for i in range(10)}|{'generic'}


def test_candidate_limit_applies_across_types_for_each_name():
    from workbench.retrieval.entity_candidates import candidate_entity_links
    entities=[{'id':str(i),'name':'Atlas','type':'product' if i<9 else 'organization'} for i in range(18)]
    meta={str(i):{'kb_id':'k','index_revision':'r','document_id':str(i),'relevance':i} for i in range(18)}
    links=candidate_entity_links(entities,['Atlas'],meta)
    assert len(links)==8
    assert {x['type'] for x in links}=={'organization'}


def test_typed_seed_does_not_expand_incompatible_namesakes():
    from workbench.retrieval.entity_candidates import candidate_entity_links
    entities=[{'id':'p','name':'Atlas','type':'product'},{'id':'o','name':'Atlas','type':'organization'}]
    meta={k:{'kb_id':'k','index_revision':'r','document_id':k,'relevance':1} for k in ['p','o']}
    links=candidate_entity_links(entities,[{'name':'Atlas','type':'product'}],meta)
    assert [x['entity_id'] for x in links]==['p']
