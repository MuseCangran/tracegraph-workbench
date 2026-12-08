"""KET-inspired heavy/light selection with auditable rare-clause retention."""
import math
import re
from collections import Counter
from workbench.graph.algorithms import ppr


def select_heavy(chunks, policy='full', ratio=.3, vectors=None, *, token_budget=0, candidate_limit=64):
    if policy == 'tiered_bounded':
        return select_bounded(chunks, ratio, vectors, token_budget, candidate_limit)
    if policy=='full':
        return chunks, {'policy':'full','selected':len(chunks),'total':len(chunks)}
    terms={c['id']:set(re.findall(r'[A-Za-z][A-Za-z0-9_.-]+|[\u4e00-\u9fff]{2,}',c['text'])) for c in chunks}
    freq=Counter(t for ts in terms.values() for t in ts)
    # Lightweight term/passage bipartite graph, no model extraction on light blocks.
    graph={c['id']:{} for c in chunks}
    for cid,ts in terms.items():
        for term in ts:
            if freq[term]>1:
                node='term:'+term; graph.setdefault(node,{})[cid]=1
                graph[cid][node]=1
    basis='term-bipartite-fallback'
    if vectors and all(c['id'] in vectors for c in chunks):
        import numpy as np
        ids=[c['id'] for c in chunks]
        matrix=np.asarray([vectors[cid] for cid in ids],dtype=np.float32)
        norm=np.linalg.norm(matrix,axis=1,keepdims=True)
        matrix=matrix/np.maximum(norm,1e-12)
        graph={cid:{} for cid in ids}
        # KET Algorithm 3: half co-occurrence neighbors, half cosine neighbors.
        for start in range(0,len(ids),128):
            similarities=matrix[start:start+128]@matrix.T
            for local,similarity in enumerate(similarities):
                i=start+local;cid=ids[i]
                others=[j for j in range(len(ids)) if j!=i]
                lexical=sorted(others,key=lambda j:(-len(terms[cid]&terms[ids[j]]),ids[j]))[:4]
                remaining=[j for j in others if j not in lexical]
                semantic=sorted(remaining,key=lambda j:(-float(similarity[j]),ids[j]))[:4]
                for j in lexical+semantic:
                    graph[cid][ids[j]]=1.0
                    graph[ids[j]][cid]=1.0
        basis='mixed-cooccurrence-cosine-knn-parent-mean-v1'
    scores,_=ppr(graph,{c['id']:1 for c in chunks},damping=.85)
    protected={}
    for c in chunks:
        matches=re.findall(r'\b[A-Z]+[-_]\d+\b|\bv\d+\.\d+|不得|禁止|除外|例外|仅当|不适用|except|must not|only if',c['text'],re.I)
        if matches: protected[c['id']]=sorted(set(matches))
    target=max(1,math.ceil(len(chunks)*ratio))
    ranked=sorted(chunks,key=lambda c:(-scores.get(c['id'],0),c['id']))
    selected=set(protected)|{c['id'] for c in ranked[:target]}
    return [c for c in chunks if c['id'] in selected], {'policy':'tiered-knn-ppr-v1','centrality_basis':basis,'ratio':ratio,
        'selected':len(selected),'total':len(chunks),'protected':protected,'light_ids':[c['id'] for c in chunks if c['id'] not in selected],
        'adaptation':'parent vectors average immutable leaf vectors; low-frequency protection; both extraction branches reduced'}


def select_bounded(chunks, ratio, vectors, token_budget=0, candidate_limit=64):
    """Deterministic inverted/ring candidates; O(N*k*d), not exact KET KNN.

    This is explicitly an approximate selection variant. Never scans all pairs.
    The ring provides bounded semantic candidates even without shared terms.
    """
    from collections import defaultdict
    from workbench.ingestion.chunking import ChunkingConfig
    import numpy as np
    if not 0 < ratio <= 1 or token_budget < 0 or not 8 <= candidate_limit <= 256:
        raise ValueError('invalid_bounded_selection')
    ordered = sorted(chunks, key=lambda c: c['id'])
    if not ordered:
        return [], {'policy':'tiered-bounded-v1','selected':0,'total':0}
    ids = [c['id'] for c in ordered]
    terms = {c['id']: set(re.findall(r'[A-Za-z][A-Za-z0-9_.-]+|[\u4e00-\u9fff]{2,}', c['text'])) for c in ordered}
    postings = defaultdict(list)
    for cid in ids:
        for term in terms[cid]:
            postings[term].append(cid)
    normalized = {}
    if vectors:
        for cid in ids:
            if cid in vectors:
                v = np.asarray(vectors[cid], dtype=np.float32)
                normalized[cid] = v / max(float(np.linalg.norm(v)), 1e-12)
    graph = {cid:{} for cid in ids}
    comparisons = 0
    for i, cid in enumerate(ids):
        candidates = set()
        # Ring edges cannot create a supernode from a frequent shared term.
        for offset in range(1, min(len(ids), candidate_limit//2+1)):
            candidates.add(ids[(i+offset) % len(ids)])
        for term in sorted(terms[cid], key=lambda t:(len(postings[t]), t))[:16]:
            for other in postings[term][:candidate_limit]:
                if other != cid:
                    candidates.add(other)
                if len(candidates) >= candidate_limit:
                    break
            if len(candidates) >= candidate_limit:
                break
        candidates = sorted(candidates)[:candidate_limit]
        def score(other):
            semantic = float(normalized[cid] @ normalized[other]) if cid in normalized and other in normalized else 0
            return (-len(terms[cid] & terms[other]), -semantic, other)
        neighbors = sorted(candidates, key=score)[:8]
        comparisons += len(candidates)
        # Directed bounded graph avoids unbounded inbound->outbound expansion.
        graph[cid] = {other:1.0 for other in neighbors}
    scores, _ = ppr(graph, {cid:1 for cid in ids}, damping=.85)
    counter = ChunkingConfig.from_env()
    costs = {c['id']:counter.count(c['text']) for c in ordered}
    protected = {c['id'] for c in ordered if re.search(
        r'\b[A-Z]+[-_]?\d+\b|\bv\d+\.\d+|不得|禁止|除外|例外|仅当|不适用|except|must not|only if', c['text'], re.I)}
    total, protected_tokens = sum(costs.values()), sum(costs[x] for x in protected)
    target = token_budget or max(1, math.ceil(total*ratio))
    if token_budget and protected_tokens > token_budget:
        raise ValueError('protected_content_exceeds_token_budget')
    selected, spent = set(protected), protected_tokens
    for cid in sorted(ids, key=lambda c:(-scores.get(c,0)/max(costs[c],1),c)):
        if cid not in selected and spent+costs[cid] <= target:
            selected.add(cid)
            spent += costs[cid]
    trace = {'policy':'tiered-bounded-v1', 'selected':len(selected), 'total':len(chunks),
             'total_tokens':total, 'selected_tokens':spent, 'protected_tokens':protected_tokens,
             'target_tokens':target, 'protected_over_target':protected_tokens>target,
             'actual_token_ratio':spent/max(total,1), 'candidate_comparisons':comparisons,
             'candidate_limit':candidate_limit, 'tokenizer':counter.public()['tokenizer_sha256'],
             'approximation':'inverted-and-ring-candidates; not exact KET or ANN',
             'light_ids':[cid for cid in ids if cid not in selected]}
    return [c for c in chunks if c['id'] in selected], trace
