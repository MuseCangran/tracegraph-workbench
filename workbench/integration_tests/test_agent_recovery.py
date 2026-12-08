"""Collect offline only; execution requires isolated PG authorization, no models."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta
from threading import Event, local
from time import monotonic, sleep
import pytest
from sqlalchemy import select, text
from workbench.integration_tests.test_management import platform
from workbench.tests.test_upgrade_workflow import (
    action, assert_feedback_recovery, comparison_sources, query_case, submit_upgrade,
)
from workbench.runtime.admission import AdmissionPolicy,AdmissionError,admit_request
from workbench.agent.runs import claim_run,require_run
from workbench.domain.contracts import QueryScope,RetrievalConfig
from workbench.domain.scope import ScopeError
from workbench.storage.schema import User,Conversation,QueryRun,ModelCall,uid,utcnow

pytestmark=pytest.mark.skipif(os.getenv('WORKBENCH_AGENT_INTEGRATION')!='1',reason='requires isolated PG/service authorization')

def test_real_pg_serializes_global_slots(platform):
    database=platform[1]
    def submit(n):
        try:
            with database.transaction() as db:admit_request(db,'query',str(n),str(n),AdmissionPolicy(global_slots=2));return True
        except AdmissionError:return False
    with ThreadPoolExecutor(max_workers=8) as pool:assert sum(pool.map(submit,range(16)))==2

def test_real_pg_takeover_fences_old_worker_and_marks_unknown_model(platform):
    database=platform[1];rid=uid();cid=uid()
    with database.transaction() as db:
        user=db.scalar(select(User))
        db.add(Conversation(id=cid,user_id=user.id,title='synthetic recovery'));db.flush()
        db.add(QueryRun(id=rid,user_id=user.id,conversation_id=cid,request_key=rid,question='synthetic',status='running',
            lease_token='old-worker',lease_expires_at=utcnow()-timedelta(seconds=10),
            scope=QueryScope(user_id=user.id,revisions={},permission_epochs={}).model_dump(),config={'retrieval':RetrievalConfig().model_dump()}));db.flush()
        db.add(ModelCall(run_id=rid,purpose='answer',config_fingerprint='fixture',request_hash='fixture',status='started',details={}))
    token=claim_run(database,rid)
    assert token and token!='old-worker'
    with database.transaction() as db:
        with pytest.raises(ScopeError):require_run(db,rid,'old-worker')
        assert db.scalar(select(ModelCall).where(ModelCall.run_id==rid)).status=='response_unknown'


@pytest.fixture
def media_platform(platform, monkeypatch):
    from sqlalchemy.engine import make_url
    from workbench.agent.checkpoints import setup
    from workbench.tests.test_media_contracts import seed_media_platform

    _, database, settings, *_ = platform
    # The management fixture provisions and then drops this per-test schema.
    options = make_url(settings.database_url).query['options']
    schema = options.removeprefix('-csearch_path=')
    assert re.fullmatch(r'integration_[a-f0-9]{32}', schema)
    monkeypatch.setenv('WORKBENCH_CHECKPOINT_SCHEMA', schema)
    setup(settings)
    return seed_media_platform(database, settings)


@pytest.mark.parametrize('boundary', ['before_send', 'outcome_unknown', 'after_receipt', 'before_save'])
def test_upgrade_feedback_takeover(query_case, submit_upgrade, comparison_sources, monkeypatch, boundary):
    from workbench.agent.checkpoints import saver

    assert_feedback_recovery(query_case, submit_upgrade, comparison_sources, monkeypatch, boundary,
                             lambda: saver(query_case.settings))


@pytest.mark.parametrize('streaming', [False, True])
def test_upgrade_feedback_takeover_late_receipt(query_case, submit_upgrade, monkeypatch, streaming):
    from workbench.tests.test_upgrade_recovery_fencing import assert_late_model_receipt

    assert_late_model_receipt(query_case, submit_upgrade, monkeypatch, streaming)


@pytest.mark.parametrize('order', ['takeover_first', 'persist_first'])
def test_context_persist_takeover(query_case, submit_upgrade, comparison_sources, monkeypatch, order):
    from workbench.agent import context, workflow
    from workbench.agent.checkpoints import saver
    from workbench.agent.runtime import QueryRuntime, load_spec

    case = query_case
    submit, api = submit_upgrade
    old_id, new_id = [comparison_sources[side][0] for side in ('old', 'new')]
    selected = {old_id, new_id}
    old_query = 'PUMP-A V2.0 E17 reset conditions'
    case.responses['agent_decision'] = [action('search_text', {'query': old_query}), action('answer')]

    def answer(messages):
        prompt = json.loads(messages[-1]['content'])['context']
        assert all(f'[{eid}]' in prompt for eid in selected)
        return {'status': 'answered', 'claims': [
            {'text': source.split('. ')[0] + '.', 'citations': [eid]}
            for eid, _, source in comparison_sources.values()]}

    case.responses['answer'] = answer
    submit('Compare PUMP-A E17 reset conditions in V2.0 and V2.1',
           {'context_tokens': 440, 'parent_context': False}, evidence_feedback='bounded')
    rid = case.run_id
    old_ready, resume_persist, resume_workflow = Event(), Event(), Event()
    validation = local()
    old_token = old_pid = None
    old_errors = []
    heartbeat = QueryRuntime.heartbeat
    persist = context.QueryContext.persist
    require_run = context.require_run
    save_failure = workflow.save_failure

    def controlled_heartbeat(run):
        nonlocal old_token
        if old_token is None:
            old_token = run.token
            return nullcontext()  # The test expires this worker's lease explicitly.
        return heartbeat(run)

    def pause_persist(query_context, evidence, bundle):
        target = {old_id} if order == 'takeover_first' else selected
        if query_context.run.token != old_token or set(bundle.evidence_ids) != target:
            return persist(query_context, evidence, bundle)
        with case.database.transaction() as db:
            db.get(QueryRun, rid).lease_expires_at = utcnow() - timedelta(seconds=1)
        if order == 'takeover_first':
            old_ready.set()
            assert resume_persist.wait(20)
            return persist(query_context, evidence, bundle)
        validation.pause = True
        try:
            persist(query_context, evidence, bundle)
        finally:
            validation.pause = False
        assert resume_workflow.wait(20)

    def pause_after_validation(db, run_id, token):
        nonlocal old_pid
        run = require_run(db, run_id, token)
        if getattr(validation, 'pause', False):
            old_pid = db.scalar(select(text('pg_backend_pid()')))
            old_ready.set()
            assert resume_persist.wait(20)
        return run

    def record_failure(run, exc):
        if run.token == old_token:
            old_errors.append(exc)
        save_failure(run, exc)

    monkeypatch.setattr(QueryRuntime, 'heartbeat', controlled_heartbeat)
    monkeypatch.setattr(context.QueryContext, 'persist', pause_persist)
    monkeypatch.setattr(context, 'require_run', pause_after_validation)
    monkeypatch.setattr(workflow, 'save_failure', record_failure)

    def run_worker():
        with saver(case.settings) as checkpoint:
            workflow.run_query(case.database, case.settings, rid, checkpoint)

    def takeover_is_waiting(takeover):
        expires = monotonic() + 4  # Shorter than the database's 5-second lock timeout.
        with case.database.engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
            while not takeover.done() and monotonic() < expires:
                if conn.scalar(text('SELECT EXISTS (SELECT 1 FROM pg_stat_activity '
                                    'WHERE :pid = ANY(pg_blocking_pids(pid)))'), {'pid': old_pid}):
                    return True
                sleep(0.01)
        return False

    with ThreadPoolExecutor(max_workers=2) as workers:
        old = workers.submit(run_worker)
        try:
            assert old_ready.wait(15)
            deadline = load_spec(case.database, rid).deadline
            takeover = workers.submit(run_worker)
            if order == 'persist_first':
                waited_for_old = takeover_is_waiting(takeover)
                if waited_for_old:
                    resume_persist.set()
            takeover.result(timeout=15)
            completed = case.snapshot()
        finally:
            resume_persist.set()
            resume_workflow.set()
        old.result(timeout=15)

    snapshot = case.snapshot()
    sql_events = [(e.sequence, e.kind, e.payload) for e in snapshot.events]
    assert sql_events == [(e.sequence, e.kind, e.payload) for e in completed.events]
    assert snapshot.run.context_bundle == completed.run.context_bundle
    assert {e.evidence_id: e.in_context for e in snapshot.evidence} == {
        e.evidence_id: e.in_context for e in completed.evidence}
    error, = old_errors
    assert isinstance(error, ScopeError) and error.code == 'lease_lost'

    _, takeover_started = [e for e in snapshot.events if e.kind == 'run_started']
    context_events = [(e.sequence < takeover_started.sequence, set(e.payload['selected']))
                      for e in snapshot.events if e.kind == 'context_ready']
    if order == 'takeover_first':
        assert context_events == [(False, {old_id}), (False, selected)]
    else:
        assert waited_for_old
        assert context_events == [(True, {old_id}), (True, selected), (False, selected)]
    context_ready = [e for e in snapshot.events if e.kind == 'context_ready'][-1]
    assert context_ready.payload['hash'] == snapshot.run.context_bundle['sent_text_hash']
    final, = [e for e in snapshot.events if e.kind == 'final']
    feedback, = [e.payload for e in snapshot.events if e.kind == 'evidence_feedback']
    assert feedback['deadline'] == deadline == load_spec(case.database, rid).deadline
    assert set(feedback['final_evidence_ids']) == selected
    for kind in ('tool_started', 'tool_result'):
        assert len([e for e in snapshot.events if e.kind == kind and e.payload.get('operation_id')]) == 1
    assert len(case.searches) == 2 and [purpose for purpose, _ in case.calls].count('answer') == 1
    assert len(snapshot.turns) == 1 and snapshot.run.status == 'answered'
    assert set(snapshot.run.context_bundle['evidence_ids']) == selected
    assert {e.evidence_id for e in snapshot.evidence if e.in_context} == selected
    assert {e.evidence_id for e in snapshot.evidence if e.cited} == selected
    assert set(final.payload['citations']) == set(snapshot.run.citations) == selected
    assert final.payload['answer'] == snapshot.run.answer

    run = api.get(f'/api/runs/{rid}').raise_for_status().json()
    retrieval = api.get(f'/api/runs/{rid}/retrieval').raise_for_status().json()
    assert run['status'] == snapshot.run.status and run['answer'] == snapshot.run.answer
    assert run['citations'] == retrieval['citations'] == snapshot.run.citations
    assert run['context_bundle'] == retrieval['context_bundle'] == snapshot.run.context_bundle
    assert {e['evidence_id'] for e in retrieval['evidence'] if e['in_context'] and e['cited']} == selected
    stream = api.get(f'/api/runs/{rid}/events').raise_for_status().text
    assert [(int(seq.removeprefix('id: ')), kind.removeprefix('event: '), json.loads(data.removeprefix('data: ')))
            for seq, kind, data in (record.splitlines() for record in stream.strip().split('\n\n'))] == sql_events


def test_context_persist_takeover_clears_previous_candidate(query_case, submit_upgrade, comparison_sources):
    from workbench.agent.context import QueryContext
    from workbench.agent.runtime import QueryRuntime, load_spec
    from workbench.domain.evidence import hydrate

    case = query_case
    submit_upgrade[0](config={'context_tokens': 440, 'parent_context': False})
    rid = case.run_id
    spec = load_spec(case.database, rid)
    token = claim_run(case.database, rid)
    context = QueryContext(QueryRuntime(case.database, case.settings, rid, token, spec), None)
    ids = [comparison_sources[side][0] for side in ('old', 'new')]
    with case.database.transaction() as db:
        evidence = [hydrate(db, spec.scope, eid[1:], case.ids['kb'], ['bm25']) for eid in ids]
    initial = context.select(evidence, {})
    assert set(initial.evidence_ids) == set(ids)
    context.persist(evidence, initial)

    remaining = evidence[:1]
    replacement = context.select(remaining, {})
    context.persist(remaining, replacement)

    snapshot = case.snapshot()
    assert snapshot.run.context_bundle['evidence_ids'] == [ids[0]]
    assert {row.evidence_id: row.in_context for row in snapshot.evidence} == {ids[0]: True, ids[1]: False}
    assert [e.payload['selected'] for e in snapshot.events if e.kind == 'context_ready'] == [
        initial.evidence_ids, replacement.evidence_ids]
