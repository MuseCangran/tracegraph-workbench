"""Saved input replay only: no provider, database, services or network dependencies."""
import argparse
import json
from pathlib import Path
from workbench.domain.contracts import Evidence
from workbench.domain.knowledge import Fact
from workbench.agent.answer_parser import parse_answer_items
from workbench.agent.claim_review import verification_input
from workbench.agent.source_verifier import conflict_candidates, claim_diagnostics, semantic_diagnostics
from workbench.retrieval.group_selector import select_groups, complete_group_ids, task_evidence_map, task_topology
from workbench.retrieval.specialized import groups_for


def replay_saved_sample(row, frozen_inputs):
    exact=frozen_inputs.get('request_replay')
    if exact is not None:
        from workbench.evaluation.request_replay import rebuild_verification_request
        rebuilt=rebuild_verification_request(exact,{})
        return {'case_id':row['case_id'],'exact_request_status':rebuilt['status'],
                'checkpoint_id':rebuilt.get('checkpoint_id'),'exact_state':rebuilt.get('state'),
                'v3_proposed_inputs':[rebuilt['payload']] if rebuilt['status']=='available' else [],
                'reason':rebuilt.get('reason'),'v3_authorized':False,'new_model_calls':0}
    raw=row['raw_retrieval'];old=row['source_run'].get('context_bundle') or {}
    evs=[Evidence.model_validate({k:v for k,v in e.items() if k in Evidence.model_fields}) for e in raw.get('evidence',[])]
    by={e.evidence_id:e for e in evs};chunks={e.chunk_id:e for e in evs}
    ordered=[chunks[cid] for cid in old.get('candidate_order',[]) if cid in chunks]
    if not old.get('candidate_order'):ordered=[e for e in evs if e.evidence_id in old.get('evidence_ids',[])]
    events=raw.get('execution_events',[])
    task_plan=next((e['payload'] for e in reversed(events) if e['kind']=='task_plan'),{})
    ledger=next((e['payload'].get('ledger',{}) for e in reversed(events) if e['kind']=='task_assessment'),{})
    hits=[h for event in raw.get('raw_events',[]) for h in event.get('hits',[])]
    groups=groups_for(ordered)
    bundle=select_groups(ordered,groups,old.get('token_budget',6000),'task_path_coverage',
        budget_unit='utf8_bytes' if old.get('estimation')=='utf8_bytes_upper_bound' else 'strategy_default',
        task_membership=task_evidence_map(hits,ledger,task_plan),task_order=task_topology(task_plan))
    parsers=[];inputs=[]
    selected_chunks={by[eid].chunk_id for eid in old.get('evidence_ids',[]) if eid in by}
    facts=[Fact.model_validate(f) for f in frozen_inputs.get('facts',[]) if set(f['source_ids'])&selected_chunks]
    selected=[by[eid] for eid in old.get('evidence_ids',[]) if eid in by]
    for call in frozen_inputs.get('calls',[]):
        if call['purpose'] not in {'answer','answer_structure','answer_repair'}:continue
        response=call.get('response') or call.get('replay_response') or {}
        choices=response.get('choices') or []
        if not choices:
            parsers.append({'purpose':call['purpose'],'unavailable':'no_received_response','status':call.get('status')});continue
        content=choices[0].get('content',choices[0].get('message',{}).get('content'))
        try:parsed=parse_answer_items(content,set(old.get('evidence_ids',[])),repair_envelope=call['purpose']=='answer_repair')
        except (ValueError,TypeError):
            parsers.append({'purpose':call['purpose'],'error':'invalid_envelope'});continue
        parsers.append({'purpose':call['purpose'],'valid_claims':len(parsed.answer.claims),
                        'source_indexes':parsed.source_indexes,'item_errors':parsed.item_errors})
        inputs.append(verification_input(row['user_input'],parsed.answer,{e.evidence_id:e for e in selected},
            semantic_diagnostics(facts,selected)))
    gold=[]
    for g in row.get('gold_evidence',[]):
        doc=lambda eid:Path(by[eid].document_name).stem==g['doc_id']
        fact=g.get('fact')
        quote=lambda eid: bool(fact) and ' '.join(fact.split()).casefold() in ' '.join(by[eid].excerpt.split()).casefold()
        previous=[eid for eid in old.get('evidence_ids',[]) if eid in by];current=bundle.evidence_ids
        gold.append({'doc_id':g['doc_id'],'old_document':any(doc(e) for e in previous),'new_document':any(doc(e) for e in current),
            'old_quote':any(doc(e) and quote(e) for e in previous) if fact else None,
            'new_quote':any(doc(e) and quote(e) for e in current) if fact else None,
            'fact_span_availability':'document_only_unavailable' if not fact else 'exact_normalized_substring_audit'})
    return {'case_id':row['case_id'],'old_context':old,'new_context':bundle.model_dump(),'parser':parsers,
            **semantic_diagnostics(facts,selected),'v3_proposed_inputs':inputs,
            'complete_group_ids':sorted(complete_group_ids(groups,bundle.evidence_ids,by)),
            'source_integrity':all(by[eid].evidence_id==eid and by[eid].excerpt for eid in bundle.evidence_ids),
            'gold_audit_only':gold,'v3_authorized':False,'new_model_calls':0,
            'note':'Selection/parser/diagnostic input only; old verifier responses never authorize V3.'}


