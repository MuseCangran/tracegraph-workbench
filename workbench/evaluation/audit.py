"""Offline diagnostics for immutable saved runs; never calls providers."""
from collections import Counter


def audit_saved_run(row: dict) -> dict:
    raw = row.get('raw_retrieval') or {}
    source = row.get('source_run') or {}
    gold = {g['doc_id'] for g in row.get('gold_evidence', [])}
    mapping = row.get('document_ids', {})
    evidence = raw.get('evidence', [])
    order = row.get('candidate_order') or source.get('context_bundle', {}).get('candidate_order', [])
    by_key = {key: e for e in evidence for key in (e.get('evidence_id'), e.get('chunk_id')) if key}
    ranked = [by_key[key] for key in order if key in by_key]
    candidate_docs = {mapping.get(e.get('document_name')) for e in evidence}
    context_docs = set(row.get('context_doc_ids', []))
    calls = {}; duplicates = []; conflicts = []
    for n, call in enumerate((row.get('usage') or {}).get('calls', [])):
        key = call.get('id') or 'missing-id:'+str(n)
        if key in calls:
            duplicates.append(key)
            if calls[key] != call: conflicts.append(key)
        else: calls[key] = call
    roles = {}; attempts = 0; incomplete = False
    for call in calls.values():
        count = call.get('attempts')
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            incomplete = True; count = 0
        attempts += count
        role = roles.setdefault(call.get('purpose', 'unknown'), {'http_attempts':0, 'total_tokens':0, 'unknown_usage':0})
        role['http_attempts'] += count
        usage = call.get('usage') or {}
        if isinstance(usage.get('total_tokens'), (int, float)):role['total_tokens'] += usage['total_tokens']
        else:role['unknown_usage'] += 1
    verdict = source.get('verification') or {}
    verdict = verdict.get('result', verdict)
    return {'case_id':row.get('case_id'), 'status':row.get('status'),
        'candidate_gold_recall':len(gold & candidate_docs)/len(gold) if gold and mapping else None,
        'context_gold_recall':len(gold & context_docs)/len(gold) if gold else None,
        'gold_candidate_ranks':[n for n,e in enumerate(ranked,1) if mapping.get(e.get('document_name')) in gold],
        'supported_refusal_review':row.get('status')=='refused' and verdict.get('supported') is True and not verdict.get('unsupported_claims'),
        'legacy_missing_classification':'unclassified' if verdict.get('missing') else None,
        'http_attempts':attempts, 'attempt_count_incomplete':incomplete, 'roles':roles,
        'duplicate_call_ids':duplicates, 'conflicting_call_ids':conflicts,
        'unknown_call_ids':[key for key,c in calls.items() if c.get('status') in {'response_unknown','unknown','started'}],
        # Availability is not migration authorization: hashes still need validation.
        'reusable_call_ids':[key for key,c in calls.items() if c.get('status')=='received' and c.get('response') is not None and key not in conflicts],
        'stop_reason':source.get('stop_reason'),
        'event_counts':dict(Counter(e.get('kind') for e in raw.get('execution_events', [])))}


def audit_index_sources(blocks, chunks, artifact) -> dict:
    """Check exact block intervals; semantic boundary alerts are review candidates."""
    import re
    by_id = {b['id']:b for b in blocks}
    intervals = {key:[] for key in by_id}; invalid=[]; boundaries=[]
    for chunk in chunks:
        if chunk.get('role','leaf') != 'leaf':continue
        for span in chunk.get('source_spans',[]):
            key=span['block_id']; start=span['start']; end=span['end']
            if key not in by_id or not 0 <= start < end <= len(by_id[key]['text']):
                invalid.append({'chunk_id':chunk['id'],'span':span});continue
            intervals[key].append((start,end))
            text=by_id[key]['text']
            for pos in (start,end):
                if 0 < pos < len(text):
                    excerpt=text[max(0,pos-100):pos+100]
                    if by_id[key].get('kind')=='table' or re.search(r'\b(not|except|unless|only|if|without)\b|否|除非|仅|不',excerpt,re.I):
                        boundaries.append({'chunk_id':chunk['id'],'block_id':key,'offset':pos,'reason':'table_or_qualifier_boundary_candidate'})
    missing=[]; overlap=0
    for key,spans in intervals.items():
        cursor=0
        for start,end in sorted(spans):
            if start>cursor:missing.append({'block_id':key,'start':cursor,'end':start})
            overlap += max(0,min(cursor,end)-start)
            cursor=max(cursor,end)
        if cursor<len(by_id[key]['text']):missing.append({'block_id':key,'start':cursor,'end':len(by_id[key]['text'])})
    props=artifact.get('propositions',[])
    return {'uncovered_characters':sum(s['end']-s['start'] for s in missing), 'uncovered_spans':missing,
        'overlap_characters':overlap,'invalid_spans':invalid,'boundary_candidates':boundaries,
        'proven_semantic_loss':None,'propositions':len(props),
        'multi_source_propositions':sum(len(p.get('source_ids',[]))>1 for p in props),
        'blocks_without_heading':sum(not b.get('heading_path') for b in blocks)}


def audit_graph_connectivity(artifact, projection) -> dict:
    names={}
    for entity in artifact.get('entities',[]):
        key=entity['name'].strip().casefold()+'|'+entity.get('type','')
        names.setdefault(key,[]).append(entity['id'])
    return {'same_name_type_ids':{k:v for k,v in names.items() if len(v)>1},
        'source_only_propositions':sum(not p.get('entities') for p in artifact.get('propositions',[])),
        'cross_document_identity_proven':False,
        'projection_nodes':len(projection.get('nodes',[])), 'projection_edges':len(projection.get('edges',[]))}


def audit_frozen_batch(rows: list[dict], judge_attempts: dict[str, int]) -> dict:
    """Recount saved attempts and selection records from the per-case inputs."""
    case_ids = {row['case_id'] for row in rows}
    if len(case_ids) != len(rows) or case_ids != judge_attempts.keys():
        raise ValueError('frozen_case_set_mismatch')
    calls = [audit_saved_run(row) for row in rows]
    if any(call['attempt_count_incomplete'] or call['conflicting_call_ids'] for call in calls):
        raise ValueError('frozen_answer_attempt_count_incomplete')
    traces = [
        ((row.get('source_run') or {}).get('context_bundle') or {}).get('selection_trace', [])
        for row in rows
    ]
    return {
        'unique_cases': len(case_ids),
        'statuses': dict(Counter(row['status'] for row in rows)),
        'answer_http_attempts': sum(call['http_attempts'] for call in calls),
        'judge_http_attempts': sum(judge_attempts.values()),
        'cases_with_trace': sum(bool(trace) for trace in traces),
        'selection_records': sum(map(len, traces)),
        'records_with_membership': sum(bool(item.get('task_membership')) for trace in traces for item in trace),
    }
