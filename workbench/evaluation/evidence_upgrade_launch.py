"""Preflight or explicitly execute a matched evidence-upgrade evaluation batch."""

import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit

from workbench.evaluation import benchmark, pilot
from workbench.evaluation.audit import audit_saved_run
from workbench.evaluation.comparison import compare_batches
from workbench.evaluation.files import identity, read_rows, sha, write


VARIANTS = {'frozen': 'off', 'p0': 'off', 'bounded': 'bounded'}
POLICIES = {**VARIANTS, 'off': 'off'}


def output_path(output: Path, local: Path, baseline: Path) -> Path:
    output, local, baseline = output.resolve(), local.resolve(), baseline.resolve()
    if (
        not output.is_relative_to(local)
        or output == local
        or output.is_relative_to(baseline)
        or baseline.is_relative_to(output)
    ):
        raise ValueError('upgrade_output_must_be_separate_from_v5')
    if output.exists() or output.is_symlink():
        raise ValueError('upgrade_output_already_exists')
    return output


def load_plan(baseline: Path):
    state = json.loads((baseline / 'state.json').read_text())
    plan = state['plan']
    rows, judges = {}, {}
    for item in plan['execution_order']:
        case_id, kind = item['case_id'], item['dataset']
        folder = baseline / 'cases' / kind / sha(case_id)[:32]
        sample = folder / 'answers/samples.jsonl'
        (row,) = read_rows(sample)
        judge = json.loads((folder / 'scores/manifest.json').read_text())
        if (
            row['case_id'] != case_id
            or case_id in rows
            or judge['samples_sha256'] != sha(sample.read_bytes())
            or judge['protocol']['version'] != plan['scoring_protocol']
        ):
            raise ValueError('frozen_case_or_scoring_protocol_mismatch')
        rows[case_id] = row
        judges[case_id] = judge
    if len(rows) != 20:
        raise ValueError('fixed20_required')
    return state, rows, judges


P0_FILES = {
    'workbench/agent/' + name + '.py'
    for name in (
        'controller',
        'runtime',
        'tool_contracts',
        'retrieval',
        'context',
        'answering',
        'answer_parser',
    )
} | {'workbench/retrieval/group_selector.py'}
METRICS = ('faithfulness', 'context_precision', 'context_recall', 'reference_alignment')


def source_files(root):
    return {
        str(path.relative_to(root)): sha(path.read_bytes())
        for folder in ('workbench', 'scripts')
        for path in sorted((root / folder).rglob('*'))
        if path.is_file()
        and (path.suffix in {'.py', '.sh'} or 'models/tokenizers' in str(path.relative_to(root)))
    }


