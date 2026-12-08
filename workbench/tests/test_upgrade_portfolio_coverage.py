"""Public submission replays for attribute-specific comparison and final publication."""

import json

import pytest

from workbench.agent.workflow import run_query
from workbench.storage.schema import Chunk, ContentBlock, RevisionChunk, uid
from workbench.tests.test_upgrade_workflow import (
    action, comparison_sources, media_platform, query_case, submit_upgrade,
)
from workbench.tests.v3_fixtures import supported_payload


QUESTION = 'Compare PUMP-A E17 reset conditions in V2.0 and V2.1'


def replace_source(case, eid, text, leaf=None):
    with case.database.transaction() as db:
        chunk = db.get(Chunk, eid[1:])
        block = db.get(ContentBlock, chunk.source_spans[0]['block_id'])
        block.text = text
        chunk.text = chunk.retrieval_text = leaf or text
        chunk.source_spans = [{'block_id': block.id, 'start': 0, 'end': len(chunk.text)}]
        if leaf:
            parent_id = uid()
            db.add(Chunk(id=parent_id, document_version_id=chunk.document_version_id,
                         content_revision_id=chunk.content_revision_id, ordinal=50, role='parent',
                         text=text, retrieval_text=text,
                         source_spans=[{'block_id': block.id, 'start': 0, 'end': len(text)}]))
            db.flush()
            chunk.parent_id = parent_id
            db.add(RevisionChunk(revision_id=case.ids['r1'], chunk_id=parent_id))
            return 'E' + parent_id


def submit_case(case, submit_upgrade, question, claims, *, first=QUESTION, plan=None,
                verify=False, missing=None, anchors=None, **config):
    first_action = action('search_text', {'query': first}, plan['tasks'][0]['task_id'], plan=plan) if plan else action('search_text', {'query': first})
    case.responses['agent_decision'] = [first_action, action('answer')]
    case.responses['answer'] = {'status': 'partial' if missing else 'answered',
                                'claims': claims, 'missing': missing or []}
    if verify:
        def review(messages):
            verdict = supported_payload(json.loads(messages[-1]['content']), True)
            for reviewed in verdict['claims']:
                reviewed['anchors'] = anchors[reviewed['index']]
            return verdict
        case.responses['verification'] = review
    submit_upgrade[0](question, {'verify': verify, 'parent_context': False,
                                 'context_tokens': 1200, **config}, evidence_feedback='bounded')
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    record = next(e.payload for e in snapshot.events if e.kind == 'evidence_feedback')
    assert len(case.searches) == sum(e.kind == 'tool_started' for e in snapshot.events)
    return snapshot.run, record


@pytest.mark.parametrize('verify', [False, True])
@pytest.mark.parametrize('swapped', [True, False])
def test_upgrade_bounded_feedback_source_local_durations(
        query_case, submit_upgrade, comparison_sources, verify, swapped):
    sources = [comparison_sources[k] for k in ('old', 'new')]
    anchors = [{'quote': text.split('. ')[0] + '.', 'evidence_id': eid} for eid, _, text in sources]
    text = ' '.join(a['quote'] for a in anchors)
    if swapped:
        text = text.replace('20 second hold', 'XX').replace('60 second observation', '20 second hold').replace('XX', '60 second observation')
    claim = {'text': text, 'citations': [s[0] for s in sources]}
    run, record = submit_case(query_case, submit_upgrade, QUESTION, [claim], verify=verify, anchors=[anchors])
    assert len(query_case.searches) == 1
    assert record['route'] == 'covered'
    assert run.status == ('refused' if swapped else 'answered')
    assert set(run.citations) == (set() if swapped else {s[0] for s in sources})
    assert (text in run.answer) is (not swapped)


