"""Frozen evidence ablations with versioned, reversible source coordinates."""
import pytest

from workbench.evaluation import harness_replay
from workbench.tests.test_specialized import ev


@pytest.mark.parametrize('repeat_only', [False, True])
def test_upgrade_selection_ablation_parent_rerank_matrix(repeat_only):
    old = ev('old', 'PUMP-A V2.0 E17 reset requires holding the switch for 20 seconds.')
    leaf_text = 'PUMP-A V2.1 E17 reset uses the switch.'
    new = ev('new', leaf_text)
    necessary = 'PUMP-A V2.1 E17 reset requires a 60 second observation.'
    parent_text = leaf_text + ('\n' + necessary if not repeat_only else '')
    parent = ev('parent', parent_text, origin='parent').model_copy(update={
        'spans': [new.spans[0].model_copy(update={'end': len(parent_text)})],
    })
    row = {
        'case_id': 'versions', 'user_input': 'Compare PUMP-A E17 reset in V2.0 and V2.1',
        'source_run': {'context_bundle': {'token_budget': 330, 'estimation': 'utf8_bytes_upper_bound'}},
        'raw_retrieval': {
            'evidence': [e.model_dump() for e in [old, new, parent]],
            'execution_events': [{'kind': 'reranked', 'payload': {
                'input_ids': ['Eold', 'Enew'], 'output_ids': ['Enew', 'Eold']}}],
        },
        'gold_evidence': [{'doc_id': 'synthetic', 'fact': old.excerpt},
                          {'doc_id': 'synthetic', 'fact': necessary}],
    }
    result = harness_replay.selection_ablation(row)
    assert result['status'] == 'replayed'
    assert len(result['variants']) == 4
    for variant in result['variants']:
        assert set(variant['leaf_order']) == {'Eold', 'Enew'} and variant['budget'] == 330
        assert variant['leaf_order'][0] == ('Enew' if variant['rerank'] else 'Eold')
        parent_status = variant['parents'][0]
        expect_parent = variant['parent_alternatives'] and not repeat_only
        assert parent_status['available']
        assert parent_status['eligible'] == parent_status['selected'] == expect_parent
        assert bool(variant['gold'][1]['quote_evidence_ids']) == expect_parent
        assert variant['gold'][0]['quote_evidence_ids'] == ['Eold']
        assert variant['dropped_sources'] == []
        assert variant['context_cost'] <= variant['budget']
        if expect_parent:
            assert parent_status['leaf_spans'][0]['block_id'] == 'new'


def test_upgrade_selection_ablation_missing_rank_is_unreplayable():
    assert harness_replay.selection_ablation({
        'case_id': 'missing', 'raw_retrieval': {'execution_events': []},
    }) == {'case_id': 'missing', 'status': 'unreplayable', 'reason': 'missing_rerank_order'}


def test_upgrade_selection_ablation_graph_support_equal_budget():
    from workbench.graph.algorithms import flow_paths
    from workbench.retrieval.group_selector import select_groups
    from workbench.retrieval.specialized import groups_for

    sources = [ev('one', 'Version 3.2: Pump requires relay.'),
               ev('two', 'Version 3.2: Relay requires fuse.')]
    edges = [
        {'id': 'ab', 'source': 'pump', 'target': 'relay', 'kind': 'RELATION',
         'sources': ['one'], 'weight': 1, 'business_version': '3.2'},
        {'id': 'bc', 'source': 'relay', 'target': 'fuse', 'kind': 'RELATION',
         'sources': ['two'], 'weight': 1, 'business_version': '3.2'},
    ]
    paths, _ = flow_paths({'edges': edges}, {'pump', 'fuse'})
    assert len(paths) == 1 and len(paths[0]['edges']) == 2
    with_paths = [item.model_copy(update={'graph_paths': paths}) for item in sources]
    budget = 300
    graph = select_groups(with_paths, groups_for(with_paths), budget, 'task_path_coverage', budget_unit='utf8_bytes')
    text = select_groups(sources, [], budget, 'task_path_coverage', budget_unit='utf8_bytes')
    assert set(graph.evidence_ids) == set(text.evidence_ids) == {'Eone', 'Etwo'}
    assert graph.token_budget == text.token_budget
    assert all(item.excerpt in graph.sent_text and item.excerpt in text.sent_text for item in sources)
    assert all(item.spans[0].end - item.spans[0].start == len(item.excerpt) for item in sources)
    assert graph.estimated_tokens > text.estimated_tokens
    assert any(row['complete_structured_group_ids'] for row in graph.selection_trace)
    edges[1]['business_version'] = '3.3'
    assert not flow_paths({'edges': edges}, {'pump', 'fuse'})[0]
