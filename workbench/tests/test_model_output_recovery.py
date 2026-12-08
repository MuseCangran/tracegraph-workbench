import pytest
from workbench.agent.model_output import parse_json_object,parse_task_assessment
from workbench.agent.task_graph import TaskPlan


def test_single_json_fence_only():
    assert parse_json_object('```json\n{"a":1}\n```')=={'a':1}
    for value in ['explanation {"a":1}','[]','```json\n{}\n```\n```json\n{}\n```']:
        with pytest.raises(ValueError):parse_json_object(value)


def test_valid_findings_survive_null_and_bad_sibling():
    p=TaskPlan(tasks=[{'task_id':'t1','question_template':'x'},{'task_id':'t2','question_template':'y'}])
    raw='{"findings":[{"task_id":"t1","status":"supported","value":"x","citations":["[E1]"],"quotes":["x"]},{"task_id":"t2","status":"supported","value":null},{"task_id":"alien","status":"supported","value":"fake"}],"next_query":null,"next_channel":"none"}'
    a,errors=parse_task_assessment(raw,p,{'E1'})
    assert a.findings[0].citations==['E1']
    assert a.findings[1].status=='unknown'
    assert len(a.findings)==2 and errors
    assert a.next_channel=='none' and a.next_query==''


def test_external_citation_cannot_be_supported():
    p=TaskPlan(tasks=[{'task_id':'t1','question_template':'x'}])
    a,errors=parse_task_assessment('{"findings":[{"task_id":"t1","status":"supported","value":"x","quotes":["x"],"citations":["[EX]"]}]}',p,{'E1'})
    assert a.findings[0].status=='unknown'


def test_unhashable_task_id_only_discards_bad_item():
    p=TaskPlan(tasks=[{'task_id':'t1','question_template':'x'}])
    a,errors=parse_task_assessment('{"findings":[{"task_id":"t1","status":"missing"},{"task_id":[],"status":"missing"}]}',p,set())
    assert [f.task_id for f in a.findings]==['t1'] and errors


def test_none_assessment_action_never_starts_search():
    from types import SimpleNamespace as NS
    from workbench.agent.planning import QueryPlanning
    from workbench.domain.contracts import RetrievalConfig
    from workbench.tests.test_specialized import ev
    config=RetrievalConfig(profile='standard',task_planning=True)
    runtime=NS(spec=NS(config=config,scope=NS(revisions={'k':'r'}),question='Question',limits=NS(max_tool_calls=12)),scope_guard=lambda:None,room_for=lambda n:True,emit=lambda *a:None)
    chat=NS(chat=lambda *a:'{"findings":[{"task_id":"t1","status":"missing"}],"next_channel":"none","discovered_terms":["Alpha"]}')
    def forbidden(*a):raise AssertionError('none action triggered search')
    retrieval=NS(evidence_for=lambda h:[ev('a','Alpha')],search_text=forbidden)
    state={'round':1,'hits':[],'tool_calls':0,'task_plan':{'tasks':[{'task_id':'t1','question_template':'Question'}]},'seen_queries':['Question']}
    assert QueryPlanning(runtime,chat,retrieval).supplement(state)['stop']=='assessment_no_action'