@pytest.mark.parametrize('keep_condition', [True, False])
def test_upgrade_bounded_feedback_full_service_mode_clause(
        query_case, submit_upgrade, comparison_sources, keep_condition):
    old_id = comparison_sources['old'][0]
    base = 'PUMP-A V2.0 E17 reset requires a 20 second hold'
    full = base + ', but only in service mode.'
    replace_source(query_case, old_id, full + ' In normal mode release immediately.')
    query_case.suppress_comparison_side = 'new'
    run, record = submit_case(query_case, submit_upgrade, QUESTION, [
        {'text': full if keep_condition else base + '.', 'citations': [old_id]}], first='V2.0')
    assert len(query_case.searches) == 2
    side = record['sides'][0]
    assert side['quote'] == full
    assert side['source_version']['document_version_id'] == query_case.ids['v1']
    with query_case.database.transaction() as db:
        span = side['span']
        assert db.get(ContentBlock, span['block_id']).text[span['start']:span['end']] == full
    assert run.status == 'partial' and run.citations == [old_id]
    assert full in run.answer


def test_upgrade_bounded_feedback_missing_text_cannot_publish_new_side(
        query_case, submit_upgrade, comparison_sources):
    query_case.suppress_comparison_side = 'new'
    old_id, _, text = comparison_sources['old']
    claim = {'text': text.split('. ')[0] + '.', 'citations': [old_id]}
    run, record = submit_case(query_case, submit_upgrade, QUESTION, [claim], first='V2.0',
                              missing=['V2.1 requires a mandatory 90 second hold. Reason unavailable.'])
    assert len(query_case.searches) == 2
    assert run.status == 'partial' and run.citations == [old_id]
    assert '90 second' not in run.answer and 'V2.1' in run.answer and claim['text'] in run.answer
    assert record['supplemental_evidence_ids'] == []


def test_upgrade_bounded_feedback_seconds_do_not_answer_torque(
        query_case, submit_upgrade, comparison_sources):
    old_id, _, text = comparison_sources['old']
    run, record = submit_case(query_case, submit_upgrade,
                              'Compare the torque required to reset PUMP-A E17 in V2.0 and V2.1.',
                              [{'text': text.split('. ')[0] + '.', 'citations': [old_id]}])
    assert {s['attribute'] for s in record['sides']} == {'torque'}
    assert record['route'] == 'unknown' and len(query_case.searches) == 1
    assert run.status == 'refused' and run.citations == [] and '20 second' not in run.answer


def test_upgrade_selection_ablation_leaf_and_post_release_are_different_conditions(
        query_case, submit_upgrade, comparison_sources):
    old_id, new_id = [comparison_sources[k][0] for k in ('old', 'new')]
    leaf = 'PUMP-A V2.1 E17 reset requires a 20 second hold.'
    extra = 'PUMP-A V2.1 E17 reset requires a 60 second observation after release.'
    parent = replace_source(query_case, new_id, leaf + ' ' + extra, leaf=leaf)
    run, record = submit_case(query_case, submit_upgrade, QUESTION + ', including any required post-release observation.',
                              [{'text': extra, 'citations': [parent]}],
                              parent_context=True, selection_strategy='task_path_coverage',
                              context_budget_unit='utf8_bytes')
    assert set(run.context_bundle['evidence_ids']) == {old_id, parent}
    assert record['sides'][1]['quote'] == extra
    assert len(query_case.searches) == 1
    assert run.status == 'partial' and run.citations == [parent]


