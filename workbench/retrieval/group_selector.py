"""Atomic AND support / OR alternatives, marginal coverage with one token counter."""
import hashlib
import re
from workbench.domain.contracts import ContextBundle
from workbench.retrieval.context import source_text
from workbench.domain.knowledge import EvidenceGroup
from workbench.ingestion.chunking import ChunkingConfig


def covers(parent, child):
    if parent.source_kind != "text" or child.source_kind != "text":
        return parent.evidence_id == child.evidence_id
    return (parent.document_version_id==child.document_version_id
            and parent.content_revision_id==child.content_revision_id
            and all(any(a.block_id==b.block_id and a.start<=b.start and a.end>=b.end for a in parent.spans) for b in child.spans))


def text_options(evidence):
    """Hydrated original sources compete independently of structured assertions."""
    return [EvidenceGroup(id='text:'+e.evidence_id, items=['text:'+e.evidence_id],
                          alternatives=[[e.evidence_id]], kind='text') for e in evidence
            if e.source_kind != 'derived']


def complete_group_ids(groups, selected_ids, evidence_by_id):
    return {g.id for g in groups if g.applicability != 'incompatible' and any(
        all(eid in evidence_by_id and any(s in evidence_by_id and
            (s == eid or covers(evidence_by_id[s], evidence_by_id[eid]))
            for s in selected_ids) for eid in alt) for alt in g.alternatives)}


def render_selected(selected,groups,by_id):
    navigation=[]
    # Path order is navigation only; actual claim support is always the original excerpts.
    navigation_groups=sorted((g for g in groups if g.path),key=lambda g:(g.score,g.id))[:40]
    complete=complete_group_ids(navigation_groups,selected,by_id)
    for group in navigation_groups:
        if group.id not in complete:continue
        for alternative in group.alternatives:
            mapped=[]
            for eid in alternative:
                if eid not in by_id: break
                replacement=next((s for s in selected if s==eid or covers(by_id[s],by_id[eid])),None)
                if replacement is None:break
                mapped.append(replacement)
            else:
                navigation.append('来源路径导航（关联不等于逻辑蕴含）: '+' → '.join(dict.fromkeys(mapped)))
                break
    units='\n'.join(f'[{eid}] {by_id[eid].document_name}\n{source_text(by_id[eid])}\n' for eid in selected)
    return ('\n'.join(navigation)+'\n\n' if navigation else '')+units

def same_parent_source(parent, child):
    return (bool(child.spans and parent.spans)
            and (parent.kb_id, parent.index_revision, parent.document_id) ==
                (child.kb_id, child.index_revision, child.document_id)
            and covers(parent, child))


def original_spans(item):
    offset = 0
    for span in item.spans:
        length = span.end - span.start
        text = item.excerpt[offset:offset + length]
        if span.extraction_method == 'original_text' and len(text) == length:
            yield item.evidence_id, span.model_dump(), text
        offset += length + 2


def _baseline_parent_condition(question, parent, leaf):
    """Preserve the original off/observe selector's versioned reset criterion."""
    from workbench.agent.evidence_coverage import CLAUSE_BREAK, FAULT, OBJECT, RESET, VERSION, unique_matches

    versions = unique_matches(VERSION, question)
    objects = unique_matches(OBJECT, question)
    faults = unique_matches(FAULT, question)
    leaf_versions = unique_matches(VERSION, leaf.excerpt)
    if (not re.search(r'\b(compare|difference|versus|vs\.?|compared)\b|相比|比较|对比|区别|差异', question, re.I)
            or not RESET.search(question) or len(versions) != 2 or len(objects) != 1 or len(faults) != 1
            or len(leaf_versions) != 1 or leaf_versions[0] not in versions):
        return False
    terms = [objects[0], faults[0], leaf_versions[0]]
    anchors = re.compile('|'.join(re.escape(term) for term in terms), re.I)
    predicate = re.compile(r'\b(?:reset|clearing|clear|restore|restoration)\s+(?:requires?|must|only if|after)\s+'
                           r'|(?:复位|解除|恢复)(?:操作)?(?:必须|需要|须|仅可在|只能在)', re.I)
    value = re.compile(r'(?:an?\s+)?(?:\d+(?:\.\d+)?\s*(?:-\s*)?(?:seconds?|minutes?|hours?|ms\b|秒|分钟|小时)'
                       r'|(?:holding|hold|waiting|wait|observing|observe|pressing|press|closing|close|opening|open)\b'
                       r'|保持|等待|观察|按下|关闭|打开)', re.I)

    def supports(item):
        for _, _, text in original_spans(item):
            for sentence in re.findall(r'(?:[^.!?。！？;；\n]|\.(?=\d))+[.!?。！？;；]?', text):
                if re.search(r'\b(?:unknown|unspecified|might|not known|not specified|does not require)\b|未说明|不明确|可能|不需要', sentence, re.I):
                    continue
                for clause in CLAUSE_BREAK.split(sentence):
                    match = predicate.search(clause)
                    if (match and value.match(clause, match.end())
                            and re.fullmatch(r'(?:[\s:：()（）/—-]|\b(?:for|the|in|on|version|fault|code)\b|对于|版本|故障码|在|的)*',
                                             anchors.sub(' ', clause[:match.start()]), re.I)
                            and all(unique_matches(pattern, clause) == [term] for pattern, term in zip((OBJECT, FAULT, VERSION), terms))):
                        return True
        return False
    return supports(parent) and not supports(leaf)


