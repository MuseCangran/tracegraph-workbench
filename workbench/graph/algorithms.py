"""Bounded CPU graph algorithms; no graph path is a logical entailment."""
import math
import time
from collections import defaultdict, deque


def cosine(a, b):
    den = math.sqrt(sum(x*x for x in a) * sum(x*x for x in b))
    return sum(x*y for x,y in zip(a,b,strict=True)) / den if den else 0.0


def adjacency(projection, kinds=None):
    result = {n['id']: {} for n in projection['nodes'] if n['kind'] in {'entity','passage'}}
    for edge in projection['edges']:
        if kinds and edge['kind'] not in kinds:
            continue
        a,b = edge['source'],edge['target']
        if a in result and b in result:
            result[a][b] = result[a].get(b,0) + edge['weight']
            result[b][a] = result[b].get(a,0) + edge['weight']
    return result


def ppr(graph, seeds, damping=.75, max_iter=100, tolerance=1e-8, deadline=None):
    positive = {k:v for k,v in seeds.items() if k in graph and v>0 and math.isfinite(v)}
    total = sum(positive.values())
    if not total:
        return {}, {'iterations': 0, 'residual': 0.0, 'converged': True}
    reset = {k:positive.get(k,0)/total for k in graph}
    scores = dict(reset)
    for i in range(max_iter):
        if deadline and time.monotonic() > deadline:
            raise TimeoutError('ppr_deadline')
        nxt = {k:(1-damping)*v for k,v in reset.items()}
        for node, neighbors in graph.items():
            mass = damping * scores[node]
            degree = sum(neighbors.values())
            if degree:
                for other, w in neighbors.items():
                    nxt[other] += mass*w/degree
            else:
                for other, v in reset.items():
                    nxt[other] += mass*v
        residual = sum(abs(nxt[k]-scores[k]) for k in graph)
        scores = nxt
        if residual < tolerance:
            break
    return scores, {'iterations':i+1, 'residual':residual, 'converged':residual<tolerance}


def proposition_search(artifact, projection, candidates, vectors, query_vector, embed_paths=None,
                       beam=4, depth=3, passage_limit=40, deadline=None):
    graph = adjacency(projection, {'CO_OCCURS','CONTAINED_IN'})
    props = {p.id:p for p in artifact.propositions}
    initial = [pid for pid in candidates if pid in props][:20]
    seeds = {eid:1.0 for pid in initial for eid in props[pid].entities}
    exploration, trace1 = ppr(graph,seeds,.75,deadline=deadline)
    passages = sorted((n['id'] for n in projection['nodes'] if n['kind']=='passage' and exploration.get(n['id'],0)>0), key=lambda c:(-exploration.get(c,0),c))[:passage_limit]
    subprops = {pid:p for pid,p in props.items() if set(p.source_ids)&set(passages)}
    nodes = set(passages) | {e for p in subprops.values() for e in p.entities}
    subgraph = {n:{v:w for v,w in graph[n].items() if v in nodes} for n in nodes if n in graph}
    paths = [(pid,) for pid in initial if pid in subprops][:beam]
    all_paths = {p:0.0 for p in paths}
    precise_batches = 0
    for _ in range(depth-1):
        if deadline and time.monotonic()>deadline: raise TimeoutError('beam_deadline')
        expanded = set()
        for path in paths:
            connected = set(subprops[path[-1]].entities)
            for pid,p in subprops.items():
                if pid not in path and (connected&set(p.entities)):
                    expanded.add(path+(pid,))
        if not expanded: break
        def compatible(path):
            by_subject={}
            for fact in artifact.facts:
                if fact.proposition_id in path and fact.business_version:
                    by_subject.setdefault(fact.subject,set()).add(fact.business_version)
            return all(len(versions)<=1 for versions in by_subject.values())
        expanded={path for path in expanded if compatible(path)}
        if not expanded:break
        def approximate(path):
            vs=[vectors[p] for p in path]
            mean=[sum(col)/len(vs) for col in zip(*vs,strict=True)]
            return cosine(mean,query_vector)
        shortlist=sorted(expanded,key=lambda p:(-approximate(p),p))[:beam*2]
        scores={p:approximate(p) for p in shortlist}
        if embed_paths:
            precise=embed_paths([' '.join(subprops[pid].text for pid in p) for p in shortlist])
            if precise is not None:
                precise_batches+=1
                scores={p:cosine(v,query_vector) for p,v in zip(shortlist,precise,strict=True)}
        paths=sorted(shortlist,key=lambda p:(-scores[p],p))[:beam]
        all_paths.update({p:scores[p] for p in paths})
    refined={k:v/len(seeds) for k,v in seeds.items()} if seeds else {}
    for path,score in all_paths.items():
        for pid in path:
            for eid in props[pid].entities:
                refined[eid]=refined.get(eid,0)+max(score,0)/max(len(path),1)
    final,trace2=ppr(subgraph,refined,.45,deadline=deadline)
    ranked=sorted((c for c in passages if final.get(c,0)>0),key=lambda c:(-final.get(c,0),c))
    output=[{'propositions':list(p),'sources':list(dict.fromkeys(c for pid in p for c in props[pid].source_ids)),
             'score':score,'kind':'proposition_path','connected':all(set(props[a].entities)&set(props[b].entities) for a,b in zip(p,p[1:]))}
            for p,score in sorted(all_paths.items(),key=lambda x:(-x[1],x[0]))]
    return ranked,output,{'exploration':trace1,'exploitation':trace2,'passages':passages,'precise_embedding_batches':precise_batches,
                         'scoring':'concatenated_embedding' if precise_batches else 'mean_embedding_budget_fallback'}