@pytest.mark.parametrize('first', ['V2.0', 'V2.0 V2.1'])
def test_upgrade_bounded_feedback_archives_retention_tasks(
        query_case, submit_upgrade, comparison_sources, first):
    ids = [comparison_sources[k][0] for k in ('old', 'new')]
    texts = ['Copper archive retention period is 30 days.', 'Silver archive retention period is 90 days.']
    tasks = []
    for label, eid, text in zip(('Copper', 'Silver'), ids, texts):
        replace_source(query_case, eid, text)
        tasks.append({'task_id': label.lower(), 'question_template': f'Look up {label}',
                      'bound_entities': [label], 'required_attributes': ['archive retention period']})
    # Route the fixture's second search by the business object, independently of version or fault code.
    from workbench.retrieval.lance import LanceStore
    original_search = LanceStore.search
    from unittest.mock import patch
    def archive_search(store, scope, query, config, vector, round):
        hits = original_search(store, scope, 'V2.1' if query.startswith('Silver') else query, config, vector, round)
        query_case.searches[-1] = (query, config.mode, round)
        return hits
    claims = [{'text': text, 'citations': [eid]} for eid, text in zip(ids, texts)]
    with patch.object(LanceStore, 'search', archive_search):
        run, record = submit_case(query_case, submit_upgrade, 'Compare archive retention periods for Copper and Silver.',
                                  claims, plan={'tasks': tasks}, first=first)
    assert record['route'] == ('supplemented' if first == 'V2.0' else 'covered')
    assert len(query_case.searches) == (2 if first == 'V2.0' else 1)
    assert run.status == 'answered' and set(run.citations) == set(ids)
    for side, text, label in zip(record['sides'], texts, ('Copper', 'Silver')):
        assert side['status'] == 'selected' and side['object'] == label and side['quote'] == text
    if first == 'V2.0':
        assert query_case.searches[-1][0] == 'Silver archive retention period'
        assert record['initial_candidate_ids'] == [ids[0]] and record['supplemental_evidence_ids'] == [ids[1]]


def test_upgrade_bounded_feedback_direct_qualitative_comparison(
        query_case, submit_upgrade, comparison_sources):
    eid = comparison_sources['old'][0]
    text = 'Raven (standard mode), especially in daylight, demonstrates higher readability than Wren.'
    replace_source(query_case, eid, text)
    run, record = submit_case(query_case, submit_upgrade,
                              'Which of Raven or Wren demonstrates higher readability?',
                              [{'text': text, 'citations': [eid]}], first='V2.0')
    assert run.status == 'answered' and run.citations == [eid] and text in run.answer
    assert record['route'] == 'covered' and len(query_case.searches) == 1
    assert [s['object'] for s in record['sides']] == ['Raven', 'Wren']


def test_upgrade_bounded_feedback_frozen_receipt_necessity(
        query_case, submit_upgrade, comparison_sources, monkeypatch):
    """Hold initial inputs and proposed claims fixed, withhold only the receipt."""
    from workbench.agent.retrieval import QueryRetrieval

    case = query_case
    ids = [comparison_sources[k][0] for k in ('old', 'new')]
    claims = [{'text': text.split('. ')[0] + '.', 'citations': [eid]}
              for eid, _, text in comparison_sources.values()]
    rows = []
    for receipt in ('withheld', 'available'):
        case.responses['agent_decision'] = [action('search_text', {'query': 'V2.0'}), action('answer')]
        case.responses['answer'] = {'status': 'answered', 'claims': claims}
        submit_upgrade[0](QUESTION, {'context_tokens': 1200, 'parent_context': False},
                          request_key=receipt, evidence_feedback='bounded')
        with monkeypatch.context() as boundary:
            if receipt == 'withheld':
                boundary.setattr(QueryRetrieval, 'feedback_search', lambda self, state, side: (None, 'receipt_withheld'))
            run_query(case.database, case.settings, case.run_id)
        snapshot = case.snapshot()
        record = next(e.payload for e in snapshot.events if e.kind == 'evidence_feedback')
        verdict = snapshot.run.verification
        rows.append({'receipt': receipt, 'run_id': case.run_id, 'record': record,
                     'submitted_claims': claims, 'final_claims': verdict['final_claims'],
                     'answer': snapshot.run.answer, 'citations': snapshot.run.citations,
                     'status': snapshot.run.status, 'sent_text': snapshot.run.context_bundle['sent_text'],
                     'searches': sum(e.kind == 'tool_started' for e in snapshot.events)})
    absent, present = rows
    for row in rows:
        assert row['record']['initial_evidence_ids'] == row['record']['initial_candidate_ids'] == ids[:1]
    assert absent['record']['initial_sides'] == present['record']['initial_sides']
    assert absent['searches'] == 1 and present['searches'] == 2
    assert absent['final_claims'] == claims[:1] and present['final_claims'] == claims
    assert absent['status'] == 'partial' and present['status'] == 'answered'
    assert absent['record']['supplemental_evidence_ids'] == []
    assert present['record']['supplemental_evidence_ids'] == ids[1:]
    assert claims[1]['text'] in present['sent_text'] and claims[1]['text'] not in absent['sent_text']
    print('FROZEN_RECEIPT_REPLAY=' + json.dumps(rows, ensure_ascii=False))