def runtime_files_hash(snapshot, files):
    """Include local package sources, templates and runtime configuration in new registrations."""
    paths = [p for folder in ('packages', 'workbench/configuration')
             for p in (snapshot / folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts
             and p.suffix not in {'.pyc', '.pyo'}]
    return identity({**files, **{str(p.relative_to(snapshot)): sha(p.read_bytes()) for p in paths}})


def check_registration(registration, variant, digest, runtime_hash):
    if not isinstance(registration, dict) or registration.get('design') not in {'historical', 'paired'}:
        raise ValueError('pre_registered_groups_required')
    paired = registration['design'] == 'paired'
    groups = registration.get('groups') or {}
    if set(groups) != ({'off', 'bounded'} if paired else set(VARIANTS)) or variant not in groups:
        raise ValueError('registered_groups_mismatch')
    for name, group in groups.items():
        if group.get('evidence_feedback') != POLICIES[name] or any(
            not isinstance(group.get(k), str) or len(group[k]) != 64
            or any(c not in '0123456789abcdef' for c in group[k])
            for k in ('source_hash', 'runtime_files_hash')
        ):
            raise ValueError('invalid_registered_fingerprint_or_switch')
    fingerprints = {(g['source_hash'], g['runtime_files_hash']) for g in groups.values()}
    if len(fingerprints) != (1 if paired else len(groups)):
        raise ValueError('invalid_registered_source_design')
    group = groups[variant]
    if (digest, runtime_hash) != (group['source_hash'], group['runtime_files_hash']):
        raise ValueError('registered_snapshot_mismatch')


def validate_registered_run(state, registration, design):
    if (not registration or registration.get('design') != design
            or state.get('registration_hash') != identity(registration)
            or state.get('evidence_feedback') != POLICIES.get(state['variant'])):
        raise ValueError('registered_batch_mismatch')
    check_registration(registration, state['variant'], state['source_hash'], state['runtime_files_hash'])


def merge_reviews(cases, reviews):
    records = {(case['case_id'], variant, side['run_id']): side for case in cases
               for variant, side in case['variants'].items()}
    for review in reviews:
        key = (review['case_id'], review['variant'], review['run_id'])
        side = records.get(key)
        if side is None or 'human_review' in side:
            raise ValueError('unmatched_or_duplicate_human_adjudication')
        for name in ('correct', 'wrong_refusal', 'wrong_answer'):
            if name in review and type(review[name]) is not bool:
                raise ValueError('invalid_adjudication_flag')
        side['human_review'] = review
        if 'wrong_refusal' in review:
            side['refusal_boundary_review'] = 'wrong_refusal' if review['wrong_refusal'] else 'reviewed'


def read_trace(root, row, folder):
    """Use ordered SQL receipts for bounded feedback and the exported final API body."""
    raw = row.get('raw_retrieval') or {}
    bundle = (row.get('source_run') or {}).get('context_bundle') or {}
    path = root / 'cases' / folder / sha(row['case_id'])[:32] / 'feedback-events.json'
    events = raw.get('execution_events', [])
    saved = {}
    if path.exists():
        saved = json.loads(path.read_text())
        if saved['run_id'] != row['run_id'] or saved['sample_hash'] != identity(row):
            raise ValueError('unmatched_feedback_events')
        events = saved['events']
    coverage = next((e['payload'] for e in events if e['kind'] == 'evidence_coverage'), {})
    feedback = next((e['payload'] for e in reversed(events) if e['kind'] == 'evidence_feedback'), {})
    evidence = {e['evidence_id']: e for e in raw.get('evidence', [])}
    by_chunk = {e.get('chunk_id'): eid for eid, e in evidence.items()}
    initial_candidates = feedback.get('initial_candidate_ids', coverage.get('initial_candidate_ids'))
    if initial_candidates is None and not feedback.get('tool_call_id') and 'candidate_order' in bundle:
        initial_candidates = [by_chunk.get(cid, cid) for cid in bundle['candidate_order']]
    initial_selected = feedback.get('initial_evidence_ids', bundle.get('evidence_ids'))
    returned = feedback.get('supplemental_evidence_ids') or []
    new_quotes = [side for side in feedback.get('sides', []) if side.get('quote')
                  and side['evidence_id'] in returned and side['evidence_id'] not in (initial_candidates or [])]
    first_search = next((e for e in raw.get('raw_events', []) if 'hits' in e), None)
    ledger = None
    for event in events:
        if event['kind'] == 'context_ready':
            break
        if event['kind'] == 'agent_state':
            ledger = event['payload'].get('ledger')
    return dict(coverage=coverage, feedback=feedback, ledger=ledger, parent_by_child=saved.get('parent_by_child'),
                source_block_ends=saved.get('source_block_ends'), initial_candidate_ids=initial_candidates,
                initial_evidence_ids=initial_selected, supplemental_evidence_ids=returned,
                tool_call_id=feedback.get('tool_call_id'), new_quotes=new_quotes,
                first_search=([first_search.get('query'), [h['chunk_id'] for h in first_search['hits']]]
                              if first_search is not None else None),
                sent_text=bundle.get('sent_text'), final_evidence_ids=bundle.get('evidence_ids'))


def save_feedback_events(database, root, item):
    from sqlalchemy import func, select
    from workbench.storage.schema import Chunk, ContentBlock, RunEvent

    folder = root / 'cases' / item['dataset'] / sha(item['case_id'])[:32]
    path = folder / 'feedback-events.json'
    if path.exists():
        return
    (row,) = read_rows(folder / 'answers/samples.jsonl')
    kinds = ['evidence_coverage', 'evidence_feedback', 'feedback_search_intent', 'context_ready', 'agent_state']
    with database.transaction() as db:
        events = db.scalars(select(RunEvent).where(RunEvent.run_id == row['run_id'], RunEvent.kind.in_(kinds))
                            .order_by(RunEvent.sequence)).all()
        evidence = row['raw_retrieval']['evidence']
        chunks = {e['chunk_id']: e['evidence_id'] for e in evidence if e.get('chunk_id')}
        parents = {chunks[c]: chunks.get(parent) for c, parent in db.execute(
            select(Chunk.id, Chunk.parent_id).where(Chunk.id.in_(chunks))) if not parent or parent in chunks}
        blocks = {s['block_id'] for e in evidence for s in e.get('spans', [])}
        ends = dict(db.execute(select(ContentBlock.id, func.length(ContentBlock.text)).where(
            ContentBlock.id.in_(blocks), ContentBlock.extraction_method == 'original_text')).all())
        write(path, dict(run_id=row['run_id'], sample_hash=identity(row), parent_by_child=parents, source_block_ends=ends,
                         events=[dict(kind=e.kind, payload=e.payload) for e in events]))


def compare_pair(paths, registration, reviews=()):
    batches, states, roots = {}, {}, {}
    for path in paths:
        state, data = _load_outputs(path)
        validate_registered_run(state, registration, 'paired')
        name = state['variant']
        states[name], batches[name], roots[name] = state, data, path
    if set(batches) != {'off', 'bounded'}:
        raise ValueError('paired_off_bounded_required')
    a, b = states['off'], states['bounded']
    for key in ('frozen_state_sha256', 'source_hash', 'operator', 'protocol_hash', 'holdout_sha256',
                'source_manifest_id', 'cases', 'batch', 'holdout', 'answer_attempt_ceiling', 'judge_attempt_ceiling'):
        if a[key] != b[key]:
            raise ValueError('unmatched_pair_' + key)
    old, new = batches['off'], batches['bounded']
    report = compare_batches(old[0], new[0], old[1], new[1])
    for metric in METRICS:
        if metric not in report['metrics']:
            empty = dict(valid=0, missing=len(old[0]), skipped=0, failed=0, total=len(old[0]))
            report['metrics'][metric] = dict(old=empty.copy(), new=empty.copy(), paired_count=0, paired_delta=None)
    annotations = {x['case_id']: x for x in a['holdout']}
    for case, item, left, right in zip(report['cases'], a['cases'], old[0], new[0], strict=True):
        def policy(row):
            scope = {k: v for k, v in row['scope'].items() if k != 'conversation_id'}
            cfg = row['config']
            return scope, benchmark.requested_config(cfg), cfg.get('request_policy'), cfg.get('stream_answer'), cfg.get('source_actions')
        if (policy(left) != policy(right) or left['run_id'] == right['run_id']
                or item['case_id'] != case['case_id']):
            raise ValueError('paired_run_scope_or_policy_mismatch')
        sides = case['variants'] = {}
        for variant, row in [('off', left), ('bounded', right)]:
            trace = read_trace(roots[variant], row, item['dataset'])
            audit = case['old_audit' if variant == 'off' else 'new_audit']
            sides[variant] = dict(run_id=row['run_id'], status=row['status'], claims=_claims(row),
                                  response=row.get('response'), citations=row.get('citations', []), trace=trace,
                                  http_attempts=None if audit['attempt_count_incomplete'] else audit['http_attempts'],
                                  judge_http_attempts=batches[variant][2].get(item['case_id']),
                                  timing=row['source_run'].get('timing'))
        off_trace, trace = sides['off']['trace'], sides['bounded']['trace']
        case['initial_match'] = all(off_trace[key] is not None and off_trace[key] == trace[key]
                                    for key in ('first_search', 'initial_evidence_ids', 'initial_candidate_ids'))
        case['holdout_annotation'] = annotation = annotations.get(item['case_id'], {})
        trace['recovered_gold'] = recovered_gold(right, trace, annotation)
        if annotation:
            case['matches_prelabelled_inputs'] = (
                annotation.get('initial_candidate_ids') == trace['initial_candidate_ids']
                and annotation.get('initial_evidence_ids') == trace['initial_evidence_ids'])
        case['attribution'] = replay_counterfactual(left, right, {**trace, 'initial_match': case['initial_match']}, annotation)
    merge_reviews(report['cases'], reviews)
    report['rates'] = route_rates(report['cases'])
    return report


def recovered_gold(row, trace, annotation):
    pool = trace['initial_candidate_ids']
    if pool is None or not trace['tool_call_id'] or trace['feedback'].get('tool_status') not in {'ok', 'partial'}:
        return []
    evidence = {e['evidence_id']: e for e in row.get('raw_retrieval', {}).get('evidence', [])}
    scope = annotation.get('document_ids') or []
    recovered = []
    for side in annotation.get('sides', []):
        if side.get('unavailable') or scope and side['document_id'] not in scope:
            continue
        def contains_original(eid):
            e = evidence.get(eid, {})
            coordinate = side.get('block_span')
            if coordinate:
                cursor = 0
                for region in e.get('spans', []):
                    length = region['end'] - region['start']
                    if (region.get('extraction_method') == 'original_text' and region['block_id'] == coordinate['block_id']
                            and region['start'] <= coordinate['start'] < coordinate['end'] <= region['end']):
                        offset = cursor + coordinate['start'] - region['start']
                        if e['excerpt'][offset:offset + coordinate['end'] - coordinate['start']] == side['quote']:
                            break
                    cursor += length + 2
                else:
                    return False
            return (e.get('document_id') == side['document_id'] and e.get('document_version_id') == side['version_id']
                    and e.get('document_sha256') == side['sha256'] and side['quote'] in e.get('excerpt', ''))
        if any(contains_original(eid) for eid in pool):
            continue
        for eid in dict.fromkeys(trace['supplemental_evidence_ids']):
            if contains_original(eid):
                recovered.append({'evidence_id': eid, **side, 'sent': eid in (trace['final_evidence_ids'] or [])
                                  and side['quote'] in (trace.get('sent_text') or '')})
    return recovered


def route_rates(cases):
    counts = Counter()
    for case in cases:
        group = case['holdout_annotation'].get('route_group')
        bounded = case['variants']['bounded']
        trace = bounded['trace']
        trigger = bool(trace['tool_call_id'])
        searchable = group == 'searchable_missing'
        missing = group in {'candidate_only', 'searchable_missing', 'unavailable'}
        counts['annotated'] += group in {'selected', 'candidate_only', 'searchable_missing', 'unavailable'}
        counts['missing'] += missing
        counts['searchable'] += searchable
        counts['correct_trigger'] += searchable and trigger
        counts['false_trigger'] += bool(group) and not searchable and trigger
        counts['trigger'] += trigger
        counts['retrieved'] += bool(trace.get('recovered_gold')) and trigger
        pre = case['variants']['off'].get('human_review', {}).get('correct')
        post = bounded.get('human_review', {})
        counts['reviewed_missing'] += missing and pre is not None and 'correct' in post
        counts['newly_resolved'] += missing and pre is False and post.get('correct') is True
        counts['wrong_answers'] += post.get('wrong_answer') is True
        counts['reviewed_answers'] += 'wrong_answer' in post
    def rate(n, d, complete=True):
        return dict(numerator=n, denominator=d, value=n / d if d and complete else None)
    return dict(prelabelled_missing=rate(counts['missing'], len(cases), counts['annotated'] == len(cases)),
                correct_trigger=rate(counts['correct_trigger'], counts['searchable']),
                retrieved_required_quote=rate(counts['retrieved'], counts['trigger'], counts['annotated'] == len(cases)),
                newly_resolved=rate(counts['newly_resolved'], counts['missing'], counts['reviewed_missing'] == counts['missing']),
                false_triggers=counts['false_trigger'], wrong_answers=rate(counts['wrong_answers'], counts['reviewed_answers']),
                annotated_cases=counts['annotated'])


def verify_variant(variant, files, baseline_files):
    changed = {k for k in files.keys() | baseline_files.keys() if files.get(k) != baseline_files.get(k)}
    if variant == 'frozen' and changed:
        raise ValueError('frozen_source_mismatch')
    if variant == 'p0' and (
        changed - P0_FILES
        or not {'workbench/agent/controller.py', 'workbench/agent/context.py', 'workbench/agent/answering.py'}
        <= changed
    ):
        raise ValueError('p0_requires_only_steps_2_to_4')
    if variant == 'bounded' and 'workbench/agent/evidence_coverage.py' not in changed:
        raise ValueError('bounded_source_missing_coverage')


def batch_cases(plan, batch, holdout):
    if batch == 'holdout':
        if not holdout:
            raise ValueError('preannotated_holdout_required')
        return [{k: row[k] for k in ('case_id', 'dataset')} for row in holdout]
    if batch == 'representative':
        return [i for i in plan['execution_order'] if i['case_id'] in plan['diagnostic_case_ids']]
    return list(plan['execution_order'])


def validate_holdout(entries, development, plan, dataset):
    ids = set(development)
    questions = {' '.join(r['user_input'].casefold().split()) for r in development.values()}
    if not isinstance(entries, list) or not entries:
        raise ValueError('invalid_preannotated_holdout')
    for row in entries:
        if not isinstance(row, dict) or any(
            not isinstance(row.get(k), str) or not row[k].strip()
            for k in ('case_id', 'dataset', 'question', 'reference', 'refusal_boundary')
        ):
            raise ValueError('invalid_preannotated_holdout')
        kind, cid = row['dataset'], row['case_id']
        question = ' '.join(row['question'].casefold().split())
        if (
            cid in ids
            or question in questions
            or kind not in plan['libraries']
            or row.get('expected_status') not in {'answered', 'partial', 'refused', 'no_evidence'}
        ):
            raise ValueError('invalid_or_non_independent_holdout_case')
        ids.add(cid)
        questions.add(question)
        by_id = {s['document_id']: s for s in plan['libraries'][kind]['sources']}
        scope = row.get('document_ids')
        sides = row.get('sides')
        if (
            not isinstance(scope, list)
            or not all(isinstance(x, str) and x in by_id for x in scope)
            or len(scope) != len(set(scope))
            or not isinstance(sides, list)
            or len(sides) != 2
        ):
            raise ValueError('invalid_holdout_scope_or_sides')
        seen = set()
        for side in sides:
            if not isinstance(side, dict):
                raise ValueError('invalid_holdout_side')
            if side.get('unavailable') is True:
                if (row['expected_status'] == 'answered' or 'quote' in side
                        or not all(isinstance(side.get(k), str) and side[k].strip() for k in ('target', 'reason'))):
                    raise ValueError('invalid_missing_holdout_side')
                continue
            doc = by_id.get(side.get('document_id'))
            if (
                not doc
                or (row['expected_status'] == 'answered' and scope and doc['document_id'] not in scope)
                or any(side.get(k) != doc[k] for k in ('version_id', 'sha256'))
                or not isinstance(side.get('quote'), str)
                or not side['quote'].strip()
            ):
                raise ValueError('invalid_holdout_source_version')
            body = (dataset / kind / 'documents' / doc['filename']).read_bytes()
            text, quote = body.decode('utf-8'), side['quote']
            start = side.get('start', text.find(quote))
            end = side.get('end', start + len(quote) if type(start) is int else None)
            if (sha(body) != doc['sha256'] or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= len(text) or text[start:end] != quote
                    or ('start' not in side and text.count(quote) != 1)):
                raise ValueError('holdout_quote_or_source_hash_mismatch')
            if text.count(quote) > 1:
                block = side.get('block_span') or {}
                if (not isinstance(block.get('block_id'), str) or type(block.get('start')) is not int
                        or type(block.get('end')) is not int or block['end'] - block['start'] != len(quote)):
                    raise ValueError('repeated_gold_requires_block_coordinates')
            if any(d == doc['version_id'] and start < b and a < end for d, a, b in seen):
                raise ValueError('distinct_holdout_source_spans_required')
            seen.add((doc['version_id'], start, end))
        if row['expected_status'] == 'partial' and not any(
            not side.get('unavailable') and (not scope or side['document_id'] in scope) for side in sides
        ):
            raise ValueError('partial_requires_authorized_source')
    return entries


def validate_calibration(entries):
    for entry in entries:
        pool, selected = entry.get('initial_candidate_ids'), entry.get('initial_evidence_ids')
        if (entry.get('route_group') not in {'selected', 'candidate_only', 'searchable_missing', 'unavailable'}
                or not isinstance(entry.get('family_id'), str) or not entry['family_id'].strip()
                or not isinstance(entry.get('partial_answer'), str)
                or not isinstance(pool, list) or not isinstance(selected, list)
                or not all(isinstance(x, str) and x for x in [*pool, *selected])
                or len(set(pool)) != len(pool) or len(set(selected)) != len(selected)
                or not set(selected) <= set(pool)):
            raise ValueError('frozen_holdout_routing_calibration_required')


def _claims(row):
    return ((row.get('source_run') or {}).get('verification') or {}).get('final_claims') or []


def three_way(batches, historical, holdout):
    pairs = {}
    for left, right in [('frozen', 'p0'), ('p0', 'bounded'), ('frozen', 'bounded')]:
        a, b = batches[left], batches[right]
        pairs[left + '_to_' + right] = compare_batches(a[0], b[0], a[1], b[1])
    cases = {}
    review = []
    for variant, (rows, scores, attempts) in batches.items():
        by_id = {r['case_id']: r for r in scores}
        for row in rows:
            cid = row['case_id']
            source = row.get('source_run') or {}
            verification = source.get('verification') or {}
            audit = audit_saved_run(row)
            record = cases.setdefault(
                cid,
                {
                    'case_id': cid,
                    'question': row['user_input'],
                    'holdout_annotation': holdout.get(cid),
                    'variants': {},
                },
            )
            record['variants'][variant] = {
                'status': row['status'],
                'expected_status': row.get('expected_status'),
                'run_id': row.get('run_id'),
                'citations': row.get('citations', []),
                'claims': _claims(row),
                'claim_reviews': verification.get('final_claim_reviews', []),
                'stop_reason': audit['stop_reason'],
                'refusal_category': verification.get('refusal_category'),
                'refusal_boundary_review': 'pending'
                if row['status'] in {'refused', 'no_evidence'}
                else 'inapplicable',
                'http_attempts': None if audit['attempt_count_incomplete'] else audit['http_attempts'],
                'judge_http_attempts': attempts.get(cid),
                'timing': source.get('timing'),
                'metrics': by_id.get(cid, {}).get('metrics', {}),
            }
    for cid, case in cases.items():
        old = historical.get(cid, {})
        old_text = {claim['text'] for claim in _claims(old)}
        added = {
            v: [c for c in side['claims'] if c['text'] not in old_text] for v, side in case['variants'].items()
        }
        if old.get('status') == 'answered' or any(added.values()):
            review.append(
                {
                    'case_id': cid,
                    'historically_answered': old.get('status') == 'answered',
                    'historical_claims': _claims(old),
                    'added_claims': added,
                    'review_status': 'pending',
                }
            )
    denominators = {}
    for variant, (rows, scores, attempts) in batches.items():
        per_case = [case['variants'][variant] for case in cases.values()]
        denominators[variant] = {
            'planned': len(rows),
            'statuses': dict(Counter(row['status'] for row in rows)),
            'answer_attempts_observed': sum(r['http_attempts'] is not None for r in per_case),
            'judge_attempts_observed': sum(r['judge_http_attempts'] is not None for r in per_case),
            'execution_latency_observed': sum(
                (r['timing'] or {}).get('execution_elapsed_seconds') is not None for r in per_case
            ),
            'refusal_reviews_pending': sum(r['refusal_boundary_review'] == 'pending' for r in per_case),
            'metrics': {},
        }
        pair_name, position = {
            'frozen': ('frozen_to_p0', 'old'),
            'p0': ('frozen_to_p0', 'new'),
            'bounded': ('p0_to_bounded', 'new'),
        }[variant]
        for name in METRICS:
            metric = pairs[pair_name]['metrics'].get(name)
            denominators[variant]['metrics'][name] = (
                metric[position]
                if metric
                else {'total': len(rows), 'valid': 0, 'missing': len(rows), 'skipped': 0, 'failed': 0}
            )
    for left, right in [('frozen', 'p0'), ('p0', 'bounded'), ('frozen', 'bounded')]:
        metrics = pairs[left + '_to_' + right]['metrics']
        if 'reference_alignment' in metrics:
            protocol = {v: {r['case_id']: r.get('protocol_hash') for r in batches[v][1]} for v in (left, right)}
            metrics['reference_alignment']['paired_assessed_count'] = sum(
                bool(protocol[left].get(case['case_id']))
                and protocol[left].get(case['case_id']) == protocol[right].get(case['case_id'])
                and case['variants'][left]['metrics'].get('reference_alignment', {}).get('state')
                == case['variants'][right]['metrics'].get('reference_alignment', {}).get('state')
                == 'assessed'
                for case in cases.values()
            )
    return {'cases': list(cases.values()), 'pairs': pairs, 'review': review, 'denominators': denominators}


def _load_outputs(root):
    state = json.loads((root / 'state.json').read_text())
    rows, scores, attempts = [], [], {}
    for item in state['cases']:
        cid = item['case_id']
        folder = root / 'cases' / item['dataset'] / sha(cid)[:32]
        sample = folder / 'answers/samples.jsonl'
        (row,) = read_rows(sample)
        if cid != row['case_id'] or row['config'].get('evidence_feedback', 'off') != POLICIES.get(state['variant']):
            raise ValueError('unmatched_case_or_score_receipt')
        rows.append(row)
        score_dir = folder / 'scores'
        score_file = score_dir / 'scores.jsonl'
        manifest_file = score_dir / 'manifest.json'
        if manifest_file.exists() or score_file.exists():
            manifest = json.loads(manifest_file.read_text())
            if (sha(sample.read_bytes()) != manifest['samples_sha256']
                    or manifest['protocol_hash'] != state['protocol_hash']):
                raise ValueError('unmatched_case_or_score_receipt')
        if score_file.exists():
            for score in read_rows(score_file):
                if (score['case_id'] != cid or score['run_id'] != row['run_id']
                        or score['sample_hash'] != identity(row)
                        or score['protocol_hash'] != state['protocol_hash']
                        or score.get('dataset_id') != row['dataset_id'] or set(score['metrics']) != set(METRICS)):
                    raise ValueError('unmatched_case_or_score_receipt')
                scores.append(score)
        summary = score_dir / 'summary.json'
        if summary.exists():
            attempts[cid] = json.loads(summary.read_text())['judge_http_attempts_including_interrupted']
    return state, (rows, scores, attempts)


def compare_outputs(paths, historical, reviews=(), registration=None):
    batches, states = {}, {}
    for path in paths:
        state, saved = _load_outputs(path)
        variant = state['variant']
        if registration or state.get('registration_hash'):
            validate_registered_run(state, registration, 'historical')
        if variant in batches or variant not in VARIANTS:
            raise ValueError('duplicate_or_unknown_variant')
        batches[variant], states[variant] = saved, state
    if set(batches) != set(VARIANTS):
        raise ValueError('three_variants_required')
    for key in (
        'cases',
        'frozen_state_sha256',
        'source_manifest_id',
        'batch',
        'holdout_sha256',
        'operator',
        'protocol_hash',
    ):
        if len({identity(s[key]) for s in states.values()}) != 1:
            raise ValueError('unmatched_comparison_' + key)
    if len({s['source_hash'] for s in states.values()}) != len(VARIANTS):
        raise ValueError('different_variant_sources_required')
    for records in zip(*(batch[0] for batch in batches.values()), strict=True):
        policies = []
        for row in records:
            scoped = {k: v for k, v in row['scope'].items() if k != 'conversation_id'}
            policies.append(
                identity(
                    [scoped, benchmark.requested_config(row['config']), row['config'].get('request_policy')]
                )
            )
        if len(set(policies)) != 1:
            raise ValueError('matched_scope_or_policy_mismatch')
    report = three_way(batches, historical, {x['case_id']: x for x in state['holdout']})
    merge_reviews(report['cases'], reviews)
    if reviews:
        by_id = {case['case_id']: case['variants'] for case in report['cases']}
        for item in report['review']:
            item['adjudications'] = {v: side['human_review'] for v, side in by_id[item['case_id']].items()
                                     if 'human_review' in side}
            if len(item['adjudications']) == len(batches):
                item['review_status'] = 'reviewed'
        for name, counts in report['denominators'].items():
            counts['refusal_reviews_pending'] = sum(sides[name]['refusal_boundary_review'] == 'pending'
                                                   for sides in by_id.values())
    return report


def _replay_evidence(row, ids):
    from workbench.domain.contracts import Evidence

    scope = row['scope']
    revisions, documents = scope['revisions'], scope.get('document_ids') or []
    allowed = set(scope.get('allowed_chunk_ids') or [])
    payloads = {}
    for payload in row['raw_retrieval']['evidence']:
        eid = payload['evidence_id']
        if eid not in ids:
            continue
        if eid in payloads:
            raise ValueError('ambiguous_frozen_evidence')
        item = Evidence.model_validate({k: v for k, v in payload.items() if k in Evidence.model_fields})
        if (not item.kb_id or not item.index_revision or revisions.get(item.kb_id) != item.index_revision
                or (documents and (item.document_id not in documents or item.chunk_id not in allowed))):
            raise ValueError('frozen_evidence_outside_scope')
        if item.source_kind == 'text' and (not item.spans or not item.document_version_id
                or not item.content_revision_id or not item.document_sha256):
            raise ValueError('missing_frozen_source_coordinates')
        payloads[eid] = item
    if payloads.keys() != ids:
        raise ValueError('missing_frozen_evidence_payload')
    return payloads


def _replay_originals(items, block_ends):
    from workbench.agent.evidence_coverage import sentences
    from workbench.retrieval.group_selector import original_spans

    for item in items:
        if item.source_kind != 'text':
            continue
        if len(item.excerpt) != sum(s.end - s.start for s in item.spans) + 2 * (len(item.spans) - 1):
            raise ValueError('frozen_excerpt_span_length_mismatch')
        version = {k: getattr(item, k) for k in ('document_version_id', 'content_revision_id', 'index_revision')}
        for eid, region, fragment in original_spans(item):
            for offset, quote in sentences(fragment):
                end = offset + len(quote)
                # Exported excerpts can start or end within a sentence. Use a visible
                # boundary or the recorded block boundary for original-text proof.
                punctuation = tuple('.!?。！？')
                left = region['start'] == 0 or fragment[:offset].rstrip(' \t').endswith((*punctuation, '\n'))
                right = (region['end'] == block_ends.get(region['block_id'])
                         or (end < len(fragment) and (quote.endswith(punctuation)
                             or fragment[end:].lstrip(' \t').startswith('\n'))))
                if left and right:
                    start = region['start'] + offset
                    yield eid, {**region, 'start': start, 'end': start + len(quote)}, quote, version


def _replay_receipt(row, trace, side):
    tool_id = trace.get('tool_call_id')
    events = row['raw_retrieval']['execution_events']
    starts = [e['payload'] for e in events if e['kind'] == 'tool_started' and e['payload'].get('operation_id')]
    receipts = [e['payload'] for e in events if e['kind'] == 'tool_result' and e['payload'].get('operation_id')]
    if len(starts) != 1 or len(receipts) != 1:
        raise ValueError('missing_or_ambiguous_supplement_receipt')
    started, receipt = starts[0], receipts[0]
    if (not tool_id or started['tool_call_id'] != tool_id or receipt['tool_call_id'] != tool_id
            or started['operation_id'] != receipt['operation_id'] or receipt.get('admitted') is not True
            or started['tool'] != 'search_text' or receipt['tool'] != 'search_text'
            or started['arguments']['task_id'] != side['task_id'] or receipt['status'] not in {'ok', 'partial'}
            or receipt['evidence_ids'] != trace.get('supplemental_evidence_ids')):
        raise ValueError('unmatched_authorized_supplement_receipt')
    return receipt


def replay_counterfactual(off_row, bounded_row, trace, annotation=None):
    """Use a single recorded initial state for routing and a fixed-claim receipt ablation."""
    from types import SimpleNamespace

    from workbench.agent.context import QueryContext
    from workbench.agent.evidence_coverage import assess_coverage, comparison_targets
    from workbench.agent.verification import Answer, validate_citations
    from workbench.agent.workflow import bind_comparison_answer
    from workbench.domain.contracts import RetrievalConfig, RetrievalHit
    from workbench.retrieval.fusion import fuse
    from workbench.retrieval.group_selector import same_parent_source

    def unavailable(reason):
        return dict(status='unavailable', reason=reason, necessary_claims=[])

    initial_match = trace.get('initial_match')
    report = dict(initial_match=initial_match, input_origin=trace.get('input_origin', 'bounded_initial'),
                  live_attribution=('same_initial' if initial_match is True else 'uncertain_initial_divergence'),
                  routing=dict(status='unavailable'), necessity=unavailable('missing_frozen_inputs'),
                  model_wording_differs=[c['text'] for c in _claims(off_row)] != [c['text'] for c in _claims(bounded_row)],
                  publication_filtered_claim_indexes=(((bounded_row.get('source_run') or {}).get('verification') or {})
                                                      .get('comparison_binding') or {}).get('rejected_claim_indexes'))
    question = bounded_row.get('user_input')
    selected, candidate_ids = trace.get('initial_evidence_ids'), trace.get('initial_candidate_ids')
    if (not question or off_row.get('user_input') != question or not isinstance(selected, list)
            or not isinstance(candidate_ids, list)):
        return report
    initial_ids = list(dict.fromkeys([*candidate_ids, *selected]))
    ledger, parents = trace.get('ledger'), trace.get('parent_by_child')
    block_ends = trace.get('source_block_ends') or {}
    try:
        config = RetrievalConfig.model_validate(bounded_row['config']['retrieval'])
        spec = SimpleNamespace(question=question, config=config, engine=bounded_row['config'].get('engine', 'agent-v1'))
        exported = _replay_evidence(bounded_row, set(initial_ids))
        initial = {eid: exported[eid] for eid in initial_ids}
        if initial_match is True:
            other = _replay_evidence(off_row, set(initial_ids))
            fields = ('excerpt', 'spans', 'document_id', 'document_sha256', 'document_version_id',
                      'content_revision_id', 'kb_id', 'index_revision')
            if any(any(getattr(initial[eid], k) != getattr(other[eid], k) for k in fields) for eid in initial):
                raise ValueError('frozen_initial_source_mismatch')
        initial_originals = list(_replay_originals(initial.values(), block_ends))
        if ledger is None and comparison_targets(question, {}, initial_originals)[0] != 'not_comparison':
            raise ValueError('missing_frozen_comparison_ledger')
        sides = assess_coverage(question, ledger or {}, selected,
                                [x for x in initial_originals if initial[x[0]].origin != 'parent' or x[0] in selected])
    except (KeyError, TypeError, ValueError) as exc:
        report['routing']['reason'] = str(exc)
        return report

    pool = dict(initial)

    class FrozenContext(QueryContext):
        def parents_for(self, evidence):
            if not config.parent_context:
                return {}
            if parents is None or any(item.evidence_id not in parents for item in evidence):
                raise ValueError('missing_frozen_parent_mapping')
            ids = {item.evidence_id: parents[item.evidence_id] for item in evidence if parents[item.evidence_id]}
            pool.update(_replay_evidence(bounded_row, set(ids.values()) - pool.keys()))
            pairs = {eid: pool[pid] for eid, pid in ids.items()}
            if any(not same_parent_source(pairs[e.evidence_id], e) for e in evidence if e.evidence_id in pairs):
                raise ValueError('frozen_parent_source_mismatch')
            return pairs

        def persist(self, evidence, bundle):
            pass

    selector = FrozenContext(SimpleNamespace(spec=spec), None, 'bounded')
    state = dict(context={'evidence_ids': selected}, evidence=[p.model_dump() for p in initial.values()],
                 agent_state={'ledger': ledger or {}})

    def coverage(current, current_ledger):
        from workbench.domain.contracts import Evidence

        chosen = current['context']['evidence_ids']
        items = [Evidence.model_validate(e) for e in current['evidence']
                 if e['origin'] != 'parent' or e['evidence_id'] in chosen]
        return assess_coverage(question, current_ledger, chosen, _replay_originals(items, block_ends))

    def snapshot(current, current_sides):
        bundle = current['context']
        return dict(selected_ids=bundle['evidence_ids'], sent_text_hash=bundle.get('sent_text_hash'), sides=current_sides)

    report['routing'] = dict(status='replayed', initial_candidate_ids=candidate_ids,
                             source_boundaries='frozen_block_ends' if block_ends else 'visible_interior_only',
                             initial=snapshot(state, sides))
    try:
        if sides[0]['comparison_kind'] == 'not_comparison':
            route = 'not_comparison'
        elif any(s['status'] == 'unknown' for s in sides):
            route = 'unknown'
        else:
            reselected = any(s['status'] == 'candidate_only' for s in sides)
            if reselected:
                state = {**state, **selector.reselect(state, sides)}
                sides = coverage(state, ledger or {})
            statuses = sorted(s['status'] for s in sides)
            route = ('supplement_eligible' if statuses == ['missing', 'selected'] else 'reselected' if reselected
                     else 'no_supported_side' if 'missing' in statuses else 'covered')
        report['routing'].update(route=route, without_receipt=snapshot(state, sides))
    except (KeyError, TypeError, ValueError) as exc:
        report['routing'].update(status='unavailable', reason=str(exc))
        return report
    if trace.get('tool_call_id') and route in {'unknown', 'not_comparison', 'no_supported_side'}:
        report['necessity'] = unavailable('supplement_route_not_reproduced')
        return report
    if route != 'supplement_eligible' or not trace.get('tool_call_id'):
        report['necessity'] = dict(status='inapplicable', reason='no_eligible_supplement', necessary_claims=[])
        return report
    if not _claims(bounded_row):
        report['necessity'] = dict(status='inapplicable', reason='no_published_claims', necessary_claims=[])
        return report

    missing = next(s for s in sides if s['status'] == 'missing')
    try:
        actual_initial_sides = (trace.get('coverage') or {}).get('sides')
        expected_initial_sides = report['routing']['initial']['sides']
        if actual_initial_sides is not None:
            def side_status(entries):
                return [(s['task_id'], s['status'], s.get('evidence_id')) for s in entries]

            if side_status(actual_initial_sides) != side_status(expected_initial_sides):
                raise ValueError('initial_coverage_does_not_match_export')
        receipt = _replay_receipt(bounded_row, trace, missing)
        hits = [RetrievalHit.model_validate(hit) for hit in receipt['hits']]
        if ['E' + hit.chunk_id for hit in hits] != receipt['evidence_ids']:
            raise ValueError('receipt_candidate_order_mismatch')
        pool.update(_replay_evidence(bounded_row, set(receipt['evidence_ids']) - initial.keys()))
        if any((hit.kb_id, hit.index_revision) != (pool[eid].kb_id, pool[eid].index_revision)
               for eid, hit in zip(receipt['evidence_ids'], hits)):
            raise ValueError('receipt_source_scope_mismatch')
        ranked = [('E' + item['chunk_id'], item) for item in fuse(hits, config.rrf_k)]
        new_ids = [eid for eid, _ in ranked if eid not in initial]
        if any(s.block_id not in block_ends for eid in [*initial_ids, *new_ids] for s in pool[eid].spans
               if s.extraction_method == 'original_text'):
            raise ValueError('missing_frozen_block_boundaries')
        augmented_ledger = {**(ledger or {}), 'actions': [*(ledger or {}).get('actions', []),
            {'name': 'search_text', 'task_id': missing['task_id'], 'status': receipt['status'],
             'comparison_version': missing.get('version'), 'tool_call_id': receipt['tool_call_id'],
             'evidence_ids': receipt['evidence_ids']}]}
        new_evidence = [pool[eid].model_copy(update={'retrieved_by': hit['channels'], 'graph_paths': hit['graph_paths']})
                        for eid, hit in ranked if eid not in initial]
        augmented = {**state, 'evidence': [*state['evidence'], *(e.model_dump() for e in new_evidence)],
                     'agent_state': {'ledger': augmented_ledger}}
        augmented.update(selector.reselect(augmented, coverage(augmented, augmented_ledger)))
        actual = bounded_row['source_run']['context_bundle']
        replayed = augmented['context']
        if (replayed['evidence_ids'] != actual['evidence_ids']
                or (actual.get('sent_text_hash') and replayed.get('sent_text_hash') != actual['sent_text_hash'])):
            raise ValueError('supplement_context_does_not_match_export')
        supplemented = coverage(augmented, augmented_ledger)
        verification = bounded_row['source_run']['verification']
        draft = Answer(status=bounded_row['status'], claims=_claims(bounded_row)).model_dump()
        without, with_receipt = (bind_comparison_answer({**current, 'draft': draft, 'verification': verification},
                                                         observed)['draft']
                                 for current, observed in ((state, sides), (augmented, supplemented)))
        validate_citations(Answer.model_validate(without), state['context']['evidence_ids'])
        validate_citations(Answer.model_validate(with_receipt), augmented['context']['evidence_ids'])
        recorded = trace.get('new_quotes') or []

        def quote_key(side):
            span = side.get('span') or {}
            return [side.get(k) for k in ('evidence_id', 'quote', 'source_version')] + [
                span.get(k) for k in ('block_id', 'start', 'end')]

        pre_receipt_sources = [*initial.values(), *selector.parents_for(
            [item for item in initial.values() if item.origin != 'parent' and item.chunk_id]).values()]
        new_sources = [s for s in supplemented if s['status'] == 'selected' and s['task_id'] == missing['task_id']
                       and s['evidence_id'] in new_ids and not any(s['quote'] in item.excerpt for item in pre_receipt_sources)]
        if any(quote_key(s) not in [quote_key(q) for q in recorded] for s in new_sources):
            raise ValueError('supplement_quote_does_not_match_frozen_span')
        annotated = (annotation or {}).get('sides', [])
        necessary = []
        for i, claim in enumerate(draft['claims']):
            sources = [s for s in new_sources if s['evidence_id'] in claim['citations']]
            if sources and claim not in without['claims'] and claim in with_receipt['claims']:
                matches = any(a.get('quote') and a['quote'] in s['quote']
                              and a.get('document_id') == pool[s['evidence_id']].document_id
                              and a.get('version_id') == pool[s['evidence_id']].document_version_id
                              and a.get('sha256') == pool[s['evidence_id']].document_sha256
                              for a in annotated for s in sources)
                necessary.append(dict(claim_index=i, claim=claim, sources=sources,
                                      matches_preannotation=matches if annotated else None))
        report['necessity'] = dict(status='replayed', context_budget=config.context_tokens, claims=draft['claims'],
                                   without_receipt={**snapshot(state, sides), 'draft': without},
                                   with_receipt={**snapshot(augmented, supplemented), 'draft': with_receipt},
                                   necessary_claims=necessary)
    except (KeyError, TypeError, ValueError) as exc:
        report['necessity'] = unavailable(str(exc))
    return report


def attest_runtime(role, snapshot):
    """Call inside the isolated, initialized API or query worker, before serving."""
    snapshot = snapshot.resolve()
    modules = {}
    for name, module in tuple(sys.modules.items()):
        if not (name.startswith('workbench.') or name.split('.')[0].startswith('graphrag')) or not getattr(module, '__file__', None):
            continue
        file = Path(module.__file__).resolve()
        if not file.is_relative_to(snapshot):
            raise ValueError('module_outside_variant_snapshot_' + name)
        modules[name] = {'path': str(file.relative_to(snapshot)), 'sha256': sha(file.read_bytes())}
    required = {
        'api': {'workbench.api.chat', 'workbench.app'},
        'worker': {'workbench.agent.workflow', 'workbench.workers.celery_app'},
    }
    if not required[role] <= modules.keys():
        raise ValueError('service_has_not_loaded_role_modules')
    source_hash = identity(source_files(snapshot))
    if source_hash != os.environ['EVIDENCE_UPGRADE_SOURCE']:
        raise ValueError('startup_snapshot_mismatch')
    return {
        'role': role,
        'snapshot': str(snapshot),
        'modules': modules,
        'source_hash': source_hash,
        'instance': os.environ['EVIDENCE_UPGRADE_INSTANCE'],
        'pid': os.getpid(),
        'starttime': Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19],
        'database': sha(os.environ['WORKBENCH_DATABASE_URL']),
        'broker': sha(os.environ['WORKBENCH_REDIS_URL']),
    }


