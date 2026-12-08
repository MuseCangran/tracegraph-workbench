"""Offline paired replay with original spans and a frozen supplement receipt."""

from copy import deepcopy

import pytest

from workbench.evaluation import evidence_upgrade_launch as launch


@pytest.fixture
def frozen_pair():
    question = 'Compare PUMP-A V2.0 and V2.1 E17 reset conditions.'
    texts = {
        'Eold': 'PUMP-A V2.0 E17 reset requires a 20 second hold.',
        'Enew': 'PUMP-A V2.1 E17 reset requires a 60 second observation.',
    }

    def evidence(eid):
        quote = texts[eid]
        return dict(evidence_id=eid, chunk_id=eid[1:], document_id='doc', document_name='manual.txt',
                    kb_id='kb', index_revision='index', document_version_id='edition',
                    content_revision_id='blocks', document_sha256='d' * 64, excerpt=quote,
                    retrieval_text=quote, retrieved_by=['bm25'], spans=[dict(block_id=eid, start=0,
                        end=len(quote), locator={}, kind='paragraph', extraction_method='original_text')])

    def row(eids, events):
        claims = [{'text': texts[eid], 'citations': [eid]} for eid in eids]
        return dict(case_id='q', user_input=question, status='answered' if len(eids) == 2 else 'partial',
                    citations=eids, scope=dict(revisions={'kb': 'index'}, document_ids=['doc'],
                        allowed_chunk_ids=['old', 'new']), config=dict(engine='agent-v1',
                        retrieval=dict(context_tokens=512, selection_strategy='legacy', parent_context=False)),
                    source_run=dict(context_bundle=dict(evidence_ids=eids, candidate_order=[e[1:] for e in eids]),
                                    verification=dict(final_claims=claims)),
                    raw_retrieval=dict(evidence=[evidence(eid) for eid in eids], execution_events=events))

    hit = dict(query_id='query', round=2, kb_id='kb', index_revision='index', chunk_id='new',
               rank=1, score=1.0, elapsed_ms=1.0, config_fingerprint='frozen')
    receipt = dict(tool_call_id='tool', operation_id='op', tool='search_text', status='ok', admitted=True,
                   hits=[dict(hit, channel='bm25'), dict(hit, channel='dense')], evidence_ids=['Enew', 'Enew'])
    events = [dict(kind='tool_started', payload={**receipt, 'arguments': {'task_id': 'original:V2.1'}}),
              dict(kind='tool_result', payload=receipt)]
    off, bounded = row(['Eold'], []), row(['Eold', 'Enew'], events)
    trace = dict(initial_match=True, initial_evidence_ids=['Eold'], initial_candidate_ids=['Eold'], ledger={},
                 supplemental_evidence_ids=['Enew', 'Enew'], tool_call_id='tool',
                 source_block_ends={eid: len(quote) for eid, quote in texts.items()},
                 new_quotes=[dict(evidence_id='Enew', quote=texts['Enew'],
                                  span={'block_id': 'Enew', 'start': 0, 'end': len(texts['Enew'])},
                                  source_version={'document_version_id': 'edition', 'content_revision_id': 'blocks',
                                                  'index_revision': 'index'})])
    return off, bounded, trace


@pytest.mark.parametrize('match', [True, False])
def test_upgrade_evaluation_replays_necessity_on_identical_frozen_inputs(frozen_pair, match):
    off, bounded, trace = frozen_pair
    report = launch.replay_counterfactual(off, bounded, {**trace, 'initial_match': match}, {})
    assert report['routing']['route'] == 'supplement_eligible'
    assert report['initial_match'] is match
    assert report['live_attribution'] == ('same_initial' if match else 'uncertain_initial_divergence')
    replay = report['necessity']
    assert replay['status'] == 'replayed'
    assert replay['without_receipt']['selected_ids'] == ['Eold']
    assert set(replay['with_receipt']['selected_ids']) == {'Eold', 'Enew'}
    assert [item['claim_index'] for item in replay['necessary_claims']] == [1]
    assert replay['necessary_claims'][0]['sources'][0]['evidence_id'] == 'Enew'
    assert replay['context_budget'] == 512


def test_upgrade_evaluation_checks_a_candidate_only_side_before_receipt(frozen_pair):
    off, bounded, trace = frozen_pair
    trace['initial_candidate_ids'].append('Enew')
    off['raw_retrieval']['evidence'].append(bounded['raw_retrieval']['evidence'][1])
    report = launch.replay_counterfactual(off, bounded, trace, {})
    assert report['routing']['route'] == 'reselected'
    assert report['routing']['without_receipt']['selected_ids'] == ['Eold', 'Enew']
    assert report['necessity']['necessary_claims'] == []


@pytest.mark.parametrize('corruption', ['scope', 'receipt', 'span', 'parent_map', 'missing_hits', 'sent_context'])
def test_upgrade_evaluation_refuses_unverifiable_counterfactual(frozen_pair, corruption):
    off, bounded, trace = deepcopy(frozen_pair)
    if corruption == 'scope':
        bounded['scope']['allowed_chunk_ids'] = ['old']
    elif corruption == 'receipt':
        bounded['raw_retrieval']['execution_events'][1]['payload']['admitted'] = False
    elif corruption == 'span':
        trace['new_quotes'][0]['span']['start'] += 1
    elif corruption == 'parent_map':
        bounded['config']['retrieval']['parent_context'] = True
        off['config']['retrieval']['parent_context'] = True
    elif corruption == 'missing_hits':
        del bounded['raw_retrieval']['execution_events'][1]['payload']['hits']
    else:
        bounded['source_run']['context_bundle']['sent_text_hash'] = 'changed'
    report = launch.replay_counterfactual(off, bounded, trace, {})
    assert report['necessity']['status'] == 'unavailable'
    assert report['necessity']['necessary_claims'] == []
