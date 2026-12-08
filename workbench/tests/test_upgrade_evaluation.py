"""Offline controls on source identity, case selection and missing metrics."""

from copy import deepcopy
from pathlib import Path

import pytest

from workbench.evaluation import evidence_upgrade_launch as launch
from workbench.evaluation.files import sha


def test_upgrade_queue_uses_only_approved_batch_inputs():
    items = [{'case_id': 'A', 'dataset': 'manual'}, {'case_id': 'B', 'dataset': 'manual'}]
    plan = {'execution_order': items, 'diagnostic_case_ids': ['B']}
    assert launch.batch_cases(plan, 'representative', None) == items[1:]
    assert launch.batch_cases(plan, 'development', None) == items
    held = [{'case_id': 'C', 'dataset': 'manual', 'question': 'Which version?'}]
    assert launch.batch_cases(plan, 'holdout', held) == [{'case_id': 'C', 'dataset': 'manual'}]
    with pytest.raises(ValueError):
        launch.batch_cases(plan, 'holdout', None)


def test_upgrade_holdout_requires_both_preannotated_source_versions(tmp_path):
    folder = tmp_path / 'manual' / 'documents'
    folder.mkdir(parents=True)
    sources, sides = [], []
    for i, quote in enumerate(['Reset is immediate.', 'Wait 60 seconds before reset.']):
        filename = f'{i}.txt'
        body = f'Device manual\n{quote}'.encode()
        (folder / filename).write_bytes(body)
        source = dict(filename=filename, document_id=f'd{i}', version_id=f'v{i}', sha256=sha(body))
        sources.append(source)
        sides.append(dict(document_id=f'd{i}', version_id=f'v{i}', quote=quote, sha256=sha(body)))
    plan = {'libraries': {'manual': {'sources': sources}}}
    entry = dict(
        case_id='new',
        dataset='manual',
        question='Compare the reset delay?',
        reference='Only V2 waits.',
        document_ids=['d0', 'd1'],
        expected_status='answered',
        sides=sides,
        refusal_boundary='Refuse the comparison if either version is unavailable.',
    )
    assert launch.validate_holdout([entry], {}, plan, tmp_path) == [entry]
    for patch in [
        {'question': ''},
        {'sides': sides[:1]},
        {'sides': [sides[0], sides[0]]},
        {'sides': [sides[0], {**sides[1], 'quote': 'wrong'}]},
        {'refusal_boundary': True},
    ]:
        with pytest.raises(ValueError):
            launch.validate_holdout([{**entry, **patch}], {}, plan, tmp_path)
    with pytest.raises(ValueError):
        launch.validate_holdout([entry], {'old': {'user_input': entry['question']}}, plan, tmp_path)


def test_upgrade_binding_rejects_relabelled_snapshot(tmp_path):
    frozen = tmp_path / 'frozen'
    other = tmp_path / 'p0'
    for root in (frozen, other):
        (root / 'workbench/agent').mkdir(parents=True)
        (root / 'workbench/agent/controller.py').write_text('old')
    base = launch.source_files(frozen)
    with pytest.raises(ValueError):
        launch.verify_variant('p0', launch.source_files(other), base)
    (other / 'workbench/agent/controller.py').write_text('new')
    (other / 'workbench/agent/evidence_coverage.py').write_text('new')
    with pytest.raises(ValueError):
        launch.verify_variant('p0', launch.source_files(other), base)
    with pytest.raises(ValueError):
        launch.verify_variant('frozen', launch.source_files(other), base)


def test_upgrade_three_way_reporting_counts_missing_failed_and_new_claims():
    row = dict(
        dataset_id='manual',
        case_id='A',
        status='answered',
        user_input='Q',
        reference='original',
        expected_status='answered',
        citations=[],
        usage={'calls': []},
        source_run={'verification': {'final_claims': []}},
    )
    missing = {'state': 'skipped', 'reason': 'no_factual_claims', 'value': None}
    score = dict(dataset_id='manual', case_id='A', protocol_hash='same', metrics={'faithfulness': missing})
    batches = {v: ([deepcopy(row)], [deepcopy(score)], {'A': 0}) for v in launch.VARIANTS}
    batches['p0'][1][0]['metrics']['faithfulness'] = {'state': 'failed', 'value': None}
    batches['bounded'][1][0]['metrics']['faithfulness'] = {'state': 'scored', 'value': 1.0}
    batches['bounded'][0][0]['source_run']['verification']['final_claims'] = [
        {'text': 'extra', 'citations': ['e']}
    ]
    result = launch.three_way(batches, {'A': row}, {})
    assert result['pairs']['p0_to_bounded']['metrics']['faithfulness']['paired_count'] == 0
    assert result['pairs']['p0_to_bounded']['metrics']['faithfulness']['old']['failed'] == 1
    assert result['cases'][0]['variants']['bounded']['judge_http_attempts'] == 0
    assert result['review'][0]['historically_answered'] is True
    assert result['review'][0]['added_claims']['bounded'] == [{'text': 'extra', 'citations': ['e']}]


