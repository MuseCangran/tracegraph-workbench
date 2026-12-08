"""Real in-process HTTP and SQLite; no model calls or external services."""
from fastapi.testclient import TestClient

from workbench.domain.contracts import QueryScope
from workbench.enterprise import create_enterprise_app
from workbench.security import COOKIE_NAME, new_session
from workbench.storage.schema import QueryRun, RunEvent, User, uid
from workbench.tests.test_media_contracts import media_platform


def test_retrieval_api_preserves_quality_diagnostics_but_excludes_private_events(media_platform):
    database, settings, ids, _, _, token, _ = media_platform
    run_id = uid()
    events = [
        ('reranked', {'input_ids':['Ea'], 'output_ids':['Ea'], 'scores':[{'index':0, 'score':0.9}]}),
        ('rerank_skipped', {'reason':'reserved_final_answer_budget'}),
        ('rerank_fallback', {'reason':'model_connection_failed', 'order':'fusion'}),
        ('rerank_truncated', {'input_count':120, 'admitted_count':100, 'policy':'fusion_first_100_within_input_limit'}),
        ('task_assessment_item_errors', {'errors':[{'index':1, 'code':'invalid_finding'}]}),
        ('retrieval_stopped', {'reason':'reserved_finalization_budget'}),
        ('path_embedding_skipped', {'reason':'model_call_budget_exceeded'}),
    ]
    with database.transaction() as db:
        db.add(QueryRun(id=run_id, user_id=ids['alice'], conversation_id=ids['conversation'],
            request_key=run_id, question='Synthetic question', config={}, status='refused',
            scope=QueryScope(user_id=ids['alice'], revisions={ids['kb']:ids['r2']},
                             permission_epochs={ids['kb']:0}).model_dump()))
        db.flush()
        # Reverse insertion order ensures the endpoint retains chronological sequence.
        db.add_all(RunEvent(run_id=run_id, sequence=i, kind=kind, payload=payload)
                   for i, (kind, payload) in reversed(list(enumerate(events, 1))))
        db.add(RunEvent(run_id=run_id, sequence=8, kind='provider_private',
                        payload={'api_key':'synthetic-secret-must-not-export'}))
        other_token = new_session(db, db.get(User, ids['bob']), 1)
    with TestClient(create_enterprise_app(settings, database)) as client:
        client.cookies.set(COOKIE_NAME, token)
        response = client.get(f'/api/runs/{run_id}/retrieval')
        assert response.status_code == 200
        actual = response.json()['execution_events']
        assert [(e['kind'], e['payload']) for e in actual] == events
        assert [e['sequence'] for e in actual] == list(range(1, 8))
        assert all(e['created_at'] for e in actual)
        assert 'synthetic-secret-must-not-export' not in response.text
        client.cookies.set(COOKIE_NAME, other_token)
        assert client.get(f'/api/runs/{run_id}/retrieval').status_code == 404