@pytest.mark.parametrize('misassigned', [False, True])
def test_upgrade_bounded_feedback_two_offsets_one_chunk(query_case, submit_upgrade, comparison_sources, misassigned):
    eid = comparison_sources['old'][0]
    other_id = comparison_sources['new'][0]
    old = 'PUMP-A V2.0 E17 reset torque is 7 N·m.'
    new = 'PUMP-A V2.1 E17 reset torque is 9 N·m.'
    replace_source(query_case, eid, old + ' ' + new)
    replace_source(query_case, other_id, 'A torque reference is also available.')
    proposed = new.replace('9', '7') if misassigned else new
    run, record = submit_case(query_case, submit_upgrade, 'Compare PUMP-A E17 reset torque in V2.0 and V2.1.',
                              [{'text': text, 'citations': [eid]} for text in (old, proposed)])
    assert len(query_case.searches) == 1 and record['route'] == 'covered'
    assert [s['span']['start'] for s in record['sides']] == [0, len(old) + 1]
    assert [s['evidence_id'] for s in record['sides']] == [eid, eid]
    assert run.status == ('partial' if misassigned else 'answered') and run.citations == [eid]
    assert old in run.answer and (proposed in run.answer) is (not misassigned)


def test_upgrade_coverage_observe_other_subjects_torque(query_case, submit_upgrade, comparison_sources):
    eid = comparison_sources['old'][0]
    text = 'PUMP-A V2.0 E17 reset torque is undocumented, but the spare bolt takes 7 N·m.'
    replace_source(query_case, eid, text)
    run, record = submit_case(query_case, submit_upgrade, 'Compare PUMP-A E17 reset torque in V2.0 and V2.1.',
                              [{'text': text, 'citations': [eid]}])
    assert all(s['status'] == 'unknown' for s in record['sides'])
    assert run.status == 'refused' and run.citations == [] and '7 N·m' not in run.answer


@pytest.mark.parametrize('strategy', ['legacy', 'task_path_coverage'])
def test_upgrade_selection_ablation_parent_needs_additional_requested_fact(query_case, submit_upgrade, comparison_sources, strategy):
    new_id = comparison_sources['new'][0]
    leaf = 'PUMP-A V2.1 E17 reset requires a 60 second observation.'
    parent = replace_source(query_case, new_id, leaf + ' Unrelated background.', leaf=leaf)
    run, record = submit_case(query_case, submit_upgrade, QUESTION,
                              [{'text': leaf, 'citations': [new_id]}], parent_context=True, selection_strategy=strategy)
    assert parent not in run.context_bundle['evidence_ids'] and new_id in run.context_bundle['evidence_ids']
    assert record['sides'][1]['quote'] == leaf and run.status == 'partial'


def test_upgrade_bounded_feedback_stream_uses_same_publication_rule(query_case, submit_upgrade, comparison_sources, monkeypatch):
    from types import SimpleNamespace
    from workbench.models.providers import Provider
    case = query_case
    wrong = 'PUMP-A V2.1 E17 reset requires a 90 second hold.'
    old_id, _, text = comparison_sources['old']
    correct = text.split('. ')[0] + '.'
    case.responses['agent_decision'] = [action('search_text', {'query': QUESTION}), action('answer')]
    case.responses['answer_structure'] = {'status': 'partial', 'claims': [{'text': correct, 'citations': [old_id]}],
                                          'missing': [wrong]}
    monkeypatch.setattr(Provider, 'stream_chat', lambda *args: iter([SimpleNamespace(text=wrong)]))
    submit_upgrade[0](QUESTION, {'verify': False}, evidence_feedback='bounded', stream_answer=True)
    run_query(case.database, case.settings, case.run_id)
    snap = case.snapshot()
    assert any(e.kind == 'draft_delta' for e in snap.events) and len(snap.turns) == 1
    assert snap.run.status == 'partial' and snap.run.citations == [old_id]
    assert correct in snap.run.answer and '90 second' not in snap.run.answer