def provides_comparison_condition(question, parent, leaf, ledger=None):
    from workbench.agent.evidence_coverage import assess_coverage, contains

    if ledger is None:
        return _baseline_parent_condition(question, parent, leaf)
    parent_sides = assess_coverage(question, ledger, [], list(original_spans(parent)))
    leaf_sides = assess_coverage(question, ledger or {}, [], list(original_spans(leaf)))
    return any(p['status'] == 'candidate_only' and not l['evidence_id']
               and contains(leaf.excerpt, p['object'])
               and (not p['version'] or contains(leaf.excerpt, p['version']))
               for p, l in zip(parent_sides, leaf_sides))


def relation_navigation(evidence):
    """Admit source-bound directed routes only as navigation between originals."""
    by_chunk = {item.chunk_id: item for item in evidence if item.chunk_id}
    routes, records = {}, {}
    for item in evidence:
        for path in item.graph_paths:
            if path.get('kind') != 'relational_flow_path' or not path.get('association_only'):
                continue
            gid = path.get('group_id')
            edges = path.get('edges') or []
            if not gid or gid in routes or not edges:
                continue
            if (any(edge.get('kind') != 'RELATION' or not edge.get('sources') for edge in edges)
                    or any(left['target'] != right['source'] for left, right in zip(edges, edges[1:]))
                    or len({e['business_version'] for e in edges if e.get('business_version')}) > 1):
                continue
            chunks = list(dict.fromkeys(cid for edge in edges for cid in edge['sources']))
            if (set(chunks) != set(path.get('sources', ()))
                    or any(cid not in by_chunk or (by_chunk[cid].kb_id, by_chunk[cid].index_revision)
                           != (item.kb_id, item.index_revision) for cid in chunks)):
                continue
            sources = [by_chunk[cid].evidence_id for cid in chunks]
            edge_ids = [edge['id'] for edge in edges]
            routes[gid] = EvidenceGroup(id=gid, kind='relation_navigation', items=edge_ids,
                                        path=edge_ids, alternatives=[sources], score=path.get('score') or 1)
            records[gid] = {'path_id': gid, 'association_only': True, 'sources': sources, 'edges': [
                {'id': edge['id'], 'source': edge['source'], 'target': edge['target'],
                 'predicate': edge.get('predicate'), 'business_version': edge.get('business_version'),
                 'evidence_ids': [by_chunk[cid].evidence_id for cid in edge['sources']]} for edge in edges]}
    return list(routes.values()), records