def test_upgrade_holdout_reaches_the_regular_exporter_without_gold(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    import httpx
    from workbench.evaluation.files import write

    entry = {
        'case_id': 'held-1',
        'dataset': 'manual',
        'question': 'Compare the delay.',
        'document_ids': ['d0', 'd1'],
        'reference': 'Private gold reference',
        'expected_status': 'answered',
        'refusal_boundary': 'Private refusal boundary',
        'sides': [
            {'document_id': 'd0', 'quote': 'Private quote A'},
            {'document_id': 'd1', 'quote': 'Private quote B'},
        ],
    }
    plan = {
        'libraries': {
            'manual': {
                'kb_id': 'kb',
                'revision_id': 'rev',
                'sources': [{'document_id': 'd0', 'filename': 'a'}, {'document_id': 'd1', 'filename': 'b'}],
            }
        },
        'engine': 'agent-v1',
        'agent_config': {'profile': 'standard'},
        'question_http_attempt_limit': 24,
        'budget_policy': 'usability-v1',
        'scoring_protocol': 'harness-eval-v4',
        'source_manifest_id': 'manifest',
        'wait_seconds': 1,
    }
    folder = tmp_path / 'dataset/manual'
    folder.mkdir(parents=True)
    write(folder / 'manifest.json', {'artifacts': {}, 'dataset_id': 'manual-version'})
    write(
        folder / 'corpus.jsonl',
        [
            {'upload_filename': name, 'doc_id': name, 'body': side['quote']}
            for name, side in zip(['a', 'b'], entry['sides'])
        ],
        lines=True,
    )
    write(folder / 'cases.jsonl', [], lines=True)
    settings = {'retrieval': {}, 'engine': 'agent-v1', 'agent_config': plan['agent_config'], 'providers': {}}
    run = {
        'id': 'run1',
        'status': 'no_evidence',
        'question': entry['question'],
        'config': settings,
        'scope': {'revisions': {'kb': 'rev'}, 'document_ids': ['d0', 'd1'], 'source_manifest_id': 'manifest'},
        'context_bundle': {},
        'usage': {'calls': []},
    }
    posted = []

    def api(request):
        if request.url.path.endswith('/indexes'):
            result = {'active_revision': 'rev'}
        elif request.method == 'POST':
            body = json.loads(request.content)
            posted.append(body)
            assert body['question'] == entry['question'] and body['document_ids'] == entry['document_ids']
            assert 'evidence_feedback' not in body
            assert 'Private' not in request.content.decode()
            result = {'run_id': 'run1'}
        elif request.url.path.endswith('/retrieval'):
            result = {
                'execution_events': [
                    {'kind': 'agent_stopped', 'payload': {'action_step': 0, 'reason': 'no_evidence'}}
                ]
            }
        else:
            result = run
        return httpx.Response(200, json=result)

    def score(command, **kwargs):
        # Only the external Judge is replaced; export and its hash checks run normally.
        sample = Path(command[command.index('--samples') + 1])
        output = Path(command[command.index('--output') + 1])
        write(
            output / 'manifest.json', {'protocol_hash': 'protocol', 'samples_sha256': sha(sample.read_bytes())}
        )

    monkeypatch.setattr(launch.subprocess, 'run', score)
    historical = {'old': {'config': settings}}
    output = tmp_path / 'out'
    with httpx.Client(transport=httpx.MockTransport(api), base_url='http://localhost') as client:
        launch.run_case(
            client,
            SimpleNamespace(output=output, variant='frozen'),
            {'case_id': 'held-1', 'dataset': 'manual'},
            plan,
            historical,
            {'old': {'protocol_hash': 'protocol'}},
            tmp_path / 'dataset',
            {'held-1': entry},
            {},
        )
    assert len(posted) == 1
    sample = json.loads(next(output.rglob('samples.jsonl')).read_text())
    assert sample['case_id'] == 'held-1' and sample['reference'] == entry['reference']
    assert sample['human_reviewed'] is False
    assert sample['gold_evidence'] == [
        {'doc_id': 'a', 'fact': 'Private quote A'},
        {'doc_id': 'b', 'fact': 'Private quote B'},
    ]


def test_upgrade_evaluation_single_file_two_coordinates_and_partial(tmp_path):
    directory = tmp_path / 'manual/documents'
    directory.mkdir(parents=True)
    body = 'Release A requires 6 Nm. Release B requires 8 Nm.'
    (directory / 'manual.txt').write_text(body)
    source = dict(document_id='d', version_id='r', sha256=sha(body), filename='manual.txt')
    plan = {'libraries': {'manual': {'sources': [source]}}}
    quotes = ['Release A requires 6 Nm.', 'Release B requires 8 Nm.']
    sides = [{**source, 'quote': q, 'start': body.index(q), 'end': body.index(q) + len(q)} for q in quotes]
    entry = dict(case_id='held', dataset='manual', question='Which torque?', document_ids=['d'],
                 reference='6 and 8 Nm', refusal_boundary='Only cite authorized text.',
                 expected_status='partial', sides=sides)
    assert launch.validate_holdout([entry], {}, plan, tmp_path) == [entry]
    for bad in [sides[:1] * 2, [sides[0], {**sides[1], 'start': 0}]]:
        with pytest.raises(ValueError):
            launch.validate_holdout([{**entry, 'sides': bad}], {}, plan, tmp_path)


def paired_runs(tmp_path):
    from workbench.evaluation.files import identity, write

    groups = {v: {'source_hash': 'a' * 64, 'runtime_files_hash': 'b' * 64, 'evidence_feedback': v}
              for v in ['off', 'bounded']}
    registration = {'design': 'paired', 'groups': groups}
    roots = []
    for variant in groups:
        root = tmp_path / variant
        roots.append(root)
        state = dict(variant=variant, **groups[variant], registration_hash=identity(registration),
                     cases=[{'case_id': 'A', 'dataset': 'manual'}], frozen_state_sha256='v5',
                     source_manifest_id='docs', batch='development', holdout=[], holdout_sha256=None,
                     operator='tester', protocol_hash='judge', answer_attempt_ceiling=24, judge_attempt_ceiling=40)
        write(root / 'state.json', state)
        folder = root / 'cases/manual' / sha('A')[:32]
        row = dict(dataset_id='manual1', case_id='A', status='partial', user_input='Q', reference='x',
                   expected_status='partial', response='X', citations=[], run_id='run-' + variant,
                   config={'evidence_feedback': variant, 'retrieval': {}, 'providers': {'chat': 'model'}},
                   scope={'document_ids': ['one']}, usage={'calls': []}, source_run={})
        sample = folder / 'answers/samples.jsonl'
        write(sample, [row], lines=True)
        if variant == 'off':
            score = dict(dataset_id='manual1', case_id='A', run_id=row['run_id'], protocol_hash='judge',
                         sample_hash=identity(row), metrics={m: {'state': 'skipped'} for m in launch.METRICS})
            write(folder / 'scores/scores.jsonl', [score], lines=True)
            write(folder / 'scores/manifest.json', {'samples_sha256': sha(sample.read_bytes()), 'protocol_hash': 'judge'})
            write(folder / 'scores/summary.json', {'judge_http_attempts_including_interrupted': 1})
    return roots, registration


def test_upgrade_evaluation_paired_missing_score_keeps_run_and_review(tmp_path):
    roots, registration = paired_runs(tmp_path)
    review = dict(case_id='A', variant='bounded', run_id='run-bounded', correct=True,
                  wrong_refusal=False, wrong_answer=False, note='Supported partial.')
    report = launch.compare_pair(roots, registration, [review])
    assert report['metrics']['faithfulness']['new']['missing'] == 1
    assert report['metrics']['faithfulness']['old']['skipped'] == 1
    assert report['cases'][0]['variants']['bounded']['human_review'] == review
    assert report['cases'][0]['variants']['bounded']['judge_http_attempts'] is None
    assert report['rates']['correct_trigger']['value'] is None
    with pytest.raises(ValueError):
        launch.compare_pair(roots, registration, [{**review, 'run_id': 'stale'}])


@pytest.mark.parametrize('change', ['source_hash', 'evidence_feedback', 'registration_hash', 'scope', 'providers'])
def test_upgrade_evaluation_paired_rejects_mixed_groups(tmp_path, change):
    import json

    roots, registration = paired_runs(tmp_path)
    if change in {'scope', 'providers'}:
        path = next(roots[1].rglob('samples.jsonl'))
        row = json.loads(path.read_text())
        if change == 'scope':
            row['scope']['document_ids'] = ['two']
        else:
            row['config']['providers'] = {'chat': 'other'}
    else:
        path = roots[1] / 'state.json'
        row = json.loads(path.read_text())
        row[change] = 'wrong'
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError):
        launch.compare_pair(roots, registration, [])


