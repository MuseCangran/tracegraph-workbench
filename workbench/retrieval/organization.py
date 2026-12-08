"""KG²RAG maximum spanning forests and DFS source organization (paper §2.3).

Project adaptation: edge relevance uses the supporting proposition embedding,
not a new chunk embedding request. Version/condition partitions avoid joining
incompatible rules. This orders complete original groups, never graph summaries.
"""
from collections import defaultdict
import time
from workbench.domain.contracts import fingerprint
from workbench.graph.algorithms import cosine


def organize(artifact, candidates, vectors, query_vector, deadline=None):
    scopes=defaultdict(list)
    for relation in artifact.relations:
        if relation.proposition_id not in candidates or relation.proposition_id not in vectors:
            continue
        weight=cosine(vectors[relation.proposition_id],query_vector)
        scope=fingerprint([relation.business_version,relation.conditions,relation.unit,relation.polarity,relation.exceptions])
        scopes[scope].append((weight,relation))
    output=[];retained=[];considered=0
    for scope, edges in sorted(scopes.items()):
        parent={}
        def root(x):
            parent.setdefault(x,x)
            while parent[x]!=x:
                parent[x]=parent[parent[x]];x=parent[x]
            return x
        forest=[]
        # Kruskal maximum spanning forest. Parallel relations compete by relevance.
        for weight,edge in sorted(edges,key=lambda x:(-x[0],x[1].id)):
            if deadline and time.monotonic()>deadline:raise TimeoutError('organization_deadline')
            considered+=1
            a,b=root(edge.source),root(edge.target)
            if a!=b:
                parent[a]=b;forest.append((weight,edge));retained.append(edge.id)
        components=defaultdict(list)
        for item in forest:components[root(item[1].source)].append(item)
        for component in components.values():
            best=max(component,key=lambda x:(x[0],x[1].id))[1]
            neighbors=defaultdict(list)
            for weight,edge in component:
                neighbors[edge.source].append((weight,edge.target,edge))
                neighbors[edge.target].append((weight,edge.source,edge))
            # Highest-weight edge is first, then DFS from both endpoints.
            visited={best.id};ordered=[best];stack=[(best.target,None),(best.source,None)]
            while stack:
                node,via=stack.pop()
                if via is not None:
                    if via.id in visited:continue
                    visited.add(via.id);ordered.append(via)
                for _,other,edge in sorted(neighbors[node],key=lambda x:(x[0],x[2].id)):
                    if edge.id not in visited:
                        stack.append((other,edge))
            output.append({'kind':'kg2_mst','sources':list(dict.fromkeys(s for edge in ordered for s in edge.source_ids)),
                'propositions':list(dict.fromkeys(edge.proposition_id for edge in ordered)),
                'relation_ids':[edge.id for edge in ordered], 'scope':scope,
                'score':sum(weight for weight,_ in component)/len(component)})
    return output, {'algorithm':'maximum_spanning_forest_dfs','weight':'supporting_proposition_cosine',
                    'considered_edges':considered,'retained_relations':retained,'components':len(output),
                    'scope_partition':'version_conditions_unit_polarity_exceptions','original_entrances_preserved':True}
