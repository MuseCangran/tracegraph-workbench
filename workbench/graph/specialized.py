"""Revision-scoped, ID-based Neo4j projection; SQL remains the artifact authority."""
from itertools import combinations
from workbench.domain.contracts import fingerprint
from workbench.ingestion.batching import graph_batches


def project(artifact):
    nodes = {e.id: {'id': e.id, 'kind': 'entity', 'name': e.name} for e in artifact.entities}
    edges = {}
    def link(a, b, kind, sources, prop=''):
        key = fingerprint([a, b, kind, prop])
        edges[key] = {'id': key, 'source': a, 'target': b, 'kind': kind,
                      'sources': sources, 'proposition': prop, 'weight': 1.0}
    for p in artifact.propositions:
        nodes[p.id] = {'id': p.id, 'kind': 'proposition', 'name': p.text}
        for cid in p.source_ids:
            nodes[cid] = {'id': cid, 'kind': 'passage', 'name': cid}
            link(p.id, cid, 'SUPPORTED_BY', p.source_ids, p.id)
        for eid in p.entities:
            link(p.id, eid, 'MENTIONS', p.source_ids, p.id)
            for cid in p.source_ids:
                link(eid, cid, 'CONTAINED_IN', p.source_ids, p.id)
        for a, b in combinations(sorted(p.entities), 2):
            link(a, b, 'CO_OCCURS', p.source_ids, p.id)
    for r in artifact.relations:
        key=r.id
        edges[key]={'id':key,'source':r.source,'target':r.target,'kind':'RELATION','sources':r.source_ids,
                    'proposition':r.proposition_id,'weight':1.0,'predicate':r.predicate,
                    'business_version':r.business_version,'conditions_json':__import__('json').dumps(r.conditions,sort_keys=True)}
        # Optional additive fields preserve exact legacy projections for old data.
        if r.polarity != 'positive': edges[key]['polarity'] = r.polarity
        if r.unit: edges[key]['unit'] = r.unit
        if r.exceptions: edges[key]['exceptions_json'] = __import__('json').dumps(r.exceptions)
    for f in artifact.facts:
        nodes[f.id] = {'id': f.id, 'kind': 'fact', 'name': f.predicate + ': ' + f.value}
        link(f.proposition_id, f.id, 'CONTAINS', f.source_ids, f.proposition_id)
        link(f.subject, f.id, 'SUBJECT', f.source_ids, f.proposition_id)
    return {'nodes': sorted(nodes.values(), key=lambda n: n['id']), 'edges': sorted(edges.values(), key=lambda e: e['id'])}


def build(store, kb, revision, artifact):
    projection = project(artifact)
    store.query('CREATE CONSTRAINT specialized_id IF NOT EXISTS FOR (n:RagKnowledge) REQUIRE (n.kb,n.revision,n.id) IS UNIQUE')
    graph_batches(store, 'UNWIND $rows AS row MERGE (n:RagKnowledge {kb:$kb,revision:$rev,id:row.id}) SET n += row', kb=kb, rev=revision, rows=projection['nodes'])
    graph_batches(store, 'UNWIND $rows AS row MATCH (a:RagKnowledge {kb:$kb,revision:$rev,id:row.source}), (b:RagKnowledge {kb:$kb,revision:$rev,id:row.target}) MERGE (a)-[r:KNOWLEDGE_LINK {id:row.id}]->(b) SET r += row', kb=kb, rev=revision, rows=projection['edges'])
    actual = load(store, kb, revision)
    if actual != projection:
        raise ValueError('specialized_projection_mismatch')
    return fingerprint(projection)


def load(store, kb, revision, max_nodes=20000):
    # Explicit full projection limit, never silent truncated graph presented as complete.
    rows = store.query('MATCH (n:RagKnowledge {kb:$kb,revision:$rev}) RETURN n.id AS id,n.kind AS kind,n.name AS name ORDER BY n.id LIMIT $limit', kb=kb, rev=revision, limit=max_nodes + 1)
    if len(rows) > max_nodes:
        raise ValueError('specialized_projection_budget_exceeded')
    edges = store.query('MATCH (a:RagKnowledge {kb:$kb,revision:$rev})-[r:KNOWLEDGE_LINK]->(b:RagKnowledge {kb:$kb,revision:$rev}) RETURN properties(r) AS edge ORDER BY r.id LIMIT $limit', kb=kb, rev=revision, limit=100001)
    if len(edges) > 100000:
        raise ValueError('specialized_edge_budget_exceeded')
    return {'nodes': rows, 'edges': [e['edge'] for e in edges]}


def load_local(store,kb,revision,seeds,max_nodes=500,max_edges=2000,hops=2):
    """Bounded adjacent records; no full scan fallback when seeds are absent."""
    seeds=sorted(set(seeds));truncated=len(seeds)>max_nodes
    if not seeds:return {'nodes':[],'edges':[],'mode':'local_seeded','truncated':False,'fallback':'no_valid_seeds'}
    rows=store.query('MATCH (n:RagKnowledge {kb:$kb,revision:$rev}) WHERE n.id IN $ids RETURN n.id AS id,n.kind AS kind,n.name AS name ORDER BY n.id LIMIT $limit',
        kb=kb,rev=revision,ids=seeds[:max_nodes],limit=max_nodes)
    nodes={n['id']:n for n in rows};edges={};frontier=list(nodes)
    for _ in range(hops):
        if not frontier:break
        remaining=max_edges-len(edges)
        if remaining<=0:truncated=True;break
        rows=store.query('MATCH (a:RagKnowledge {kb:$kb,revision:$rev})-[r:KNOWLEDGE_LINK]-(b:RagKnowledge {kb:$kb,revision:$rev}) WHERE a.id IN $ids RETURN properties(b) AS node,properties(r) AS edge ORDER BY r.id LIMIT $limit',
            kb=kb,rev=revision,ids=frontier,limit=remaining+1)
        if len(rows)>remaining:truncated=True
        following=[]
        for row in rows[:remaining]:
            node=row['node'];edge=row['edge'];nid=node['id']
            if nid not in nodes:
                if len(nodes)>=max_nodes:truncated=True;continue
                nodes[nid]={k:node[k] for k in ['id','kind','name']};following.append(nid)
            if edge['source'] in nodes and edge['target'] in nodes:edges[edge['id']]=edge
        frontier=following
        if len(nodes)>=max_nodes:break
    return {'nodes':sorted(nodes.values(),key=lambda n:n['id']),'edges':sorted(edges.values(),key=lambda e:e['id']),
        'mode':'local_seeded','truncated':truncated or bool(frontier),'fallback':None}
