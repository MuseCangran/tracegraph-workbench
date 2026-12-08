from workbench.tests.test_specialized import ev
from workbench.domain.knowledge import EvidenceGroup
from workbench.retrieval.group_selector import select_groups


def test_top_relevant_original_not_displaced_by_short_distractors():
    a=ev('a','important '*40).model_copy(update={'retrieved_by':['dense']})
    distractors=[ev(str(i),'x').model_copy(update={'retrieved_by':['dense']}) for i in range(15)]
    r=select_groups([a,*distractors],[],500,'task_path_coverage',budget_unit='utf8_bytes')
    assert r.evidence_ids[0]=='Ea'


def test_two_real_tasks_get_coverage_before_global_fill():
    candidates=[ev(x,'source '*8).model_copy(update={'retrieved_by':['dense']}) for x in ['a','b','c']]
    r=select_groups(candidates,[],150,'task_path_coverage',budget_unit='utf8_bytes',task_membership={'Ea':{'t1'},'Ec':{'t2'}},task_order=['t1','t2'])
    assert r.evidence_ids==['Ea','Ec']


def test_parent_does_not_replace_leaf_just_because_it_fits():
    a=ev('a','leaf').model_copy(update={'retrieved_by':['dense']})
    parent=a.model_copy(update={'evidence_id':'EP','excerpt':'leaf extra '*20,'origin':'parent'})
    r=select_groups([a],[],500,'task_path_coverage',parents={'Ea':parent},budget_unit='utf8_bytes')
    assert r.evidence_ids==['Ea']


def test_required_atomic_support_is_not_truncated():
    a,b=ev('a','a'*80),ev('b','b'*80)
    group=EvidenceGroup(id='g',items=['fact'],alternatives=[['Ea','Eb']])
    result=select_groups([a,b],[group],110,'task_path_coverage',budget_unit='utf8_bytes')
    assert result.evidence_ids==['Ea']
    assert result.selection_trace[-1]['complete_structured_group_ids']==[]


def test_only_real_task_hits_and_validated_ledger_create_membership():
    from workbench.retrieval.group_selector import task_evidence_map
    plan={'tasks':[{'task_id':'t1'},{'task_id':'t2'}]}
    hits=[{'chunk_id':'a','subquestion_id':'original'},{'chunk_id':'b','subquestion_id':'t2'}]
    assert task_evidence_map(hits,{'t1':{'status':'supported','citations':['EX']}},plan)=={'Eb':{'t2'}}


def test_navigation_is_not_atomic_fact_support():
    from workbench.retrieval.specialized import groups_for
    a=ev('a').model_copy(update={'graph_paths':[{'kind':'proposition_path','sources':['a','b'],'propositions':['p1','p2'],'association_only':True}]})
    assert groups_for([a])==[]


def test_navigation_sources_remain_independent_original_candidates():
    from workbench.retrieval.specialized import groups_for
    a=ev('a').model_copy(update={'graph_paths':[{'kind':'proposition_path','sources':['a','b'],'propositions':['p1','p2'],'association_only':True}]})
    assert select_groups([a],groups_for([a]),1000,'task_path_coverage',budget_unit='utf8_bytes').evidence_ids==['Ea']


def test_first_round_subquery_preserves_actual_task_id():
    from types import SimpleNamespace as NS
    from workbench.agent.retrieval import QueryRetrieval
    from workbench.domain.contracts import RetrievalConfig,RetrievalHit
    config=RetrievalConfig(profile='standard',graph_strategy='legacy')
    hit=RetrievalHit(query_id='q',round=1,channel='bm25',kb_id='k',index_revision='r',chunk_id='c',rank=1,score=1,elapsed_ms=0,config_fingerprint='x')
    obj=object.__new__(QueryRetrieval);obj.run=NS(spec=NS(config=config,scope=NS(revisions={'k':'r'})),room_for=lambda n:True,emit=lambda *a:None)
    obj.search_text=lambda *a:([hit],1)
    r=obj.retrieve({'query':'original','queries':['subquery'],'query_tasks':{'subquery':'t1'},'tool_calls':0})
    assert r['hits'][0]['subquestion_id']=='t1'


def test_task_order_is_dependency_topology_not_model_list_order():
    from workbench.retrieval.group_selector import task_topology
    assert task_topology({'tasks':[{'task_id':'b','depends_on':['a']},{'task_id':'a','depends_on':[]}]})==['a','b']


def test_grouped_rank_two_text_gets_independent_option():
    candidates=[ev(x, x*80) for x in 'abcde']
    groups=[EvidenceGroup(id='wide',items=['p'],alternatives=[['Eb','Ec','Ed','Ee']],path=['p'])]
    result=select_groups(candidates,groups,200,'task_path_coverage',budget_unit='utf8_bytes')
    assert result.evidence_ids==['Ea','Eb']
    assert '来源路径导航' not in result.sent_text


def test_selected_anchor_cannot_boost_low_rank_tail():
    candidates=[ev(x, x*80) for x in 'abc']
    groups=[EvidenceGroup(id='wide',items=['p'],alternatives=[['Ea','Ec']])]
    result=select_groups(candidates,groups,200,'task_path_coverage',budget_unit='utf8_bytes')
    assert result.evidence_ids==['Ea','Eb']


def test_partial_text_does_not_publish_atomic_group():
    from workbench.retrieval.group_selector import complete_group_ids
    candidates=[ev(x,x*80) for x in 'ab']
    groups=[EvidenceGroup(id='g',items=['p'],alternatives=[['Ea','Eb']],path=['p'])]
    result=select_groups(candidates,groups,110,'task_path_coverage',budget_unit='utf8_bytes')
    assert result.evidence_ids==['Ea']
    assert complete_group_ids(groups,result.evidence_ids,{e.evidence_id:e for e in candidates})==set()
    assert complete_group_ids(groups,['Ea','Eb'],{e.evidence_id:e for e in candidates})=={'g'}
    assert '来源路径导航' not in result.sent_text


def test_incompatible_structural_group_cannot_render_navigation_through_text_options():
    a,b=ev('a','a'),ev('b','b')
    group=EvidenceGroup(id='wrong-version',items=['p'],alternatives=[['Ea','Eb']],path=['p'],applicability='incompatible')
    result=select_groups([a,b],[group],1000,'task_path_coverage',budget_unit='utf8_bytes')
    assert result.evidence_ids==['Ea','Eb']
    assert '来源路径导航' not in result.sent_text
    assert result.selection_trace[-1]['complete_structured_group_ids']==[]