def select_groups(evidence, groups, budget, strategy, parents=None, budget_unit='strategy_default', relevance=None, task_membership=None, task_order=None, *, prioritize_tasks=False, parent_alternatives=False, question=None, relation_paths=True, comparison_ledger=None):
    evidence=list({e.evidence_id:e for e in evidence}.values())
    parents=parents or {}
    by_id={e.evidence_id:e for e in [*evidence,*parents.values()]}
    if budget_unit not in {'strategy_default','utf8_bytes'}:raise ValueError('invalid_context_budget_unit')
    class ByteCounter:
        def count(self,text):return len(text.encode())
    counter=ByteCounter() if budget_unit=='utf8_bytes' else ChunkingConfig()
    routes, path_records = relation_navigation(evidence) if relation_paths and strategy == 'task_path_coverage' else ([], {})
    render_groups = [*groups, *routes]
    ids=[]; covered=set(); tasks=set(); trace=[]; omitted=[]
    from functools import lru_cache
    @lru_cache(maxsize=512)
    def count(text):
        return counter.count(text)
    def render(selected):
        return cached_render(tuple(selected))
    @lru_cache(maxsize=512)
    def cached_render(selected):
        return render_selected(selected,render_groups,by_id)
    relevance = relevance if relevance is not None else {e.evidence_id:1/(rank+1) for rank,e in enumerate(evidence,1)}
    task_membership = task_membership or {}
    task_order = task_order or []
    covered_tasks = set()
    pending=[*groups,*text_options(evidence)]
    while pending:
        options=[]
        for g in pending:
            if g.applicability=='incompatible': continue
            for alternative in g.alternatives:
                if not set(alternative)<=by_id.keys(): continue
                proposal=list(ids)
                for eid in alternative:
                    if eid not in proposal and not any(covers(by_id[s],by_id[eid]) for s in proposal): proposal.append(eid)
                cost=count(render(proposal))
                if cost>budget: continue
                if proposal == ids: continue
                marginal=max(1,cost-count(render(ids)))
                new_sources=[eid for eid in alternative if not any(s==eid or covers(by_id[s],by_id[eid]) for s in ids)]
                scores=[relevance.get(eid,0) for eid in new_sources]
                membership=set().union(*(task_membership.get(eid,set()) for eid in new_sources))
                options.append((max(scores,default=0),sum(scores)/max(len(scores),1),marginal,g.id,g,proposal,cost,membership))
        if not options: break
        # First global anchor, then one feasible group per genuine task in topology order.
        eligible=options
        if ids or prioritize_tasks:
            for task in task_order:
                if task in covered_tasks: continue
                matching=[o for o in options if task in o[7]]
                if matching:
                    eligible=matching;break
        chosen_option=min(eligible,key=lambda x:(-x[0],-x[1],x[2],x[3]))
        _,_,_,_,chosen,proposal,cost,membership=chosen_option
        covered_tasks.update(membership)
        contributed = [eid for eid in proposal if eid not in ids]
        ids=proposal; covered.update(chosen.items);tasks.add(chosen.task_id)
        trace.append({'group_id':chosen.id,'kind':chosen.kind,'items':chosen.items,'sources':chosen.alternatives,
                      'tokens_after':cost,'incremental_tokens':chosen_option[2],
                      'complete_structured_group_ids':sorted(complete_group_ids(render_groups, ids, by_id)),'relevance':chosen_option[0],'task_membership':sorted(membership),'applicability':chosen.applicability,'path':chosen.path})
        if prioritize_tasks:
            trace[-1]['selected_sources'] = [
                {'evidence_id': eid, 'task_membership': sorted(task_membership.get(eid, ())),
                 'spans': [span.model_dump() for span in by_id[eid].spans]}
                for eid in contributed
            ]
        pending=[g for g in pending if g.id!=chosen.id]
    for g in pending:
        omitted.append({'evidence_id':g.id,'reason':'incomplete_or_budget_or_no_marginal_coverage','alternatives':g.alternatives})
    if strategy == 'task_path_coverage' and question:
        for leaf_id, parent in parents.items():
            leaf = by_id.get(leaf_id)
            if not leaf or not same_parent_source(parent, leaf):
                continue
            eligible = parent_alternatives and provides_comparison_condition(question, parent, leaf, comparison_ledger)
            proposal = ids
            replaced = []
            if eligible and leaf_id in ids and parent.evidence_id not in ids:
                replaced = [eid for eid in ids if same_parent_source(parent, by_id[eid])]
                proposal = [eid for eid in ids if eid not in replaced]
                proposal.insert(ids.index(replaced[0]), parent.evidence_id)
            selected = proposal != ids and count(render(proposal)) <= budget
            parent_sources = []
            if selected:
                ids = proposal
                if prioritize_tasks:
                    parent_tasks = set().union(*(task_membership.get(eid, ()) for eid in replaced))
                    parent_sources.append({'evidence_id': parent.evidence_id, 'task_membership': sorted(parent_tasks),
                                           'retrieved_leaf_ids': replaced, 'spans': [s.model_dump() for s in parent.spans]})
                    for previous in trace:
                        if 'selected_sources' in previous:
                            previous['selected_sources'] = [item for item in previous['selected_sources']
                                                            if item['evidence_id'] not in replaced]
            trace.append({'kind': 'parent_alternative', **({'selected_sources': parent_sources} if parent_sources else {}),
                          'leaf_id': leaf_id,
                          'parent_id': parent.evidence_id, 'available': True,
                          'eligible': eligible, 'selected': selected or parent.evidence_id in ids,
                          'replaced_leaf_ids': replaced if selected else [],
                          'leaf_spans': [span.model_dump() for span in leaf.spans],
                          'tokens_after': count(render(ids))})
    if prioritize_tasks:
        omitted.extend({'task_id': task, 'reason': 'task_evidence_not_selected'}
                       for task in task_order if task not in covered_tasks)
    complete_paths = complete_group_ids(routes, ids, by_id)
    path_status = [{**record, 'complete_in_context': gid in complete_paths}
                   for gid, record in path_records.items()]
    text=render(ids)
    return ContextBundle(evidence_ids=ids,additions=[eid for eid in ids if by_id[eid].origin in {'parent','adjacent'}],
        omitted=omitted,sent_text=text,sent_text_hash=hashlib.sha256(text.encode()).hexdigest(),
        estimated_tokens=count(text),token_budget=budget,
        estimation='utf8_bytes_upper_bound' if budget_unit=='utf8_bytes' else 'bge-m3-tokenizer_exact_proxy_not_generator_tokens',renderer='source-path-groups-v3',selection_trace=trace,
        graph_path_status=path_status, candidate_order=[e.chunk_id or e.evidence_id for e in evidence])