def test_upgrade_evaluation_registration_rejects_preflight_source_drift():
    groups = {v: {'source_hash': {'frozen': '1', 'p0': '2', 'bounded': '3'}[v] * 64, 'evidence_feedback': mode, 'runtime_files_hash': 'a' * 64}
              for v, mode in launch.VARIANTS.items()}
    registry = {'design': 'historical', 'groups': groups}
    for variant in ['p0', 'bounded']:
        with pytest.raises(ValueError):
            launch.check_registration(registry, variant, '4' * 64, 'a' * 64)


def test_upgrade_evaluation_missing_side_can_be_predeclared(tmp_path):
    directory = tmp_path / 'manual/documents'
    directory.mkdir(parents=True)
    body = 'Release A requires 6 Nm.'
    (directory / 'guide').write_text(body)
    source = dict(document_id='one', version_id='r1', filename='guide', sha256=sha(body))
    entry = dict(case_id='H', dataset='manual', question='Which torque?', document_ids=['one'],
                 reference=body, refusal_boundary='No value for B.', expected_status='partial',
                 sides=[{**source, 'quote': body}, {'unavailable': True, 'target': 'B torque',
                                                    'reason': 'Not in this corpus.'}])
    plan = {'libraries': {'manual': {'sources': [source]}}}
    assert launch.validate_holdout([entry], {}, plan, tmp_path) == [entry]
    with pytest.raises(ValueError):
        launch.validate_holdout([{**entry, 'expected_status': 'answered'}], {}, plan, tmp_path)