def verify_runtime(runtime, snapshot, digest, registered_runtime_hash=None):
    """Bind the listener and worker to the snapshot loaded inside each live process."""
    url = urlsplit(runtime['base_url'])
    if (
        url.scheme != 'http'
        or url.hostname != '127.0.0.1'
        or not url.port
        or url.path
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        raise ValueError('isolated_loopback_service_required')
    if runtime['api']['pid'] == runtime['worker']['pid']:
        raise ValueError('distinct_api_and_worker_required')
    for role in ('api', 'worker'):
        record = runtime[role]
        process = Path('/proc') / str(int(record['pid']))
        start = (process / 'stat').read_text().rsplit(')', 1)[1].split()[19]
        env = dict(
            line.split(b'=', 1) for line in (process / 'environ').read_bytes().split(b'\0') if b'=' in line
        )
        if (
            start != record['starttime']
            or (process / 'cwd').resolve() != snapshot
            or record['source_hash'] != digest
            or record['snapshot'] != str(snapshot)
            or record['role'] != role
            or env.get(b'EVIDENCE_UPGRADE_INSTANCE') != runtime['instance'].encode()
            or env.get(b'EVIDENCE_UPGRADE_SOURCE') != digest.encode()
            or sha(env.get(b'WORKBENCH_DATABASE_URL', b'')) != runtime['database']
            or sha(env.get(b'WORKBENCH_REDIS_URL', b'')) != runtime['broker']
            or record['instance'] != runtime['instance']
            or record['database'] != runtime['database']
            or record['broker'] != runtime['broker']
        ):
            raise ValueError('live_' + role + '_identity_mismatch')
        required = (
            {'workbench.api.chat', 'workbench.app'}
            if role == 'api'
            else {'workbench.agent.workflow', 'workbench.workers.celery_app'}
        )
        if not required <= record['modules'].keys():
            raise ValueError('missing_loaded_module_' + role)
        for name, target in record['modules'].items():
            file = (snapshot / target['path']).resolve()
            module_path = name.replace('.', '/')
            if (not file.is_relative_to(snapshot)
                    or not (str(file).endswith('/' + module_path + '.py')
                            or str(file).endswith('/' + module_path + '/__init__.py'))
                    or sha(file.read_bytes()) != target['sha256']):
                raise ValueError('loaded_module_changed_' + name)
        if role == 'api':
            address = '0100007F:' + format(url.port, '04X')
            sockets = {
                line.split()[9]
                for line in (process / 'net/tcp').read_text().splitlines()[1:]
                if line.split()[1] == address and line.split()[3] == '0A'
            }
            if not any(
                os.readlink(fd) in {'socket:[' + inode + ']' for inode in sockets}
                for fd in (process / 'fd').iterdir()
                if fd.is_symlink()
            ):
                raise ValueError('api_pid_does_not_own_listener')
    files = source_files(snapshot)
    if registered_runtime_hash and runtime_files_hash(snapshot, files) != registered_runtime_hash:
        raise ValueError('registered_runtime_files_changed')
    if identity(files) != digest:
        raise ValueError('approved_snapshot_changed')


def case_inputs(item, dataset, plan, historical, holdout):
    kind, cid = item['dataset'], item['case_id']
    manifest, cases, corpus = benchmark.load_dataset(dataset / kind)
    if cid not in holdout:
        case = next(c for c in cases if c['case_id'] == cid)
        if (
            case['question'] != historical[cid]['user_input']
            or case['reference_answer'] != historical[cid]['reference']
            or manifest['dataset_id'] != historical[cid]['dataset_id']
        ):
            raise ValueError('development_input_changed')
        return case, corpus, manifest['dataset_id'], plan['provided_document_ids'][kind][cid]
    entry = holdout[cid]
    library = plan['libraries'][kind]
    filenames = {s['document_id']: s['filename'] for s in library['sources']}
    doc_ids = {d['upload_filename']: d['doc_id'] for d in corpus}
    gold = [{'doc_id': doc_ids[filenames[s['document_id']]], 'fact': s['quote']} for s in entry['sides'] if not s.get('unavailable')
            and (not entry['document_ids'] or s['document_id'] in entry['document_ids'])]
    case = {
        'case_id': cid,
        'question': entry['question'],
        'reference_answer': entry['reference'],
        'reference_answers': [entry['reference']],
        'expected_status': entry['expected_status'],
        'gold_doc_ids': [g['doc_id'] for g in gold],
        'gold_evidence': gold,
        'human_reviewed': entry.get('human_reviewed') is True,
    }
    return case, corpus, manifest['dataset_id'], sorted(entry['document_ids'])


def run_case(client, args, item, plan, historical, judges, dataset, holdout, env):
    cid, kind = item['case_id'], item['dataset']
    case, corpus, dataset_id, document_ids = case_inputs(item, dataset, plan, historical, holdout)
    exemplar = historical.get(cid, next(iter(historical.values())))
    old_config = exemplar['config']
    library = plan['libraries'][kind]
    kb, revision = library['kb_id'], library['revision_id']

    def get(route):
        response = client.get(route)
        response.raise_for_status()
        return response.json()

    if get(f'/api/knowledge-bases/{kb}/indexes')['active_revision'] != revision:
        raise ValueError('frozen_index_changed')
    folder = args.output / 'cases' / kind / sha(cid)[:32]
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    policy = {
        'kb_id': kb,
        'config': old_config.get('requested_retrieval', old_config['retrieval']),
        'engine': plan['engine'],
        'agent_config': plan['agent_config'],
        'document_ids': document_ids,
        'source_manifest_id': plan['source_manifest_id'],
    }
    body = benchmark.request_body(case, policy, str(args.output))
    if args.variant == 'bounded':
        body['evidence_feedback'] = 'bounded'
    pointer = folder / 'run-map.json'
    if pointer.exists():
        run_id = json.loads(pointer.read_text())[cid]
    else:
        response = client.post('/api/runs', json=body)
        response.raise_for_status()
        run_id = response.json()['run_id']
        pilot.save(pointer, {cid: run_id})
    sample = folder / 'answers/samples.jsonl'
    if not sample.exists():
        deadline = time.monotonic() + plan['wait_seconds']
        while True:
            run = get('/api/runs/' + run_id)
            if run['status'] in benchmark.TERMINAL:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError('original_run_still_pending')
            time.sleep(1)
        benchmark.assert_run_integrity(run)
        benchmark.assert_engine_identity(run, policy)
        benchmark.assert_input_scope(run, policy)
        diagnostics = get(f'/api/runs/{run_id}/retrieval')
        row = benchmark.sample_from_run(case, run, diagnostics, corpus, dataset_id, 'Specialized')
        row['engine_validation'] = benchmark.assert_agent_trace(run, diagnostics)
        write(sample, [row], lines=True)
    (row,) = read_rows(sample)
    config = row['config']
    actual = config.get('requested_retrieval', config['retrieval'])
    audit = audit_saved_run(row)
    if (
        row['case_id'] != cid
        or row['user_input'] != case['question']
        or row['run_id'] != run_id
        or actual != policy['config']
        or row['scope']['revisions'] != {kb: revision}
        or config.get('evidence_feedback', 'off') != POLICIES[args.variant]
        or config['providers'] != old_config['providers']
        or config.get('request_policy') != old_config.get('request_policy')
        or row['reference'] != case['reference_answer']
        or audit['attempt_count_incomplete']
        or audit['conflicting_call_ids']
        or audit['http_attempts'] > plan['question_http_attempt_limit']
    ):
        raise ValueError('matched_answer_receipt_mismatch')
    pilot.assert_provider_health(row)
    _, (_, score_command) = pilot.rerun_commands(
        dataset / kind, folder, kb, revision, cid, plan['scoring_protocol'], plan['budget_policy']
    )
    if not (folder / 'scores/summary.json').exists():
        with (folder / 'scores.log').open('a') as log:
            subprocess.run(
                score_command, cwd=pilot.ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True
            )
    manifest = json.loads((folder / 'scores/manifest.json').read_text())
    if manifest['protocol_hash'] != judges.get(cid, next(iter(judges.values())))['protocol_hash'] or manifest[
        'samples_sha256'
    ] != sha(sample.read_bytes()):
        raise ValueError('matched_judge_protocol_mismatch')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--variant', choices=POLICIES)
    parser.add_argument('--batch', choices=['development', 'representative', 'holdout'], default='development')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--runtime', type=Path)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--operator')
    parser.add_argument('--answer-attempts', type=int, default=0)
    parser.add_argument('--judge-attempts', type=int, default=0)
    parser.add_argument('--holdout', type=Path)
    parser.add_argument('--approved-source-hash')
    parser.add_argument('--compare', type=Path, nargs=3, metavar=('FROZEN', 'P0', 'BOUNDED'))
    parser.add_argument('--registration', type=Path, help='Pre-registered group fingerprints and switches')
    parser.add_argument('--compare-pair', type=Path, nargs=2, metavar=('OFF', 'BOUNDED'))
    parser.add_argument('--reviews', type=Path, help='Offline adjudications keyed by case_id, variant and run_id')
    args = parser.parse_args(argv)
    registration = json.loads(args.registration.read_text()) if args.registration else None
    reviews = read_rows(args.reviews) if args.reviews else []
    if args.compare and args.compare_pair or args.reviews and not (args.compare or args.compare_pair):
        parser.error('select one comparison for offline adjudications')
    local = pilot.ROOT / '.local-tmp'
    baseline = local / 'eval20-agent-v5'
    dataset = local / 'rag-evaluation-small100-20261113'
    if args.resume:
        if not args.execute or not (args.output / 'state.json').is_file():
            parser.error('resume requires a previously started execution')
        output_path(args.output / 'resume.guard', local, baseline)
        if not args.output.resolve().is_relative_to(local) or args.output.resolve() == local:
            parser.error('resume output must be inside local-tmp')
    else:
        args.output = output_path(args.output, local, baseline)
    args.output = args.output.resolve()
    state, rows, judges = load_plan(baseline)
    if args.compare or args.compare_pair:
        if args.execute or args.resume:
            parser.error('comparison reads completed batches')
        result = (compare_pair(args.compare_pair, registration, reviews) if args.compare_pair
                  else compare_outputs(args.compare, rows, reviews, registration))
        args.output.mkdir(parents=True, mode=0o700)
        write(args.output / 'comparison.json', result)
        return
    if not args.variant:
        parser.error('--variant required')
    plan = state['plan']
    holdout = []
    holdout_hash = None
    if args.batch == 'holdout':
        if not args.holdout:
            parser.error('--holdout is required for the holdout batch')
        raw = args.holdout.read_bytes()
        holdout = validate_holdout(json.loads(raw), rows, plan, dataset)
        holdout_hash = sha(raw)
        if registration and registration['design'] == 'paired':
            if registration.get('holdout_sha256') != holdout_hash:
                raise ValueError('holdout_differs_from_preregistration')
            validate_calibration(holdout)
    cases = batch_cases(plan, args.batch, holdout)
    frozen_manifest = json.loads((local / 'evidence-upgrade-20261119/workspace-before.json').read_text())[
        'tracked_and_untracked_sha256'
    ]
    frozen = {
        p: h
        for p, h in frozen_manifest.items()
        if p.startswith(('workbench/', 'scripts/')) and (p.endswith(('.py', '.sh')) or 'models/tokenizers' in p)
    }
    if identity(frozen) != state['source_fingerprint']:
        raise ValueError('historical_source_manifest_mismatch')
    digest = None
    if args.snapshot:
        args.snapshot = args.snapshot.resolve()
        files = source_files(args.snapshot)
        digest = identity(files)
        runtime_hash = runtime_files_hash(args.snapshot, files)
        if not registration or registration.get('design') != 'paired':
            verify_variant(args.variant, files, frozen)
        check_registration(registration, args.variant, digest, runtime_hash)
    expected = {
        'variant': args.variant,
        'source_hash': digest,
        'snapshot': str(args.snapshot) if args.snapshot else None,
        'evidence_feedback': POLICIES[args.variant],
        'frozen_state_sha256': sha((baseline / 'state.json').read_bytes()),
        'batch': args.batch,
        'cases': cases,
        'source_manifest_id': plan['source_manifest_id'],
        'holdout_sha256': holdout_hash,
        'holdout': holdout,
        'operator': args.operator,
        'protocol_hash': next(iter(judges.values()))['protocol_hash'],
        'answer_attempt_ceiling': len(cases) * plan['question_http_attempt_limit'],
        'judge_attempt_ceiling': len(cases) * plan['judge_per_case'],
    }
    if args.snapshot:
        expected.update(runtime_files_hash=runtime_hash, registration_hash=identity(registration))
    if not args.execute:
        if args.runtime:
            if not digest:
                parser.error('live runtime preflight requires a registered snapshot')
            verify_runtime(json.loads(args.runtime.read_text()), args.snapshot, digest, runtime_hash)
        print(
            json.dumps(
                {**expected, 'mode': 'preflight_only_zero_model_calls', 'snapshot_verified': bool(digest),
                 'live_runtime_verified': bool(args.runtime)},
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    if (
        not digest
        or not args.runtime
        or args.approved_source_hash != digest
        or not args.operator
        or args.answer_attempts < expected['answer_attempt_ceiling']
        or args.judge_attempts < expected['judge_attempt_ceiling']
    ):
        raise ValueError('execute_requires_approved_snapshot_authenticated_operator_and_selected_batch_budgets')
    execute(args, plan, expected, rows, judges, dataset, holdout)


def execute(args, plan, expected, rows, judges, dataset, holdout):
    import httpx
    from workbench.evaluation.judge_provider import judge_configuration
    from workbench.models.providers import ProviderConfig
    from workbench.storage.database import Database

    env = dict(os.environ)
    runtime = json.loads(args.runtime.read_text())
    verify_runtime(runtime, args.snapshot, expected['source_hash'], expected['runtime_files_hash'])
    if (
        not env.get('RAG_BENCH_SESSION')
        or sha(env.get('WORKBENCH_DATABASE_URL', '')) != runtime['database']
        or sha(env.get('WORKBENCH_REDIS_URL', '')) != runtime['broker']
    ):
        raise ValueError('runtime_environment_or_session_mismatch')
    database = Database(env['WORKBENCH_DATABASE_URL'])
    try:
        pilot.verify_rerun_sources(database, plan, Path(env['WORKBENCH_ASSET_ROOT']).resolve())
    finally:
        database.engine.dispose()
    for row in rows.values():
        for role, key in row['config']['providers'].items():
            provider = ProviderConfig.from_env(role)
            provider.validate_ready()
            if provider.key != key:
                raise ValueError('frozen_answer_provider_mismatch')
    judge = judge_configuration(env)
    for manifest in judges.values():
        if any(manifest['protocol']['judge'].get(k) != v for k, v in judge.items() if k != 'credentials_file'):
            raise ValueError('frozen_judge_provider_mismatch')
    expected.update(database=runtime['database'], broker=runtime['broker'])
    entries = {x['case_id']: x for x in holdout}
    with httpx.Client(
        base_url=runtime['base_url'],
        cookies={'graphrag_session': env['RAG_BENCH_SESSION']},
        headers={'X-Requested-With': 'GraphRAG'},
        trust_env=False,
        timeout=30,
    ) as client:
        response = client.get('/api/session')
        response.raise_for_status()
        if response.json()['id'] != args.operator:
            raise ValueError('authenticated_operator_mismatch')
        args.output.mkdir(parents=True, mode=0o700, exist_ok=args.resume)
        with (args.output / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.resume:
                if json.loads((args.output / 'state.json').read_text()) != expected:
                    raise ValueError('resume_identity_mismatch')
            else:
                write(args.output / 'state.json', expected)
            runtime_record = args.output / f'runtime-{runtime["api"]["pid"]}-{runtime["api"]["starttime"]}.json'
            if not runtime_record.exists():
                write(runtime_record, runtime)
            for item in expected['cases']:
                verify_runtime(runtime, args.snapshot, expected['source_hash'], expected['runtime_files_hash'])
                run_case(client, args, item, plan, rows, judges, dataset, entries, env)
                save_feedback_events(database, args.output, item)
                verify_runtime(runtime, args.snapshot, expected['source_hash'], expected['runtime_files_hash'])
            _, (saved, scores, attempts) = _load_outputs(args.output)
            report = compare_batches(saved, saved, scores, scores)
            pilot.save(
                args.output / 'summary.json',
                {
                    'cases': len(saved),
                    'statuses': dict(Counter(r['status'] for r in saved)),
                    'metrics': {k: v['new'] for k, v in report['metrics'].items()},
                    'answer_http_attempts': sum(audit_saved_run(r)['http_attempts'] for r in saved),
                    'judge_http_attempts': sum(attempts.values()),
                },
            )


if __name__ == '__main__':
    main()