def selection_ablation(row):
    """Pair the saved reranker permutations and change only the parent experiment."""
    from workbench.retrieval.group_selector import same_parent_source

    case_id = row['case_id']
    raw = row['raw_retrieval']
    reranked = next((event['payload'] for event in reversed(raw.get('execution_events', []))
                     if event['kind'] == 'reranked'), None)
    if not reranked:
        return {'case_id': case_id, 'status': 'unreplayable', 'reason': 'missing_rerank_order'}
    before, after = reranked.get('input_ids', []), reranked.get('output_ids', [])
    by_id = {item['evidence_id']: Evidence.model_validate({k: v for k, v in item.items() if k in Evidence.model_fields})
             for item in raw['evidence']}
    if (not before or len(before) != len(set(before)) or len(before) != len(after)
            or set(before) != set(after) or not set(before) <= by_id.keys()):
        return {'case_id': case_id, 'status': 'unreplayable', 'reason': 'incomplete_rerank_permutation'}
    context = row['source_run']['context_bundle']
    budget = context['token_budget']
    budget_unit = 'utf8_bytes' if context['estimation'] == 'utf8_bytes_upper_bound' else 'strategy_default'
    leaves = [by_id[eid] for eid in before]
    pool = [item for item in by_id.values() if item.origin == 'parent']
    parents = {}
    for leaf in leaves:
        matches = [parent for parent in pool if same_parent_source(parent, leaf)]
        if matches:
            parents[leaf.evidence_id] = min(matches, key=lambda item: (len(item.excerpt), item.evidence_id))
    agent = next((event['payload'] for event in reversed(raw.get('execution_events', []))
                  if event['kind'] == 'agent_state'), {})
    from workbench.retrieval.group_selector import agent_task_selection
    membership, order = agent_task_selection(agent.get('ledger', {}), set(before))
    lossless = bool((row.get('config', {}).get('retrieval') or {}).get('budget_policy'))
    variants = []
    for rerank, ranked in ((False, before), (True, after)):
        ranked_evidence = [by_id[eid] for eid in ranked]
        groups = groups_for(ranked_evidence, lossless=lossless)
        without_parent = None
        for enabled in (False, True):
            bundle = select_groups(ranked_evidence, groups, budget, 'task_path_coverage', parents,
                budget_unit=budget_unit, task_membership=membership, task_order=order, prioritize_tasks=True,
                parent_alternatives=enabled, question=row['user_input'])
            if not enabled:
                without_parent = bundle.evidence_ids
            gold = []
            for reference in row.get('gold_evidence', []):
                selected = [eid for eid in bundle.evidence_ids
                            if Path(by_id[eid].document_name).stem == reference['doc_id']]
                fact = reference.get('fact')
                gold.append({'document_id': reference['doc_id'], 'document_evidence_ids': selected,
                             'fact_span_status': 'exact_quote' if fact else 'document_only',
                             'quote_evidence_ids': [
                                 eid for eid in selected if ' '.join(fact.split()).casefold()
                                 in ' '.join(by_id[eid].excerpt.split()).casefold()
                             ] if fact else None})
            variants.append({'rerank': rerank, 'parent_alternatives': enabled,
                'leaf_order': ranked, 'budget': budget, 'budget_unit': budget_unit,
                'context_cost': bundle.estimated_tokens, 'selected_evidence_ids': bundle.evidence_ids,
                'parents': [r for r in bundle.selection_trace if r['kind'] == 'parent_alternative'],
                'dropped_sources': [eid for eid in without_parent if eid not in bundle.evidence_ids
                    and not any(same_parent_source(by_id[current], by_id[eid]) for current in bundle.evidence_ids)],
                'gold': gold})
    return {'case_id': case_id, 'status': 'replayed', 'variants': variants}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--baseline',type=Path,required=True)
    p.add_argument('--frozen-inputs',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args(argv)
    import socket
    def denied(*a,**kw):raise RuntimeError('offline_replay_network_forbidden')
    socket.socket=denied;socket.create_connection=denied
    results=[]
    for path in sorted(args.baseline.glob('cases/*/*/answers/samples.jsonl')):
        for line in path.read_text().splitlines():
            row=json.loads(line);frozen=json.loads((args.frozen_inputs/(row['case_id']+'.json')).read_text())
            results.append(replay_saved_sample(row,frozen));print('replayed '+row['case_id'],flush=True)
    if len(results)!=20 or len({r['case_id'] for r in results})!=20:raise ValueError('fixed20_required')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps({'new_model_calls':0,'cases':results},ensure_ascii=False,indent=2))


if __name__=='__main__':main()
