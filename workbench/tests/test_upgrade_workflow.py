"""Enterprise API replays using isolated SQL and controlled model responses."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from workbench.agent.workflow import run_query
from workbench.enterprise import create_enterprise_app
from workbench.models.providers import Provider
from workbench.storage.schema import IndexRevision, KnowledgeBase, QueryRun
from workbench.tests.test_query_workflow_contract import media_platform, query_case, support_verdict

PROVIDER_CHAT = Provider.chat


@pytest.fixture
def submit_upgrade(query_case, media_platform):
    case = query_case
    ids = case.ids
    with case.database.transaction() as db:
        db.get(KnowledgeBase, ids['kb']).active_index_revision_id = ids['r1']
    with TestClient(create_enterprise_app(case.settings, case.database)) as client:
        client.cookies.set('graphrag_session', media_platform[5])
        client.headers['X-Requested-With'] = 'GraphRAG'

        def submit(question='Read this document', config=None, **overrides):
            body = {
                'question': question, 'kb_ids': [ids['kb']], 'document_ids': [ids['doc']],
                'engine': 'agent-v1', 'request_key': 'upgrade-req',
                'config': {'mode': 'bm25', 'verify': False, 'rerank': False, 'rewrite': False, 'followup': False, 'task_planning': False, 'cache': False, **(config or {})},
                **overrides,
            }
            response = client.post('/api/runs', json=body)
            assert response.status_code == 202, response.text
            case.run_id = response.json()['run_id']
            return body

        yield submit, client


def action(name, arguments=None, task='original', **fields):
    return {'action': name, 'task_id': task, 'arguments': arguments or {}, **fields}


@pytest.mark.parametrize('scenario', ['empty_stop', 'invalid_graph', 'normal', 'zero_hits',
                                      'revoked', 'cancelled', 'no_text', 'budget', 'invalid_task', 'unsupported'])
def test_upgrade_first_action(query_case, submit_upgrade, scenario):
    case = query_case
    submit, _ = submit_upgrade
    question = 'What is this document about?' if scenario != 'invalid_graph' else 'What is the usage of F-TPICH?'
    first = action('stop', reason_summary='No document is available to inspect')
    if scenario == 'unsupported':
        question = 'Cancel my order and send me an email confirmation.'
        first = action('stop', reason_summary='I cannot cancel orders or send email.')
    if scenario == 'invalid_task':
        first = action('search_text', {'query': question}, task='')
    if scenario == 'invalid_graph':
        first = action('search_graph', {'query': 'usage of F-TPICH', 'evidence_ids': [],
                                       'bound_terms': ['F-TPICH']}, bound_terms=['F-TPICH'])
    if scenario == 'normal':
        first = action('search_text', {'query': question})
    if scenario == 'zero_hits':
        case.empty = True
    case.responses['agent_decision'] = [first, action('answer')]
    if scenario == 'no_text':
        with case.database.transaction() as db:
            db.get(IndexRevision, case.ids['r1']).manifest = {'capabilities': ['legacy_graph']}
    extra = {'agent_config': {'profile': 'fast', 'max_model_calls': 1}} if scenario == 'budget' else {}
    submit(question, {'graph': True}, **extra)

    def interrupt(purpose):
        if purpose != 'agent_decision':
            return
        with case.database.transaction() as db:
            if scenario == 'revoked':
                db.get(KnowledgeBase, case.ids['kb']).permission_epoch += 1
            if scenario == 'cancelled':
                db.get(QueryRun, case.run_id).cancel_requested = True

    case.chat_hook = interrupt
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    decisions = [e.payload for e in snapshot.events if e.kind == 'agent_decision']
    fallback = [e.payload for e in snapshot.events if e.kind == 'agent_first_action_fallback']
    tools = [e.payload for e in snapshot.events if e.kind == 'tool_result']
    payload = json.loads(case.calls[0][1][-1]['content'])
    assert payload['authorized_scope']['specified_document_count'] == 1
    assert 'search_graph' not in payload['available_tools']
    if scenario not in {'revoked', 'cancelled'}:
        assert decisions[0]['action'] == first['action']
    if scenario in {'empty_stop', 'invalid_graph', 'invalid_task', 'zero_hits', 'normal'}:
        assert case.searches == [(question, 'bm25', 1)]
        assert len(tools) == 1 and tools[0]['admitted']
        assert len(tools[0]['evidence_ids']) == int(scenario != 'zero_hits')
        assert len(fallback) == int(scenario != 'normal')
        if scenario == 'invalid_task':
            assert decisions[0]['task_id'] == ''
            assert next(e.payload for e in snapshot.events if e.kind == 'tool_started')['arguments']['task_id'] == 'original'
        if fallback:
            assert fallback[0]['executed'] is True
            assert fallback[0]['hit_count'] == len(tools[0]['evidence_ids'])
    else:
        assert not case.searches
        assert not tools
        assert not any(e['executed'] for e in fallback)


@pytest.fixture
def comparison_sources(query_case, monkeypatch):
    from workbench.domain.contracts import RetrievalHit, fingerprint
    from workbench.retrieval.lance import LanceStore
    from workbench.storage.schema import Chunk, ContentBlock, RevisionChunk, uid

    case = query_case
    ids = case.ids
    versions = {
        'old': ('V2.0', 'PUMP-A V2.0 E17 reset requires a 20 second hold. ' + 'Old manual details. ' * 5),
        'new': ('V2.1', 'PUMP-A V2.1 E17 reset requires a 60 second observation. ' + 'New manual details. ' * 5),
    }
    chunks = {}
    with case.database.transaction() as db:
        for ordinal, (task, (_, text)) in enumerate(versions.items(), 1):
            block = uid()
            chunk = chunks[task] = uid()
            db.add(ContentBlock(id=block, document_version_id=ids['v1'], content_revision_id=ids['c1'],
                                ordinal=ordinal, kind='paragraph', text=text,
                                locator={'line_start': ordinal + 1}, heading_path=[]))
            db.add(Chunk(id=chunk, document_version_id=ids['v1'], content_revision_id=ids['c1'],
                         ordinal=ordinal, text=text, retrieval_text=text,
                         source_spans=[{'block_id': block, 'start': 0, 'end': len(text)}]))
            db.flush()
            db.add(RevisionChunk(revision_id=ids['r1'], chunk_id=chunk))

    def search(store, scope, query, config, vector, round):
        case.searches.append((query, config.mode, round))
        if case.search_hook:
            case.search_hook()
        selected = [chunk for task, chunk in chunks.items()
                    if versions[task][0] in query and task != getattr(case, 'suppress_comparison_side', None)]
        if 'include distractor' in query:
            selected.insert(0, case.evidence_id[1:])
        return [RetrievalHit(query_id=fingerprint(query), round=round, channel='bm25', kb_id=ids['kb'],
                             index_revision=ids['r1'], chunk_id=chunk, rank=rank,
                             score=1.0, elapsed_ms=0, config_fingerprint=fingerprint(config.model_dump()))
                for rank, chunk in enumerate(selected, 1)]

    monkeypatch.setattr(LanceStore, 'search', search)
    return {task: ('E' + chunk, *versions[task]) for task, chunk in chunks.items()}


@pytest.mark.parametrize('budget', [256, 1000])
def test_upgrade_task_membership(query_case, submit_upgrade, comparison_sources, budget):
    case = query_case
    submit, _ = submit_upgrade
    plan = {'tasks': [
        {'task_id': 'old', 'question_template': 'PUMP-A V2.0 E17 reset'},
        {'task_id': 'new', 'question_template': 'PUMP-A V2.1 E17 reset', 'depends_on': ['old']},
    ]}
    case.responses['agent_decision'] = [
        action('search_text', {'query': 'PUMP-A V2.0 E17 reset'}, 'old', plan=plan),
        action('search_text', {'query': 'PUMP-A V2.1 E17 reset'}, 'new'),
        action('answer'),
    ]
    old, new = [comparison_sources[t][0] for t in ('old', 'new')]
    case.answer = {'status': 'answered', 'claims': [{'text': comparison_sources['old'][2], 'citations': [old]}]}
    submit('Compare PUMP-A E17 reset in V2.0 and V2.1',
           {'selection_strategy': 'task_path_coverage', 'context_tokens': budget,
            'context_budget_unit': 'utf8_bytes', 'parent_context': False})
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    agent = [e.payload for e in snapshot.events if e.kind == 'agent_state'][-1]
    assert [(a['task_id'], a['evidence_ids']) for a in agent['ledger']['actions']] == [('old', [old]), ('new', [new])]
    bundle = snapshot.run.context_bundle
    membership = {eid: row['task_membership'] for row in bundle['selection_trace']
                  for eid in row['sources'][0]}
    assert membership == ({old: ['old'], new: ['new']} if budget == 1000 else {old: ['old']})
    for eid in bundle['evidence_ids']:
        text = next(origin[2] for origin in comparison_sources.values() if origin[0] == eid)
        assert text in bundle['sent_text']
    missing = [o['task_id'] for o in bundle['omitted'] if o.get('reason') == 'task_evidence_not_selected']
    assert missing == ([] if budget == 1000 else ['new'])


def test_upgrade_task_membership_intersects_actual_candidates():
    from workbench.retrieval.group_selector import agent_task_selection

    tasks = [{'task_id': task, 'question_template': task} for task in ('old', 'new')]
    ledger = {'tasks': tasks, 'actions': [
        {'task_id': 'old', 'status': 'ok', 'evidence_ids': ['shared', 'revoked']},
        {'task_id': 'new', 'status': 'partial', 'evidence_ids': ['shared']},
        {'task_id': 'new', 'status': 'error', 'evidence_ids': ['failed']},
        {'task_id': 'guessed', 'status': 'ok', 'evidence_ids': ['unbound']},
    ]}
    assert agent_task_selection(ledger, {'shared', 'failed', 'unbound'}) == (
        {'shared': {'old', 'new'}}, ['old', 'new'])
    assert agent_task_selection({}, {'shared'}) == ({}, [])


@pytest.mark.parametrize('scenario', ['repaired', 'stream', 'still_invalid', 'verification_format',
                                      'missing_operation', 'missing_version', 'repair_service', 'repair_budget', 'reverify_budget'])
def test_upgrade_citation_recovery(query_case, submit_upgrade, monkeypatch, scenario):
    from types import SimpleNamespace
    from workbench.models.providers import ModelError, Provider
    from workbench.storage.schema import Chunk, ContentBlock

    case = query_case
    submit, _ = submit_upgrade
    source = 'The S-E-DPDCH frame structure is the same as the E-DPDCH frame structure.'
    question = 'Which frame structure is the same as the S-E-DPDCH frame structure?'
    if scenario == 'missing_operation':
        source, question = 'Restart the service when the current batch is stuck.', 'How do I create a batch from a folder?'
    elif scenario == 'missing_version':
        source, question = 'Web GUI 8.1 FP5 supports DASH 3.1.1.', 'Does Web GUI 8.1 FP7 support DASH 3.1.2.1?'
    with case.database.transaction() as db:
        chunk = db.get(Chunk, case.evidence_id[1:])
        span = chunk.source_spans[0]
        db.get(ContentBlock, span['block_id']).text = source
        chunk.text = chunk.retrieval_text = source
        chunk.source_spans = [{**span, 'end': len(source)}]
    fixed = {'status': 'answered', 'claims': [{'text': source, 'citations': [case.evidence_id]}]}
    invalid = {'status': 'answered', 'claims': [{'text': source, 'citations': ['unselected']}]}
    refusal = {'status': 'refused', 'claims': [], 'missing': ['The requested information is unavailable.']}
    case.responses['agent_decision'] = [action('search_text', {'query': question}), action('answer')]
    initial = fixed if scenario == 'verification_format' else invalid
    recovery = {
        'still_invalid': invalid, 'missing_operation': refusal, 'missing_version': refusal,
        'repair_service': ModelError('provider_unavailable'),
    }.get(scenario, fixed)
    if scenario in {'missing_operation', 'missing_version'}:
        initial = refusal
    case.responses['answer'] = case.responses['answer_structure'] = initial
    case.responses['answer_repair'] = recovery
    case.responses['verification'] = 'not JSON' if scenario == 'verification_format' else support_verdict(True)
    if scenario == 'reverify_budget':
        case.responses['verification'] = ModelError('model_call_budget_exceeded')
    if scenario == 'stream':
        monkeypatch.setattr(Provider, 'stream_chat', lambda *args: iter([SimpleNamespace(text='Unverified draft [bogus]')]))
    overrides = {'agent_config': {'max_model_calls': 4}} if scenario == 'repair_budget' else {}
    submit(question, {'verify': True}, stream_answer=scenario == 'stream', **overrides)
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    run = snapshot.run
    assert len(snapshot.turns) == 1
    purposes = [purpose for purpose, _ in case.calls]
    if scenario in {'repaired', 'stream', 'still_invalid'}:
        repair = next(json.loads(messages[-1]['content']) for purpose, messages in case.calls if purpose == 'answer_repair')
        assert repair['issues']['initial_parse']['item_errors'] == [{'index': 0, 'code': 'invalid_citation'}]
        assert repair['issues']['allowed_citations'] == [case.evidence_id]
        assert source in repair['context']
        assert run.verification['answer_parse']['item_errors'] == [{'index': 0, 'code': 'invalid_citation'}]
    if scenario in {'repaired', 'stream'}:
        assert purposes[-2:] == ['answer_repair', 'verification']
        assert run.verification['repair_parse']['item_errors'] == []
        assert run.status == 'answered' and run.citations == [case.evidence_id]
        assert 'Unverified draft' not in run.answer
        if scenario == 'stream':
            assert any(event.kind == 'draft_delta' for event in snapshot.events)
    else:
        categories = {
            'still_invalid': 'citation_format', 'verification_format': 'format',
            'missing_operation': 'core_evidence', 'missing_version': 'core_evidence',
            'repair_service': 'service', 'repair_budget': 'budget', 'reverify_budget': 'budget',
        }
        assert run.status == 'refused' and run.citations == []
        assert run.verification['refusal_category'] == categories[scenario]
        assert not run.verification['final_claims']
        if scenario == 'reverify_budget':
            assert run.verification['error'] == run.stop_reason == 'model_call_budget_exceeded'
            assert run.verification['repair_parse']['item_errors'] == []
            assert run.verification['answer_parse']['item_errors'][0]['code'] == 'invalid_citation'
        if scenario == 'still_invalid':
            assert run.verification['repair_parse']['item_errors'] == [{'index': 0, 'code': 'invalid_citation'}]


def test_upgrade_coverage_observe_preserves_selection_and_reconstructs_quotes(
        query_case, submit_upgrade, comparison_sources):
    from workbench.storage.schema import ContentBlock

    case = query_case
    submit, _ = submit_upgrade
    question = 'Compare PUMP-A E17 reset conditions in V2.0 and V2.1'
    selections = {}
    for strategy in ['off', 'observe']:
        case.responses['agent_decision'] = [action('search_text', {'query': question}), action('answer')]
        submit(question, {'context_tokens': 1000}, evidence_feedback=strategy, request_key='observe-' + strategy)
        run_query(case.database, case.settings, case.run_id)
        snapshot = case.snapshot()
        selections[strategy] = snapshot.run.context_bundle['evidence_ids']
        events = [e.payload for e in snapshot.events if e.kind == 'evidence_coverage']
        assert len([e for e in snapshot.events if e.kind == 'tool_started']) == 1
        assert len(events) == int(strategy == 'observe')
        if events:
            assert events[0]['extra_model_calls'] == 0
            assert [side['status'] for side in events[0]['sides']] == ['selected', 'selected']
            with case.database.transaction() as db:
                for side in events[0]['sides']:
                    span = side['span']
                    source = db.get(ContentBlock, span['block_id'])
                    assert source.text[span['start']:span['end']] == side['quote']
                    assert side['quote'] in snapshot.run.context_bundle['sent_text']
    assert selections['off'] == selections['observe']


def test_upgrade_coverage_observe_history_defaults_and_idempotency(query_case, submit_upgrade):
    case = query_case
    submit, client = submit_upgrade
    body = submit()
    rid = case.run_id
    with case.database.transaction() as db:
        run = db.get(QueryRun, rid)
        run.config = {k: v for k, v in run.config.items() if k != 'evidence_feedback'}
    same = client.post('/api/runs', json={**body, 'evidence_feedback': 'off'})
    assert same.status_code == 202 and same.json()['run_id'] == rid and same.json()['duplicate']
    assert client.post('/api/runs', json={**body, 'evidence_feedback': 'observe'}).status_code == 409
    case.responses['agent_decision'] = [action('search_text', {'query': 'Read'}), action('answer')]
    run_query(case.database, case.settings, rid)
    snapshot = case.snapshot()
    assert snapshot.run.status == 'answered'
    assert not any(event.kind == 'evidence_coverage' for event in snapshot.events)


def test_upgrade_coverage_observe_unresolved_semantics_stay_unknown(query_case, submit_upgrade, comparison_sources):
    case = query_case
    submit, _ = submit_upgrade
    question = 'Compare PUMP-A E17 implications in V2.0 and V2.1'
    case.responses['agent_decision'] = [action('search_text', {'query': question}), action('answer')]
    submit(question, evidence_feedback='observe', agent_config={'max_model_calls': 3})
    run_query(case.database, case.settings, case.run_id)
    event = next(e.payload for e in case.snapshot().events if e.kind == 'evidence_coverage')
    assert event['extra_model_calls'] == 0
    assert {side['status'] for side in event['sides']} == {'unknown'}
    assert all(side['evidence_id'] is None for side in event['sides'])


@pytest.mark.parametrize('scenario,expected_searches,route', [
    ('complete', 1, 'covered'),
    ('candidate', 1, 'reselected'),
    ('missing', 2, 'supplemented'),
    ('empty_result', 2, 'supplemented'),
    ('duplicate', 2, 'repeated_query'),
    ('unknown', 1, 'unknown'),
    ('budget', 1, 'search_round_limit'),
    ('revoked', 1, None),
])
def test_upgrade_bounded_feedback(query_case, submit_upgrade, comparison_sources, monkeypatch,
                                  scenario, expected_searches, route):
    from workbench.agent.context import QueryContext
    from workbench.agent.runtime import load_spec

    case = query_case
    submit, _ = submit_upgrade
    question = 'Compare PUMP-A E17 reset conditions in V2.0 and V2.1'
    old_only = 'PUMP-A V2.0 E17 reset conditions'
    first = {
        'complete': question, 'candidate': question + ' include distractor',
    }.get(scenario, old_only)
    if scenario == 'unknown':
        question = question.replace('reset conditions', 'implications')
    if scenario in {'empty_result', 'duplicate'}:
        case.suppress_comparison_side = 'new'
    case.responses['agent_decision'] = [action('search_text', {'query': first}), action('answer')]
    if scenario == 'duplicate':
        case.responses['agent_decision'][1] = action('search_text', {'query': 'PUMP-A V2.1 E17 reset conditions'})
    if scenario == 'revoked':
        coverage = QueryContext.coverage

        def revoke_after_coverage(self, state, strategy):
            result = coverage(self, state, strategy)
            with case.database.transaction() as db:
                db.get(KnowledgeBase, case.ids['kb']).permission_epoch += 1
            return result

        monkeypatch.setattr(QueryContext, 'coverage', revoke_after_coverage)
    extras = {'agent_config': {'max_search_rounds': 1}} if scenario == 'budget' else {}
    submit(question, {'context_tokens': 440, 'parent_context': False}, evidence_feedback='bounded', **extras)

    def answer(messages):
        context = json.loads(messages[-1]['content'])['context']
        claims = [{'text': text.split('. ')[0] + '.', 'citations': [eid]}
                  for eid, _, text in comparison_sources.values() if f'[{eid}]' in context]
        return {'status': 'answered' if len(claims) == 2 else 'partial', 'claims': claims,
                'missing': [] if len(claims) == 2 else ['Comparison side missing.']}

    case.responses['answer'] = answer
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    started = [e.payload for e in snapshot.events if e.kind == 'tool_started']
    decisions = [e.payload for e in snapshot.events if e.kind == 'evidence_feedback']
    assert len(started) == len(case.searches) == expected_searches
    if scenario == 'revoked':
        assert snapshot.run.status == 'scope_invalid' and not snapshot.run.citations
        return
    (record,) = decisions
    assert record['route'] == route
    assert record['deadline'] == load_spec(case.database, case.run_id).deadline
    for side in record['sides']:
        if side['status'] == 'selected':
            assert side['quote'] in snapshot.run.context_bundle['sent_text']
    if scenario in {'complete', 'candidate', 'missing'}:
        assert [side['status'] for side in record['sides']] == ['selected', 'selected']
        assert snapshot.run.status == 'answered'
    else:
        assert snapshot.run.status in {'partial', 'no_evidence'}


@pytest.mark.parametrize('boundary', ['before_send', 'outcome_unknown', 'after_receipt', 'before_save'])
def test_upgrade_feedback_resume(query_case, submit_upgrade, comparison_sources, monkeypatch, boundary):
    from contextlib import nullcontext
    from langgraph.checkpoint.memory import InMemorySaver

    checkpoint = InMemorySaver()
    assert_feedback_recovery(query_case, submit_upgrade, comparison_sources, monkeypatch, boundary,
                             lambda: nullcontext(checkpoint))


def assert_feedback_recovery(query_case, submit_upgrade, comparison_sources, monkeypatch, boundary,
                             checkpoint_factory):
    from datetime import timedelta
    from workbench.agent import retrieval, workflow
    from workbench.agent.runtime import load_spec
    from workbench.storage.schema import utcnow

    class WorkerInterrupted(BaseException):
        pass

    case = query_case
    submit, _ = submit_upgrade
    question = 'Compare PUMP-A E17 reset conditions in V2.0 and V2.1'
    old_query = 'PUMP-A V2.0 E17 reset conditions'
    case.responses['agent_decision'] = [action('search_text', {'query': old_query}), action('answer')]
    submit(question, {'context_tokens': 440, 'parent_context': False, 'verify': True}, evidence_feedback='bounded')

    def answer(messages):
        context = json.loads(messages[-1]['content'])['context']
        claims = [{'text': text.split('. ')[0] + '.', 'citations': [eid]}
                  for eid, _, text in comparison_sources.values() if f'[{eid}]' in context]
        return {'status': 'answered' if len(claims) == 2 else 'partial', 'claims': claims,
                'missing': [] if len(claims) == 2 else ['Missing comparison side.']}

    case.responses['answer'] = answer
    case.responses['verification'] = support_verdict(True)
    previous_execute = retrieval.execute_tool
    previous_save = workflow.save_result
    previous_hook = case.search_hook
    interrupted = False

    def execute(context, tool, **kwargs):
        nonlocal interrupted
        if not isinstance(tool, dict) or 'V2.1' not in tool.get('query', '') or interrupted:
            return previous_execute(context, tool, **kwargs)
        if boundary == 'before_send':
            interrupted = True
            raise WorkerInterrupted()
        result = previous_execute(context, tool, **kwargs)
        if boundary == 'after_receipt':
            interrupted = True
            raise WorkerInterrupted()
        return result

    def search_hook():
        nonlocal interrupted
        if boundary == 'outcome_unknown' and len(case.searches) == 2 and not interrupted:
            interrupted = True
            raise WorkerInterrupted()

    def save(runtime, state):
        nonlocal interrupted
        if boundary == 'before_save' and not interrupted:
            interrupted = True
            raise WorkerInterrupted()
        return previous_save(runtime, state)

    monkeypatch.setattr(retrieval, 'execute_tool', execute)
    monkeypatch.setattr(workflow, 'save_result', save)
    case.search_hook = search_hook
    config = {'configurable': {'thread_id': case.run_id}}
    with checkpoint_factory() as checkpoint:
        with pytest.raises(WorkerInterrupted):
            run_query(case.database, case.settings, case.run_id, checkpoint)
        interrupted_checkpoint = checkpoint.get_tuple(config).checkpoint
        cursor = [key for key in interrupted_checkpoint['channel_values'] if key.startswith('branch:to:')]
        assert cursor == ['branch:to:save' if boundary == 'before_save' else 'branch:to:bounded_feedback']
    snapshot = case.snapshot()
    deadline = load_spec(case.database, case.run_id).deadline
    old_token = snapshot.run.lease_token

    def operation_events(snapshot, kind):
        return [e.payload for e in snapshot.events if e.kind == kind and e.payload.get('operation_id')]

    assert snapshot.run.status == 'running' and not snapshot.turns
    assert len(operation_events(snapshot, 'tool_started')) == int(boundary != 'before_send')
    assert len(operation_events(snapshot, 'tool_result')) == int(boundary in {'after_receipt', 'before_save'})
    assert sum(p == 'answer' for p, _ in case.calls) == int(boundary == 'before_save')
    assert not any(e.kind == 'final' for e in snapshot.events)
    assert len([e for e in snapshot.events if e.kind == 'feedback_search_intent']) == 1
    with case.database.transaction() as db:
        db.get(QueryRun, case.run_id).lease_expires_at = utcnow() - timedelta(seconds=1)
    case.search_hook = previous_hook
    with checkpoint_factory() as reopened:
        assert reopened.get_tuple(config).checkpoint['id'] == interrupted_checkpoint['id']
        run_query(case.database, case.settings, case.run_id, reopened)
        assert not any(k.startswith('branch:to:') for k in reopened.get_tuple(config).checkpoint['channel_values'])
    snapshot = case.snapshot()
    assert len(snapshot.turns) == 1
    final, = [e.payload for e in snapshot.events if e.kind == 'final']
    assert final['citations'] == snapshot.run.citations
    expected = {'old'} if boundary == 'outcome_unknown' else {'old', 'new'}
    assert set(snapshot.run.citations) == {comparison_sources[side][0] for side in expected}
    assert snapshot.run.status == ('partial' if boundary == 'outcome_unknown' else 'answered')
    assert len(operation_events(snapshot, 'tool_result')) == int(boundary != 'outcome_unknown')
    assert [p for p, _ in case.calls].count('answer') == 1
    assert [p for p, _ in case.calls].count('verification') == 1
    assert load_spec(case.database, case.run_id).deadline == deadline
    assert len(case.searches) == 2
    started = [e.payload for e in snapshot.events if e.kind == 'tool_started' and e.payload.get('operation_id')]
    assert len(started) == 1
    intent = next(e.payload for e in snapshot.events if e.kind == 'feedback_search_intent')
    assert intent['operation_id'] == started[0]['operation_id']
    report = [e.payload for e in snapshot.events if e.kind == 'evidence_feedback'][-1]
    if boundary == 'outcome_unknown':
        assert report['tool_stop_reason'] == 'feedback_outcome_unknown'
        assert report['sides'][1]['status'] == 'missing'
    else:
        assert report['sides'][1]['status'] == 'selected'
    from workbench.agent.runs import require_run
    from workbench.domain.scope import ScopeError
    with case.database.transaction() as db, pytest.raises(ScopeError, match='lease_lost'):
        require_run(db, case.run_id, old_token)


@pytest.mark.parametrize('correction', ['Correction: the version is V2.1.', 'Actually, use V2.1.'])
def test_upgrade_long_history_uses_latest_authorized_user_constraints(
        query_case, submit_upgrade, comparison_sources, monkeypatch, correction):
    import httpx
    from workbench.domain.budgets import purpose_limits
    from workbench.domain.contracts import QueryScope
    from workbench.models.request_budget import measure_request
    from workbench.storage.schema import Conversation, Turn, uid

    case = query_case
    submit, _ = submit_upgrade
    ids = case.ids
    evidence_id, _, latest = comparison_sources['new']
    case.answer = {'status': 'answered', 'claims': [{'text': latest, 'citations': [evidence_id]}]}
    questions = [
        'My model is PUMP-A, fault code E17, and version V2.0.',
        correction,
        'We can continue the investigation.',
        'The command was run yesterday.',
        'I can recheck procedure on the console.',
        'Please remember the observed results.',
        'SECRET-MODEL E999 V9.9 from withdrawn history.',
        'I am ready to try again.',
    ]
    with case.database.transaction() as db:
        db.get(Conversation, ids['conversation']).next_position = len(questions) + 1
        for position, question in enumerate(questions, 1):
            scope = QueryScope(user_id=ids['alice'], revisions={ids['kb']: ids['r1']},
                               permission_epochs={ids['kb']: 99 if position == 7 else 0})
            rid = uid()
            db.add(QueryRun(id=rid, conversation_id=ids['conversation'], user_id=ids['alice'],
                            request_key=rid, scope=scope.model_dump(), config={}, question=question,
                            answer='History is reference only. ' + ('|cell|値|' * 300),
                            status='answered'))
            db.flush()
            db.add(Turn(conversation_id=ids['conversation'], position=position, run_id=rid))

    actual_requests = []
    real_client = httpx.Client

    def respond(request):
        body = json.loads(request.content)
        data = json.loads(body['messages'][-1]['content'])
        if 'ledger' in data:
            history = data['conversation_for_reference_only']
            constraints = next((entry['user_constraints'] for entry in history if 'user_constraints' in entry), {})
            expected = {'product': {'value': 'PUMP-A', 'turn': 1}, 'fault_code': {'value': 'E17', 'turn': 1},
                        'business_version': {'value': 'V2.1', 'turn': 2}}
            assert constraints == expected
            assert 'SECRET-MODEL' not in request.content.decode() and 'V2.0' not in request.content.decode()
            limits = purpose_limits({'profile': 'standard'}, 'agent_decision')
            measured = measure_request(body, limits)
            assert measured['wire_bytes'] == len(request.content) and measured['allowed']
            assert measured['proxy_input_tokens'] > 0 and 'not_generator_tokens' in measured['proxy_method']
            actual_requests.append((measured['wire_bytes'], measured['proxy_input_tokens']))
            result = (action('answer') if data['ledger']['evidence_ids'] else
                      action('search_text', {'query': 'PUMP-A E17 V2.1 reset procedure'}))
        else:
            result = case.answer
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(result)}}]})

    submit('How do I clear it now?', {'profile': 'standard', 'budget_policy': 'usability-v1'},
           conversation_id=ids['conversation'])
    monkeypatch.setattr(Provider, 'chat', PROVIDER_CHAT)
    monkeypatch.setattr(httpx, 'Client', lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    assert len(actual_requests) == 2
    print(f'long-history (wire bytes, proxy input tokens)={actual_requests}; provider billing unavailable')
    assert case.searches == [('PUMP-A E17 V2.1 reset procedure', 'bm25', 1)]
    assert snapshot.run.status == 'answered' and len(snapshot.turns) == 1
    assert snapshot.run.citations == [evidence_id] and latest in snapshot.run.answer


@pytest.mark.parametrize('verify,unsupported', [(False, True), (True, True), (True, False), (False, False)])
def test_upgrade_bounded_feedback_publishes_only_grounded_side(
        query_case, submit_upgrade, comparison_sources, verify, unsupported):
    case = query_case
    case.suppress_comparison_side = 'new'
    old_id, _, text = comparison_sources['old']
    old_query = 'PUMP-A V2.0 E17 reset conditions'
    case.responses['agent_decision'] = [action('search_text', {'query': old_query}), action('answer')]
    claim = 'V2.1 adds a mandatory 60 second observation compared with V2.0.' if unsupported else text.split('. ')[0]+'.'
    case.responses['answer'] = {'status': 'answered', 'claims': [{'text': claim, 'citations': [old_id]}]}
    case.responses['verification'] = support_verdict(True)
    submit_upgrade[0]('Compare PUMP-A E17 reset conditions in V2.0 and V2.1',
                      {'verify': verify, 'parent_context': False}, evidence_feedback='bounded')
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    assert len(snapshot.turns) == 1
    assert snapshot.run.status == ('refused' if unsupported else 'partial')
    assert snapshot.run.citations == ([] if unsupported else [old_id])
    assert ('60 second' in snapshot.run.answer) is False
    assert snapshot.run.verification['comparison_binding']['covered_versions'] == ([] if unsupported else ['V2.0'])


@pytest.mark.parametrize('scenario', ['translated', 'mixed', 'unverified', 'wrong_quote',
                                      'unnamed', 'implicit_comparison', 'wrong_duration',
                                      'wrong_unit', 'wrong_object', 'negated', 'only_version'])
def test_upgrade_bounded_feedback_binds_translated_claim_to_verified_source(
        query_case, submit_upgrade, comparison_sources, scenario):
    from workbench.agent.claim_review import claim_hash
    from workbench.tests.v3_fixtures import supported_payload

    case = query_case
    case.suppress_comparison_side = 'new'
    old_id, _, old_text = comparison_sources['old']
    source = old_text.split('. ')[0] + '.'
    translation = 'PUMP-A V2.0 的 E17 复位需要按住 20 秒。'
    other = 'PUMP-A V2.1 的 E17 复位新增了 60 秒观察期。'
    texts = {'mixed': [other, translation], 'unnamed': [translation.replace(' V2.0', '')],
             'implicit_comparison': [translation[:-1] + '，比另一版更快。'],
             'wrong_duration': [translation.replace('20', '60')],
             'wrong_unit': [translation.replace('20 秒', '20 分钟')],
             'wrong_object': [translation.replace('PUMP-A', 'PUMP-B')],
             'negated': [translation.replace('需要', '不需要')],
             'only_version': ['V2.0 is the only version requiring a 20 second hold for a PUMP-A E17 reset.'],
             }.get(scenario, [translation])
    case.responses['agent_decision'] = [action('search_text', {'query': 'PUMP-A V2.0 E17 reset conditions'}),
                                        action('answer')]
    case.responses['answer'] = {'status': 'answered', 'claims': [
        {'text': text, 'citations': [old_id]} for text in texts]}

    def review(messages):
        payload = supported_payload(json.loads(messages[-1]['content']), True)
        for claim in payload['claims']:
            claim['anchors'] = [{'evidence_id': old_id,
                                 'quote': 'Old manual details.' if scenario == 'wrong_quote' else source}]
        return payload

    case.responses['verification'] = review
    submit_upgrade[0]('Compare PUMP-A E17 reset conditions in V2.0 and V2.1',
                      {'verify': scenario != 'unverified', 'parent_context': False}, evidence_feedback='bounded')
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    verdict = snapshot.run.verification
    expected = [{'text': translation, 'citations': [old_id]}] if scenario in {'translated', 'mixed'} else []
    assert len(snapshot.turns) == 1
    assert verdict['final_claims'] == expected
    assert verdict['decision']['claims'] == expected
    assert snapshot.run.status == ('partial' if expected else 'refused')
    assert snapshot.run.citations == ([old_id] if expected else [])
    assert verdict['comparison_binding']['covered_versions'] == (['V2.0'] if expected else [])
    reviews = verdict.get('final_claim_reviews', [])
    assert [row['claim_hash'] for row in reviews] == [claim_hash(c) for c in expected]
    if expected:
        assert reviews[0]['final_index'] == 0
        assert reviews[0]['source_indexes'] == [texts.index(translation)]
        assert reviews[0]['anchor_matches'][0]['quote'] == source
        assert reviews[0]['anchor_matches'][0]['spans']
