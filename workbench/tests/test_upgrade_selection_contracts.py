"""Selection contracts at the enterprise and source-adapter boundaries."""
import json
from types import SimpleNamespace

import pytest

from workbench.agent.context import QueryContext
from workbench.agent.evidence_coverage import assess_coverage
from workbench.agent.workflow import run_query
from workbench.domain.contracts import RetrievalConfig
from workbench.tests.test_specialized import ev
from workbench.tests.test_upgrade_workflow import (
    action, comparison_sources, media_platform, query_case, submit_upgrade, support_verdict,
)


@pytest.mark.parametrize('specialized', [False, True])
def test_upgrade_task_membership_after_bounded_receipt(
        query_case, submit_upgrade, comparison_sources, specialized):
    case = query_case
    old, new = [comparison_sources[key][0] for key in ('old', 'new')]
    plan = {'tasks': [
        {'task_id': 'old', 'question_template': 'PUMP-A V2.0 E17 reset'},
        {'task_id': 'new', 'question_template': 'PUMP-A V2.1 E17 reset', 'depends_on': ['old']},
    ]}
    case.responses['agent_decision'] = [
        action('search_text', {'query': 'PUMP-A V2.0 E17 reset'}, 'old', plan=plan), action('answer')]
    config = {'context_tokens': 1000, 'context_budget_unit': 'utf8_bytes', 'parent_context': False}
    if specialized:
        config['selection_strategy'] = 'task_path_coverage'
    submit_upgrade[0]('Compare PUMP-A E17 reset in V2.0 and V2.1', config, evidence_feedback='bounded')
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    bundle = snapshot.run.context_bundle
    membership = {item['evidence_id']: item['task_membership'] for row in bundle['selection_trace']
                  for item in row.get('selected_sources', [])}
    assert membership == {old: ['old'], new: ['new']}
    assert not any(row.get('reason') == 'task_evidence_not_selected' for row in bundle['omitted'])
    calls = [e.payload for e in snapshot.events if e.kind == 'tool_started']
    ledger = [e.payload for e in snapshot.events if e.kind == 'agent_state'][-1]['ledger']
    assert [(a['task_id'], a['tool_call_id'], a['evidence_ids']) for a in ledger['actions']] == [
        ('old', calls[0]['tool_call_id'], [old]), ('new', calls[1]['tool_call_id'], [new])]


@pytest.mark.parametrize('suffix', ['.', '。', '？', ','])
@pytest.mark.parametrize('operation,expected', [
    ('reset requires a 60 second observation', 'selected'),
    ('reset is documented, but startup must wait 60 seconds', 'unknown'),
    ('reset is documented and startup must wait 60 seconds', 'unknown'),
    ('startup after reset must wait 60 seconds', 'unknown'),
    ('reset requires a key but startup requires a 60 second wait', 'unknown'),
    ('复位已在手册中说明，但启动必须等待60秒', 'unknown'),
    ('复位必须等待60秒', 'selected'),
])
def test_upgrade_coverage_observe_operation_and_version_boundaries(suffix, operation, expected):
    question = 'Compare PUMP-A E17 reset in V2.0 and V2.1' + suffix
    old = 'PUMP-A V2.0 E17 reset requires a 20 second hold.'
    new = 'PUMP-A V2.1 E17 ' + operation + '.'
    evidence = [(eid, {'block_id': eid, 'start': 6, 'end': 6 + len(quote)}, quote)
                for eid, quote in [('Eold', old), ('Enew', new)]]
    sides = assess_coverage(question, {}, ['Eold', 'Enew'], evidence)
    assert [(s['version'], s['status']) for s in sides] == [('V2.0', 'selected'), ('V2.1', expected)]
    if expected == 'selected':
        span = sides[1]['span']
        assert ('label ' + new)[span['start']:span['end']] == sides[1]['quote']
    else:
        assert sides[1]['quote'] is None and sides[1]['span'] is None


