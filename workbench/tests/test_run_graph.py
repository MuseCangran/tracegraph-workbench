"""Synthetic run-graph contracts; no graph service or model is used."""
from types import SimpleNamespace

from workbench.domain.run_graph import build_run_graph, graph_page


def fixture(cited=True):
    run = SimpleNamespace(id='run', status='answered', scope={'revisions': {'kb': 'rev'}, 'permission_epochs': {'kb': 1}}, citations=['Ea'] if cited else [], context_bundle={})
    path = {'kind': 'fact', 'sources': ['a', 'b'], 'propositions': ['p'], 'association_only': True}
    rows = [{'evidence_id': 'E'+cid, 'chunk_id': cid, 'kb_id': 'kb', 'index_revision': 'rev', 'document_name': cid+'.md', 'graph_paths': [path], 'in_context': True, 'cited': cid=='a' and cited} for cid in ['a', 'b']]
    artifact = {'entities': [{'id':'e', 'name':'产品'}], 'propositions':[{'id':'p','text':'有条件的限制','entities':['e'],'source_ids':['a','b']}], 'facts':[{'id':'f','subject':'e','predicate':'limit','value':'10','unit':'ms','polarity':'negative','conditions':{'mode':'safe'},'exceptions':['维护时除外'],'business_version':'v1','proposition_id':'p','source_ids':['a','b']}], 'relations': []}
    return run, rows, {('kb', 'rev'): artifact}


def test_complete_groups_and_fact_qualifiers_survive():
    run, rows, artifacts = fixture()
    graph = build_run_graph(run, rows, artifacts)
    assert graph['status'] == 'ready'
    edge = next(e for e in graph['edges'] if e['relation_label']=='limit')
    assert edge['evidence_groups'] == [['Ea', 'Eb']]
    assert edge['conditions'] == {'mode':'safe'}
    assert edge['polarity']=='negative' and edge['unit']=='ms'
    assert edge['association_only'] and edge['evidence_status']=='cited'
    assert not graph['claim_links']
    assert all('kb:rev:' in n['id'] for n in graph['nodes'])


def test_missing_support_hides_entire_relationship_and_names():
    run, rows, artifacts = fixture()
    graph = build_run_graph(run, rows[:1], artifacts)
    assert not graph['edges'] and not graph['nodes'] and not graph['sources']


def test_cited_and_related_are_distinct_without_score_as_probability():
    run, rows, artifacts = fixture(False)
    graph = build_run_graph(run, rows, artifacts)
    assert not graph_page(graph, view='cited')['edges']
    page = graph_page(graph, view='related')
    assert page['edges'] and all(e['evidence_status']=='context_only' for e in page['edges'])
    assert 'probability' not in str(page)


def test_unknown_old_artifact_is_unavailable_not_current_graph():
    run, rows, _ = fixture()
    assert build_run_graph(run, rows, {})['status'] == 'unavailable'
    for row in rows: row['graph_paths'] = []
    assert build_run_graph(run, rows, {})['status'] == 'no_graph'


def test_pages_bound_nodes_edges_and_bind_cursor_to_view():
    import pytest
    run, rows, artifacts = fixture()
    graph = build_run_graph(run, rows, artifacts)
    # Repeat self-contained paths with unique nodes to exceed a display page.
    edge = graph['edges'][0]
    graph['nodes'] = [{'id':str(i),'label':str(i),'kind':'entity'} for i in range(100)]
    graph['edges'] = [{**edge,'id':str(i),'source':str(i*2),'target':str(i*2+1)} for i in range(50)]
    page = graph_page(graph, view='cited')
    assert len(page['nodes'])<=40 and len(page['edges'])<=60
    assert page['truncation']['next_cursor']
    with pytest.raises(ValueError): graph_page(graph,view='related',cursor=page['truncation']['next_cursor'])
    next_page=graph_page(graph,view='cited',cursor=page['truncation']['next_cursor'])
    assert not {e['id'] for e in page['edges']} & {e['id'] for e in next_page['edges']}


def test_endpoint_owns_run_and_invalidates_whole_scope(tmp_path):
    from workbench.tests.test_enterprise import platform as setup
    from workbench.storage.schema import Conversation, QueryRun, User
    from sqlalchemy import select
    fixture_generator=setup.__wrapped__(tmp_path)
    client,database,settings,kb=next(fixture_generator)
    try:
        with database.transaction() as db:
            user=db.scalar(select(User).where(User.email=='alice@example.test'))
            conversation=Conversation(user_id=user.id,title='synthetic')
            db.add(conversation);db.flush()
            run=QueryRun(user_id=user.id,conversation_id=conversation.id,request_key='graph-test',question='synthetic',scope={'user_id':user.id,'revisions':{},'permission_epochs':{}},config={},status='answered')
            db.add(run);db.flush();identifier=run.id
        response=client.get(f'/api/runs/{identifier}/knowledge-graph')
        assert response.status_code==200
        assert response.json()['status']=='no_graph'
        with database.transaction() as db:
            run=db.get(QueryRun,identifier)
            run.scope={**run.scope,'revisions':{kb:'missing-revision'},'permission_epochs':{kb:0}}
        response=client.get(f'/api/runs/{identifier}/knowledge-graph')
        assert response.status_code==410 and 'nodes' not in response.json()
        client.post('/api/session',json={'email':'bob@example.test','password':'test-password-123'})
        assert client.get(f'/api/runs/{identifier}/knowledge-graph').status_code==404
    finally:
        try: next(fixture_generator)
        except StopIteration: pass