def flow_paths(projection, seeds, alpha=.8, threshold=.05, max_hops=4, max_paths=40, deadline=None):
    """PathRAG equations 2–4, one resource update per node; bounded DAG traversal.

    Input is a directed, source-bound relation projection. Unlike author code's unrolled 3-hop routine, enforce pruning.
    """
    graph=defaultdict(list)
    for e in projection['edges']:
        if e['kind']=='RELATION' and e['sources'] and e.get('polarity', 'positive') == 'positive':
            graph[e['source']].append(e)
    result=[]; pruned=0; updates=0
    for start in sorted(set(seeds))[:8]:
        resources={start:1.0}; visited=set(); depth={start:0}; queue=deque([start]); admitted=defaultdict(list)
        while queue:
            if deadline and time.monotonic()>deadline: raise TimeoutError('flow_deadline')
            node=queue.popleft()
            if node in visited:continue
            visited.add(node);updates+=1
            degree=len(graph[node])
            if not degree or depth[node]>=max_hops or resources[node]/degree<threshold:
                pruned+=1;continue
            for edge in sorted(graph[node],key=lambda e:e['id']):
                other=edge['target']
                # Acyclic flow projection: accumulate all same-layer predecessors,
                # then process each node once; never recycle flow through a cycle.
                if other in visited or (other in depth and depth[other]<=depth[node]):continue
                resources[other]=resources.get(other,0)+alpha*resources[node]/degree
                admitted[node].append(edge)
                if other not in depth:
                    depth[other]=depth[node]+1;queue.append(other)
        paths=deque([(start,[])])
        expanded=0
        while paths and expanded<10000 and len(result)<max_paths*8:
            if deadline and time.monotonic()>deadline:raise TimeoutError('flow_deadline')
            node,path=paths.popleft();expanded+=1
            if path and node in seeds and node!=start:
                result.append({'edges':path,'sources':list(dict.fromkeys(s for e in path for s in e['sources'])),
                    'score':(1+sum(resources[e['target']] for e in path))/(len(path)+1),'kind':'relational_flow_path'})
            if len(path)<max_hops:
                for edge in admitted[node]:
                    proposed=path+[edge]
                    versions={e.get('business_version') for e in proposed if e.get('business_version')}
                    if len(versions)>1:continue
                    # Do not chain relations with different exception/unit scopes.
                    if len({(e.get('unit',''), e.get('exceptions_json','[]')) for e in proposed}) > 1:continue
                    import json
                    conditions={};compatible=True
                    for e in proposed:
                        for key,value in json.loads(e.get('conditions_json','{}')).items():
                            if key in conditions and conditions[key]!=value:compatible=False
                            conditions[key]=value
                    if compatible:paths.append((edge['target'],proposed))
    result=sorted(result,key=lambda p:(-p['score'],[e['id'] for e in p['edges']]))[:max_paths]
    return result,{'alpha':alpha,'threshold':threshold,'pruned':pruned,'node_updates':updates,
                   'projection':'source_bound_directed_acyclic_flow','max_hops':max_hops,
                   'organization':'ascending_reliability','enumeration_cap':10000}