@pytest.mark.parametrize('enabled,unique', [(True, True), (True, False), (False, True)])
def test_upgrade_selection_ablation_production_parent(enabled, unique):
    old = ev('old', 'PUMP-A V2.0 E17 reset requires a 20 second hold.')
    leaf = ev('new', 'PUMP-A V2.1 E17 reset uses the switch.')
    extra = 'PUMP-A V2.1 E17 reset requires a 60 second observation.'
    text = leaf.excerpt + ('\n' + extra if unique else '')
    parent = ev('parent', text, origin='parent').model_copy(update={
        'spans': [leaf.spans[0].model_copy(update={'end': len(text)})]})
    config = RetrievalConfig(selection_strategy='task_path_coverage', context_budget_unit='utf8_bytes',
                             context_tokens=330, parent_context=enabled)
    spec = SimpleNamespace(engine='agent-v1', config=config, question='Compare PUMP-A E17 reset in V2.0 and V2.1')
    bundle = QueryContext(SimpleNamespace(spec=spec), None).select([old, leaf], {'Enew': parent}, {})
    assert set(bundle.evidence_ids) == {'Eold', 'Eparent' if enabled and unique else 'Enew'}
    (option,) = [row for row in bundle.selection_trace if row['kind'] == 'parent_alternative']
    assert option['available'] and option['eligible'] == option['selected'] == (enabled and unique)
    assert option['leaf_spans'] == [leaf.spans[0].model_dump()]