def test_legacy_saved_names_are_displayed_as_association_not_causality():
    run, rows, _ = fixture()
    for row in rows:
        row['graph_paths']=[{'sources':['a','b'],'edges':[{'id':'old','source':'ALICE','target':'ACME','sources':['a','b'],'description':'works at'}]}]
    graph=build_run_graph(run,rows,{})
    assert {n['label'] for n in graph['nodes']}=={'ALICE','ACME'}
    assert graph['edges'][0]['relation_label']=='相关'


def test_query_defaults_keep_retrieval_and_agent_rounds_separate(monkeypatch):
    import json
    from workbench.api.chat import Submit
    monkeypatch.setenv('WORKBENCH_QUERY_DEFAULTS_JSON',json.dumps({'schema_version':1,'retrieval':{'profile':'standard','max_rounds':3,'top_k':17},'agent':{'max_search_rounds':4}}))
    body=Submit.model_validate({'question':'q','request_key':'abcdefgh','kb_ids':['kb'],'engine':'agent-v1','config':{'top_k':9}})
    assert body.config.top_k==9 and body.config.max_rounds==3
    assert body.agent_config.max_search_rounds==4


def test_terminal_run_persists_graph_snapshot_without_changing_answer(tmp_path):
    from workbench.tests.test_enterprise import platform as setup
    from workbench.agent.runs import complete
    from workbench.storage.schema import Conversation, QueryRun, RunEvent, User
    from sqlalchemy import select
    fixture_generator=setup.__wrapped__(tmp_path)
    client,database,settings,kb=next(fixture_generator)
    try:
        with database.transaction() as db:
            user=db.scalar(select(User).where(User.email=='alice@example.test'))
            conversation=Conversation(user_id=user.id,title='synthetic');db.add(conversation);db.flush()
            run=QueryRun(user_id=user.id,conversation_id=conversation.id,request_key='snapshot-test',question='synthetic',scope={'user_id':user.id,'revisions':{},'permission_epochs':{}},config={},status='running');db.add(run);db.flush()
            complete(db,run,'answered',answer='saved answer')
            snapshot=db.scalar(select(RunEvent).where(RunEvent.run_id==run.id,RunEvent.kind=='knowledge_graph_snapshot'))
            assert snapshot is not None and snapshot.payload['status']=='no_graph'
            assert run.answer=='saved answer'
    finally:
        try:next(fixture_generator)
        except StopIteration:pass


def test_incomplete_context_group_is_never_presented_as_cited_relation():
    run, rows, artifacts=fixture()
    rows[1]['in_context']=False
    graph=build_run_graph(run,rows,artifacts)
    assert graph_page(graph,view='cited')['edges']==[]
    assert graph_page(graph,view='related')['edges']


def test_snapshot_permission_filter_hides_every_dependent_edge():
    from workbench.domain.run_graph import authorized_snapshot
    run,rows,artifacts=fixture()
    saved=build_run_graph(run,rows,artifacts)
    graph=authorized_snapshot(saved,rows[:1])
    assert not graph['nodes'] and not graph['edges'] and not graph['sources']
    assert graph['snapshot_id']!=saved['snapshot_id']


def test_conversation_restores_active_run_not_only_completed_turns(tmp_path):
    from workbench.tests.test_enterprise import platform as setup
    from workbench.storage.schema import Conversation, QueryRun, User
    from sqlalchemy import select
    fixture_generator=setup.__wrapped__(tmp_path)
    client,database,settings,kb=next(fixture_generator)
    try:
        with database.transaction() as db:
            user=db.scalar(select(User).where(User.email=='alice@example.test'))
            conversation=Conversation(user_id=user.id,title='synthetic');db.add(conversation);db.flush()
            run=QueryRun(user_id=user.id,conversation_id=conversation.id,request_key='active-test',question='synthetic',scope={'user_id':user.id,'revisions':{},'permission_epochs':{}},config={},status='running');db.add(run);db.flush()
            conversation.active_run_id=run.id;cid=conversation.id;rid=run.id
        response=client.get(f'/api/rag/conversations/{cid}').json()
        assert response['turns']==[]
        assert response['active_run']['id']==rid and response['active_run']['status']=='running'
    finally:
        try:next(fixture_generator)
        except StopIteration:pass


def test_explicit_profile_change_does_not_inherit_incompatible_saved_agent_budget(monkeypatch):
    import json
    from workbench.api.chat import Submit
    monkeypatch.setenv('WORKBENCH_QUERY_DEFAULTS_JSON',json.dumps({'schema_version':1,'retrieval':{},'agent':{'profile':'deep','max_search_rounds':4,'max_actions':12}}))
    body=Submit.model_validate({'question':'q','request_key':'abcdefgh','kb_ids':['kb'],'engine':'agent-v1','agent_config':{'profile':'fast'}})
    assert body.agent_config.profile=='fast' and body.agent_config.max_search_rounds==2


def test_relational_flow_recovers_qualifiers_from_fixed_artifact():
    run,rows,artifacts=fixture()
    artifact=artifacts[('kb','rev')]
    artifact['entities'].append({'id':'target','name':'组件'})
    artifact['relations']=[{'id':'r','source':'e','target':'target','predicate':'requires','proposition_id':'p','source_ids':['a','b'],'conditions':{'mode':'safe'},'exceptions':['maintenance'],'polarity':'negative','unit':'ms','business_version':'v2'}]
    for row in rows:row['graph_paths']=[{'kind':'relational_flow_path','sources':['a','b'],'edges':[{'id':'r','source':'e','target':'target','predicate':'requires','conditions_json':'{"mode":"safe"}'}]}]
    edge=build_run_graph(run,rows,artifacts)['edges'][0]
    assert edge['conditions']=={'mode':'safe'} and edge['polarity']=='negative'
    assert edge['exceptions']==['maintenance'] and edge['business_version']=='v2'