def test_upgrade_evaluation_holdout_calibration_requires_frozen_subset():
    row = dict(family_id='new torque guide', route_group='searchable_missing',
               partial_answer='A is supported.', initial_candidate_ids=['a', 'b'], initial_evidence_ids=['a'])
    launch.validate_calibration([row])
    for key, value in [('route_group', 'unknown'), ('family_id', ''), ('initial_evidence_ids', ['c'])]:
        with pytest.raises(ValueError):
            launch.validate_calibration([{**row, key: value}])


def test_upgrade_evaluation_retrieved_quote_counts_with_source_identity():
    group = {'route_group': 'searchable_missing', 'sides': [{'version_id': 'r', 'quote': '6 Nm.'}]}
    trace = {'tool_call_id': 'new', 'recovered_gold': [{'quote': 'T is 6 Nm.', 'version_id': 'r'}]}
    case = dict(holdout_annotation=group, variants={'bounded': {'trace': trace, 'human_review': {'correct': True}},
                                                   'off': {'human_review': {'correct': False}}})
    rates = launch.route_rates([case])
    assert rates['retrieved_required_quote']['value'] == rates['newly_resolved']['value'] == 1
    trace['recovered_gold'] = []
    assert launch.route_rates([case])['retrieved_required_quote']['value'] == 0


def test_upgrade_evaluation_distinguishes_retrieved_from_sent_and_initial():
    side = dict(document_id='doc', version_id='rev', sha256='digest', quote='Only in service mode.')
    evidence = dict(document_id='doc', document_version_id='rev', document_sha256='digest', excerpt=side['quote'])
    row = {'raw_retrieval': {'evidence': [dict(evidence, evidence_id='leaf')]}}
    trace = dict(tool_call_id='r', supplemental_evidence_ids=['leaf'], initial_candidate_ids=[],
                 final_evidence_ids=[], feedback={'tool_status': 'ok'})
    recovered = launch.recovered_gold(row, trace, {'sides': [side], 'document_ids': ['doc']})
    assert recovered == [{'evidence_id': 'leaf', **side, 'sent': False}]
    for key, value in [('initial_candidate_ids', ['leaf']), ('supplemental_evidence_ids', [])]:
        assert launch.recovered_gold(row, {**trace, key: value}, {'sides': [side]}) == []
    assert launch.recovered_gold(row, trace, {'document_ids': ['other'], 'sides': [side]}) == []


def test_upgrade_evaluation_duplicate_chunk_cannot_recover_already_present_gold():
    side = dict(document_id='old', version_id='r', sha256='oldhash', quote='The old value is six.')
    absent = dict(document_id='new', version_id='r2', sha256='newhash', quote='The new value is ten.')
    ev = dict(document_id='old', document_version_id='r', document_sha256='oldhash', excerpt=side['quote'])
    row = {'raw_retrieval': {'evidence': [{**ev, 'evidence_id': eid} for eid in ('old', 'duplicate')]}}
    trace = dict(tool_call_id='r', supplemental_evidence_ids=['duplicate'], initial_candidate_ids=['old'],
                 final_evidence_ids=['duplicate'], feedback={'tool_status': 'ok'})
    assert launch.recovered_gold(row, trace, {'sides': [side, absent]}) == []