@pytest.mark.parametrize('second_version', ['3.2', '3.3'])
def test_upgrade_selection_ablation_live_path_adapter_and_citations(
        query_case, submit_upgrade, comparison_sources, monkeypatch, second_version):
    from workbench.domain.contracts import fingerprint, RetrievalHit
    from workbench.domain.knowledge import Binding, Entity, KnowledgeArtifact, Proposition, Relation
    from workbench.graph.specialized import project
    from workbench.retrieval import specialized
    from workbench.retrieval.lance import LanceStore
    from workbench.storage.schema import Chunk, ContentBlock, IndexRevision, RevisionKnowledge

    case = query_case
    evidence_ids = [comparison_sources[side][0] for side in ('old', 'new')]
    names = ['Pump', 'Relay', 'Fuse']
    props, relations, originals = [], [], {}
    with case.database.transaction() as db:
        for i, (eid, version) in enumerate(zip(evidence_ids, ['3.2', second_version])):
            left, right = names[i:i+2]
            quote = f'Version {version}: {left} requires {right}.'
            originals[eid] = quote
            chunk = db.get(Chunk, eid[1:])
            block = db.get(ContentBlock, chunk.source_spans[0]['block_id'])
            block.text = chunk.text = chunk.retrieval_text = quote
            chunk.source_spans = [{'block_id': block.id, 'start': 0, 'end': len(quote)}]
            binding = Binding(chunk_id=chunk.id, document_id=case.ids['doc'], block_id=block.id,
                              document_version_id=chunk.document_version_id, content_revision_id=chunk.content_revision_id,
                              start=0, end=len(quote), quote=quote)
            prop = Proposition(id=f'p{i}', text=quote, entities=[left, right], source_ids=[chunk.id],
                               extraction_hash='fixture', bindings=[binding])
            props.append(prop)
            relations.append(Relation(id=f'edge-{i}', source=left, target=right, predicate='requires',
                                      proposition_id=prop.id, source_ids=[chunk.id], business_version=version))
        artifact = KnowledgeArtifact(entities=[Entity(id=x, name=x, type='component', namespace='fixture')
                                              for x in names], relations=relations, propositions=props)
        projection = project(artifact)
        rid = case.ids['r1']
        digest = fingerprint(artifact.model_dump())
        db.add(RevisionKnowledge(revision_id=rid, payload=artifact.model_dump(), payload_hash=digest))
        revision = db.get(IndexRevision, rid)
        revision.manifest = {**revision.manifest, 'knowledge_hash': digest, 'projection_hash': fingerprint(projection),
                             'capabilities': ['text_hybrid', 'grounded_relations']}

    # Replace only the external stores. The production adapter constructs and scopes the actual paths.
    monkeypatch.setattr(specialized, 'GraphStore', lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(specialized, 'load', lambda *args: projection)

    def bm25(store, scope, query, config, vector, round):
        return [RetrievalHit(query_id=fingerprint(query), round=round, channel='bm25', kb_id=case.ids['kb'],
                             index_revision=rid, chunk_id=eid[1:], rank=i, score=1, elapsed_ms=0,
                             config_fingerprint=fingerprint(config.model_dump())) for i, eid in enumerate(evidence_ids, 1)]

    monkeypatch.setattr(LanceStore, 'search', bm25)
    runs = {}
    for enabled in [False, True]:
        actions = [action('search_text', {'query': 'Pump Fuse'})]
        if enabled:
            actions.append(action('search_graph', {'query': 'Pump Fuse'}, evidence_ids=[evidence_ids[0]],
                                  bound_terms=['Pump']))
        case.responses['agent_decision'] = [*actions, action('answer')]
        case.responses['answer'] = {'status': 'answered', 'claims': [
            {'text': quote, 'citations': [eid]} for eid, quote in originals.items()]}
        case.responses['verification'] = support_verdict(True)
        submit_upgrade[0]('Which directed requirements appear for Pump and Fuse?', {
            'graph_strategy': 'relational_path' if enabled else 'legacy', 'parent_context': False,
            'context_budget_unit': 'utf8_bytes', 'selection_strategy': 'task_path_coverage',
            'context_tokens': 1000, 'verify': True, 'projection_mode': 'full_cached',
        }, request_key=f'graph-{enabled}', agent_config={'profile': 'standard'})
        run_query(case.database, case.settings, case.run_id)
        snapshot = case.snapshot()
        runs[enabled] = snapshot.run.context_bundle
        assert snapshot.run.status == 'answered'
        assert set(snapshot.run.citations) == set(originals) == set(runs[enabled]['evidence_ids'])
        for eid, quote in originals.items():
            source = submit_upgrade[1].get(f'/api/runs/{case.run_id}/sources/{eid}')
            assert source.status_code == 200 and source.json()['excerpt'] == quote
            assert quote in runs[enabled]['sent_text']
        if enabled:
            paths = [path for e in snapshot.retrievals if e.channel == 'graph'
                     for hit in e.payload['hits'] for path in hit['graph_paths']
                     if path['kind'] == 'relational_flow_path' and len(path['edges']) == 2]
            assert bool(paths) == (second_version == '3.2')
            assert all(p['association_only'] for p in paths)
    assert runs[False]['token_budget'] == runs[True]['token_budget'] == 1000
    navigation = [p for p in runs[True]['graph_path_status'] if len(p['edges']) == 2]
    assert bool(navigation) == (second_version == '3.2')
    if navigation:
        assert runs[True]['estimated_tokens'] > runs[False]['estimated_tokens']
        assert [(e['source'], e['target'], e['evidence_ids']) for e in navigation[0]['edges']] == [
            ('Pump', 'Relay', [evidence_ids[0]]), ('Relay', 'Fuse', [evidence_ids[1]])]
        assert navigation[0]['association_only'] and navigation[0]['complete_in_context']
    print(json.dumps({'second_version': second_version, 'budget_bytes': runs[True]['token_budget'],
                      'graph_bytes': runs[True]['estimated_tokens'], 'text_bytes': runs[False]['estimated_tokens'],
                      'two_edge_routes': navigation, 'cited_originals': originals}, ensure_ascii=False))


def test_upgrade_task_membership_implicit_comparison_receipt(query_case, submit_upgrade, comparison_sources):
    case = query_case
    case.responses['agent_decision'] = [
        action('search_text', {'query': 'PUMP-A V2.0 E17 reset'}), action('answer')]
    submit_upgrade[0]('Compare PUMP-A E17 reset in V2.0 and V2.1.', {'parent_context': False},
                      evidence_feedback='bounded')
    run_query(case.database, case.settings, case.run_id)
    snapshot = case.snapshot()
    sources = [s for row in snapshot.run.context_bundle['selection_trace'] for s in row['selected_sources']]
    assert {s['evidence_id']: s['task_membership'] for s in sources} == {
        comparison_sources['old'][0]: ['original'], comparison_sources['new'][0]: ['original:V2.1']}


def test_upgrade_task_membership_legacy_budget_respects_task_order():
    new = ev('new', 'new ' * 45)
    old = ev('old', 'old ' * 45)
    config = RetrievalConfig(context_tokens=256, parent_context=False)
    spec = SimpleNamespace(engine='agent-v1', config=config, question='Compare the two sources.')
    ledger = {'tasks': [{'task_id': 'new', 'question_template': 'new', 'depends_on': ['old']},
                        {'task_id': 'old', 'question_template': 'old'}],
              'actions': [{'task_id': k, 'status': 'ok', 'evidence_ids': ['E' + k]} for k in ['old', 'new']]}
    bundle = QueryContext(SimpleNamespace(spec=spec), None).select([new, old], {}, {'agent_state': {'ledger': ledger}})
    assert bundle.evidence_ids == ['Eold']
    assert {'task_id': 'new', 'reason': 'task_evidence_not_selected'} in bundle.omitted
    spec.engine = 'legacy'
    legacy = QueryContext(SimpleNamespace(spec=spec), None).select([new, old], {}, {'agent_state': {'ledger': ledger}})
    assert legacy.evidence_ids == ['Enew'] and not legacy.selection_trace