def test_upgrade_bounded_feedback_noncomparison_and_unresolved_diagnostics(query_case, submit_upgrade, comparison_sources):
    case = query_case
    old_id, _, text = comparison_sources['old']
    target = {'text': text.split('. ')[0] + '.', 'citations': [old_id]}
    for kind, question in [('not_comparison', 'Read this document.'), ('comparison_unresolved', 'Compare these options.')]:
        case.responses['agent_decision'] = [action('search_text', {'query': 'V2.0'}), action('answer')]
        case.responses['answer'] = {'status': 'answered', 'claims': [target]}
        submit_upgrade[0](question, {'verify': False}, evidence_feedback='bounded', request_key=kind)
        run_query(case.database, case.settings, case.run_id)
        snap = case.snapshot()
        record = next(e.payload for e in snap.events if e.kind == 'evidence_feedback')
        assert record['comparison_kind'] == kind
        assert snap.run.status == ('answered' if kind == 'not_comparison' else 'refused')
        assert snap.run.citations == ([old_id] if kind == 'not_comparison' else [])


@pytest.mark.parametrize('feedback', ['off', 'observe', 'bounded'])
def test_upgrade_selection_ablation_general_parent_is_bounded_only(query_case, submit_upgrade, comparison_sources, feedback):
    case = query_case
    new_id = comparison_sources['new'][0]
    leaf = 'PUMP-A V2.1 E17 reset torque is listed in the appendix.'
    extra = 'PUMP-A V2.1 E17 reset torque is 9 N·m.'
    parent = replace_source(case, new_id, leaf + ' ' + extra, leaf=leaf)
    wanted = parent if feedback == 'bounded' else new_id
    case.responses['agent_decision'] = [action('search_text', {'query': QUESTION}), action('answer')]
    case.responses['answer'] = {'status': 'answered', 'claims': [{'text': extra if feedback == 'bounded' else leaf,
                                                                 'citations': [wanted]}]}
    submit_upgrade[0]('Compare the reset torque of PUMP-A E17 in V2.0 and V2.1.', {
        'parent_context': True, 'selection_strategy': 'task_path_coverage',
        'context_tokens': 1000, 'context_budget_unit': 'utf8_bytes'}, evidence_feedback=feedback)
    run_query(case.database, case.settings, case.run_id)
    result = case.snapshot()
    assert wanted in result.run.context_bundle['evidence_ids']
    assert (parent in result.run.context_bundle['evidence_ids']) is (feedback == 'bounded')


def test_upgrade_bounded_feedback_declared_publication_editions(query_case, submit_upgrade, comparison_sources):
    ids = [comparison_sources[k][0] for k in ('old', 'new')]
    texts = ['Cobalt 2023 archive retention period is 30 days.', 'Cobalt 2024 archive retention period is 90 days.']
    tasks = []
    for eid, year, text in zip(ids, ('2023', '2024'), texts):
        replace_source(query_case, eid, text)
        tasks.append({'task_id': 'edition' + year, 'question_template': 'Read this edition',
                      'bound_entities': ['Cobalt'], 'required_attributes': ['archive retention period'],
                      'known_constraints': {'edition': year}})
    run, record = submit_case(query_case, submit_upgrade, 'Compare Cobalt archive retention in the 2023 and 2024 editions.',
                              [{'text': t, 'citations': [eid]} for eid, t in zip(ids, texts)],
                              plan={'tasks': tasks})
    assert run.status == 'answered' and set(run.citations) == set(ids) and len(query_case.searches) == 1
    assert [s['version'] for s in record['sides']] == ['2023', '2024']


