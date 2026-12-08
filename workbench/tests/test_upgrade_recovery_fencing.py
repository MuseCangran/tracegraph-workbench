"""Takeover between an SQL intent or HTTP send and its subsequent receipt."""
from datetime import timedelta

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from workbench.agent import retrieval, workflow
from workbench.agent.budget import has_finalization_room
from workbench.agent.runs import claim_run, complete, require_run
from workbench.agent.runtime import QueryRuntime, load_spec
from workbench.domain.scope import ScopeError
from workbench.models.providers import ModelError
from workbench.storage.schema import ModelCall, QueryRun, utcnow
from workbench.tests.test_upgrade_workflow import (
    action, comparison_sources, media_platform, query_case, submit_upgrade,
)


@pytest.mark.parametrize('boundary', ['before_send', 'outcome_unknown', 'after_receipt'])
def test_upgrade_feedback_resume_checks_unsent_budget(
        query_case, submit_upgrade, comparison_sources, monkeypatch, boundary):
    case = query_case
    case.responses['agent_decision'] = [
        action('search_text', {'query': 'PUMP-A V2.0 E17 reset conditions'}), action('answer')]
    submit_upgrade[0]('Compare PUMP-A E17 reset conditions in V2.0 and V2.1',
                      {'context_tokens': 440, 'parent_context': False}, evidence_feedback='bounded',
                      agent_config={'max_model_calls': 4})
    checkpoint = InMemorySaver()
    execute = retrieval.execute_tool

    class WorkerInterrupted(BaseException):
        pass

    def interrupt(context, tool, **kwargs):
        if kwargs.get('operation_id') and boundary == 'before_send':
            raise WorkerInterrupted()
        result = execute(context, tool, **kwargs)
        if kwargs.get('operation_id') and boundary == 'after_receipt':
            raise WorkerInterrupted()
        return result

    def interrupt_search():
        if boundary == 'outcome_unknown' and len(case.searches) == 2:
            raise WorkerInterrupted()

    with monkeypatch.context() as patch:
        patch.setattr(case, 'search_hook', interrupt_search)
        patch.setattr(retrieval, 'execute_tool', interrupt)
        with pytest.raises(WorkerInterrupted):
            workflow.run_query(case.database, case.settings, case.run_id, checkpoint)
    deadline = load_spec(case.database, case.run_id).deadline
    with case.database.transaction() as db:
        run = db.get(QueryRun, case.run_id)
        calls = db.scalars(select(ModelCall).where(ModelCall.run_id == run.id)).all()
        assert len(calls) == 2 and has_finalization_room(db, run, 0)
        for n in range(2):
            db.add(ModelCall(run_id=run.id, purpose='agent_decision', config_fingerprint='test',
                             request_hash=f'consumed-{n}', status='received', details={}))
        db.flush()
        assert not has_finalization_room(db, run, 0)
        run.lease_expires_at = utcnow() - timedelta(seconds=1)
    workflow.run_query(case.database, case.settings, case.run_id, checkpoint)
    snapshot = case.snapshot()
    assert len(case.searches) == (1 if boundary == 'before_send' else 2)
    starts = [e for e in snapshot.events if e.kind == 'tool_started' and e.payload.get('operation_id')]
    assert len(starts) == int(boundary != 'before_send')
    feedback, = [e.payload for e in snapshot.events if e.kind == 'evidence_feedback']
    if boundary == 'before_send':
        assert feedback['route'] == 'reserved_final_answer_budget'
    elif boundary == 'outcome_unknown':
        assert feedback['tool_stop_reason'] == 'feedback_outcome_unknown'
    else:
        assert feedback['tool_status'] == 'ok' and feedback['sides'][1]['status'] == 'selected'
    assert feedback['deadline'] == deadline and len(snapshot.turns) == 1


@pytest.mark.parametrize('streaming', [False, True])
def test_upgrade_feedback_resume_fences_late_model_receipt(
        query_case, submit_upgrade, monkeypatch, streaming):
    assert_late_model_receipt(query_case, submit_upgrade, monkeypatch, streaming)


def assert_late_model_receipt(case, submit_upgrade, monkeypatch, streaming):
    submit_upgrade[0](evidence_feedback='bounded')
    rid = case.run_id
    old_token = claim_run(case.database, rid)
    provider = QueryRuntime(case.database, case.settings, rid, old_token, load_spec(case.database, rid)).provider('chat')
    messages = [{'role': 'user', 'content': 'synthetic'}]
    client = httpx.Client
    requests = []

    def takeover(request):
        requests.append(request)
        with case.database.transaction() as db:
            assert db.scalar(select(ModelCall).where(ModelCall.run_id == rid)).status == 'started'
            db.get(QueryRun, rid).lease_expires_at = utcnow() - timedelta(seconds=1)
        token = claim_run(case.database, rid)
        with case.database.transaction() as db:
            call = db.scalar(select(ModelCall).where(ModelCall.run_id == rid))
            assert call.status == 'response_unknown'
            complete(db, require_run(db, rid, token), 'tool_error', stop='prior_request_outcome_unknown')
        if streaming:
            return httpx.Response(200, content=b'data: [DONE]\n\n')
        return httpx.Response(200, json={'choices': [{'message': {'content': 'late'}}]})

    monkeypatch.setattr(httpx, 'Client', lambda **kw: client(transport=httpx.MockTransport(takeover), **kw))
    with pytest.raises((ScopeError, ModelError), match='lease_lost'):
        if streaming:
            list(provider.stream_chat(messages))
        else:
            provider._post('/chat/completions', {'messages': messages}, 'answer')
    with case.database.transaction() as db:
        call = db.scalar(select(ModelCall).where(ModelCall.run_id == rid))
        assert call.status == 'response_unknown' and call.details.get('interrupted')
        assert 'replay_response' not in call.details and 'stream_text' not in call.details
    snapshot = case.snapshot()
    assert len(requests) == len(snapshot.turns) == 1
    assert snapshot.run.usage['calls'] == [
        {'id': call.id, 'purpose': call.purpose, 'status': call.status, **call.details}]