def prioritize_task_sources(evidence, membership, order):
    """One original source per reachable task before the remaining fused order."""
    priority = []
    covered = set()
    for task in order:
        if task in covered:
            continue
        candidate = next((item for item in evidence if task in membership.get(item.evidence_id, ())), None)
        if candidate is not None:
            priority.append(candidate)
            covered.update(membership[candidate.evidence_id])
    first = {item.evidence_id for item in priority}
    return [*priority, *(item for item in evidence if item.evidence_id not in first)]


def annotate_selection(bundle, evidence, parents, membership, order):
    by_id = {item.evidence_id: item for item in [*parents.values(), *evidence]}
    trace, covered = [], set()
    for eid in bundle.evidence_ids:
        item = by_id[eid]
        leaf_ids = [leaf for leaf, parent in parents.items()
                    if parent.evidence_id == eid and leaf in by_id and same_parent_source(parent, by_id[leaf])]
        tasks = sorted(set().union(*(membership.get(key, ()) for key in [eid, *leaf_ids])))
        covered.update(tasks)
        trace.append({'kind': 'source', 'sources': [[eid]], 'task_membership': tasks,
                      'selected_sources': [{'evidence_id': eid, 'task_membership': tasks,
                                            'retrieved_leaf_ids': leaf_ids,
                                            'spans': [span.model_dump() for span in item.spans]}]})
    omitted = [{'task_id': task, 'reason': 'task_evidence_not_selected'} for task in order if task not in covered]
    return bundle.model_copy(update={'selection_trace': trace, 'omitted': [*bundle.omitted, *omitted]})


def task_evidence_map(hits, ledger, task_plan):
    """Only actual task-specific retrieval and still-present accepted citations."""
    tasks={t['task_id'] for t in (task_plan or {}).get('tasks',[])}
    present={'E'+h['chunk_id'] for h in hits}
    result={}
    for hit in hits:
        task=hit.get('subquestion_id')
        if task in tasks:result.setdefault('E'+hit['chunk_id'],set()).add(task)
    for task,finding in (ledger or {}).items():
        if task not in tasks or finding.get('status')!='supported' or not finding.get('value') or not finding.get('quotes'):continue
        for eid in finding.get('citations',[]):
            if eid in present:result.setdefault(eid,set()).add(task)
    return result


def task_topology(task_plan):
    tasks={t['task_id']:t for t in (task_plan or {}).get('tasks',[])}
    result=[];active=set()
    def visit(key):
        if key in active or key not in tasks:raise ValueError('invalid_task_dependency')
        if key in result:return
        active.add(key)
        for dependency in tasks[key].get('depends_on',[]):visit(dependency)
        active.remove(key);result.append(key)
    for key in tasks:visit(key)
    return result



def agent_task_selection(ledger, candidate_ids, *, question=None):
    """Use completed actions, intersected with sources reauthorized this turn."""
    from workbench.agent.task_graph import TaskPlan

    actions = ledger.get('actions', [])
    task_rows = ledger.get('tasks') or []
    if not task_rows and any(action.get('task_id') == 'original' and action.get('tool_call_id') for action in actions):
        task_rows = [{'task_id': 'original', 'question_template': 'original'}]
    try:
        tasks = TaskPlan.model_validate({'tasks': task_rows})
    except ValueError:
        return {}, []
    order = task_topology(tasks.model_dump())
    if order == ['original'] and question:
        from workbench.agent.evidence_coverage import assess_coverage

        # Version sides are deterministic children of an implicit original task.
        # Keep a side only when a scoped feedback receipt actually names it.
        sides = {(s['task_id'], s['version']) for s in assess_coverage(question, ledger, [], [])
                 if s['status'] == 'missing'}
        order.extend(dict.fromkeys(a['task_id'] for a in actions if a.get('tool_call_id')
                                   and a.get('status') in {'ok', 'partial'}
                                   and (a.get('task_id'), a.get('comparison_version')) in sides))
    members = {}
    for action in actions:
        task_id = action.get('task_id')
        if task_id not in order or action.get('status') not in {'ok', 'partial'}:
            continue
        for eid in candidate_ids.intersection(action.get('evidence_ids') or ()):
            members.setdefault(eid, set()).add(task_id)
    return members, order