@pytest.mark.parametrize('correct', [False, True])
def test_upgrade_bounded_feedback_comparative_predicate_subject(query_case, submit_upgrade, comparison_sources, correct):
    eid = comparison_sources['old'][0]
    text = ('Raven has higher readability than Wren.' if correct else
            'Raven is mentioned in the manual, but Heron has higher readability than Wren.')
    replace_source(query_case, eid, text)
    run, record = submit_case(query_case, submit_upgrade, 'Which of Raven or Wren demonstrates higher readability?',
                              [{'text': text, 'citations': [eid]}], first='V2.0')
    assert run.status == ('answered' if correct else 'refused')
    assert run.citations == ([eid] if correct else [])
    assert record['route'] == ('covered' if correct else 'unknown')


@pytest.mark.parametrize('language,qualifier,correct', [
    ('zh', 'only in service mode.', False), ('en', 'only in service mode, unlike in normal mode.', False),
    ('zh', 'only in normal mode.', True)])
def test_upgrade_bounded_feedback_mode_must_apply_to_requested_operation(
        query_case, submit_upgrade, comparison_sources, language, qualifier, correct):
    claims = []
    for eid, _, text in comparison_sources.values():
        qualified = text.split('. ')[0] + ' ' + qualifier
        replace_source(query_case, eid, qualified)
        claims.append({'text': qualified, 'citations': [eid]})
    question = ('比较 PUMP-A E17 在正常模式下 V2.0 和 V2.1 的复位条件。' if language == 'zh'
                else QUESTION + ' in normal mode.')
    run, record = submit_case(query_case, submit_upgrade, question, claims)
    assert run.status == ('answered' if correct else 'refused')
    assert set(run.citations) == ({c['citations'][0] for c in claims} if correct else set())
    assert record['route'] == ('covered' if correct else 'unknown')


@pytest.mark.parametrize('template', ['Which of Raven or Wren demonstrates higher readability?',
                                     'Find evidence comparing Raven and Wren readability.'])
def test_upgrade_coverage_observe_verbatim_single_task_and_between_intent(template):
    from workbench.agent.evidence_coverage import assess_coverage
    question = 'Which of Raven or Wren demonstrates higher readability?'
    quote = 'Raven has higher readability than Wren.'
    evidence = [('E1', {'block_id': 'b', 'start': 0, 'end': len(quote)}, quote)]
    sides = assess_coverage(question, {'tasks': [{'task_id': 't1', 'question_template': template}]}, ['E1'], evidence)
    assert [s['status'] for s in sides] == ['selected', 'selected']
    unresolved = assess_coverage('Between the newspaper report and the public hearing, was there no change in the portrayal?',
                                 {}, [], [])
    assert unresolved[0]['comparison_kind'] == 'comparison_unresolved'
    ordinary = assess_coverage('Between 2010 and 2020, when was the radio station built?', {}, [], [])
    assert ordinary[0]['comparison_kind'] == 'not_comparison'


def test_upgrade_coverage_observe_requested_version_applies_to_both_declared_objects():
    from workbench.agent.evidence_coverage import assess_coverage
    targets = ['Copper', 'Silver']
    ledger = {'tasks': [{'task_id': obj, 'question_template': 'Find ' + obj, 'bound_entities': [obj],
                         'required_attributes': ['archive retention period']} for obj in targets]}
    inputs = [(obj, {'block_id': obj, 'start': 0}, f'{obj} V1.0 archive retention period is 20 days.') for obj in targets]
    sides = assess_coverage('Compare archive retention periods for Copper and Silver in V2.0.',
                            ledger, targets, inputs)
    assert [s['version'] for s in sides] == ['V2.0', 'V2.0']
    assert [s['status'] for s in sides] == ['missing', 'missing']
