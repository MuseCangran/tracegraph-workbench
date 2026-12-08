"""Live strategy adapter: SQL artifact + Neo4j projection + scoped Lance entrances."""
import time
from sqlalchemy import select
from workbench.domain.contracts import RetrievalHit, fingerprint
from workbench.domain.knowledge import EvidenceGroup, fact_items
from workbench.graph.algorithms import proposition_search, flow_paths
from workbench.graph.specialized import load, load_local
from workbench.graph.projection_cache import CACHE
from workbench.retrieval.artifact_cache import ARTIFACT_CACHE
from workbench.domain.scope import check_scope
from workbench.graph.store import GraphStore
from workbench.retrieval.knowledge_index import search as entrance_search, fetch_vectors
from workbench.storage.schema import RevisionKnowledge, IndexRevision


def _artifact_metadata(db, rid):
    """Read current lightweight metadata; callers must check SQL scope first."""
    revision = db.get(IndexRevision, rid)
    payload_hash = db.scalar(select(RevisionKnowledge.payload_hash).where(RevisionKnowledge.revision_id == rid))
    if payload_hash is None:
        return None
    if payload_hash != revision.manifest.get('knowledge_hash'):
        raise ValueError('specialized_artifact_hash_mismatch')
    return payload_hash, dict(revision.manifest)


def scope_artifact(artifact, allowed_sources):
    """Remove whole propositions with any out-of-scope premise before model I/O."""
    allowed = set(allowed_sources)
    props = [p for p in artifact.propositions if set(p.source_ids) <= allowed]
    prop_ids = {p.id for p in props}
    entity_ids = {eid for p in props for eid in p.entities}
    entities = []
    for entity in artifact.entities:
        if entity.id not in entity_ids:
            continue
        names = [b for b in entity.name_bindings if b.chunk_id in allowed]
        aliases = {name: [b for b in bindings if b.chunk_id in allowed]
                   for name, bindings in entity.alias_evidence.items()}
        aliases = {name: bindings for name, bindings in aliases.items() if bindings}
        entities.append(entity.model_copy(update={'name_bindings': names,
            'aliases': sorted(aliases), 'alias_evidence': aliases}))
    return artifact.model_copy(update={'propositions': props, 'entities': entities,
        'facts': [f for f in artifact.facts if f.proposition_id in prop_ids and set(f.source_ids) <= allowed],
        'relations': [r for r in artifact.relations if r.proposition_id in prop_ids and set(r.source_ids) <= allowed]})


def search(database, root, scope, query, config, seed_hits, vector, round, embed_paths=None):
    hits=[]; traces=[]; artifact_hashes={}
    for kb,rid in scope.revisions.items():
        with database.transaction() as db:
            check_scope(db,scope)
            metadata=_artifact_metadata(db,rid)
            if metadata is None:
                traces.append({'kb':kb,'fallback':'legacy_revision_without_specialized_index'});continue
            payload_hash,manifest=metadata
            def load_payload():
                payload=db.scalar(select(RevisionKnowledge.payload).where(
                    RevisionKnowledge.revision_id==rid,RevisionKnowledge.payload_hash==payload_hash))
                if payload is None:raise ValueError('specialized_artifact_hash_mismatch')
                return payload
            cached=ARTIFACT_CACHE.get(ARTIFACT_CACHE.namespace(database,root,kb,rid),payload_hash,load_payload)
            artifact=cached.artifact
            artifact_hashes[rid]=payload_hash
        if scope.document_ids:
            artifact = scope_artifact(artifact, scope.allowed_chunk_ids)
        raw,_=entrance_search(root,rid,kb,query,vector,config.top_k,include_vectors=False) if manifest.get('knowledge_index_ids') else ([],{})
        if scope.document_ids:
            record_ids = {p.id for p in artifact.propositions} | {f.id for f in artifact.facts}
            raw = [row for row in raw if row['record_id'] in record_ids]
        scores={}
        for r in raw: scores[r['record_id']]=scores.get(r['record_id'],0)+1/(60+r['rank'])
        seed_ids={h.chunk_id for h in seed_hits if h.kb_id==kb
                  and (not scope.document_ids or h.chunk_id in scope.allowed_chunk_ids)}
        props={p.id:p for p in artifact.propositions}
        fact_ids={f.id for f in artifact.facts}
        matched={r['record_id'] for r in raw if r['record_id'] in props}
        matched|={f.proposition_id for f in artifact.facts if f.id in scores}
        entities={e.id for e in artifact.entities if any(name.casefold() in query.casefold() for name in [e.name,*e.aliases])}
        if config.seed_expansion:
            seeded={p.id for p in artifact.propositions if seed_ids&set(p.source_ids)}
            seed_entities={e for pid in seeded for e in props[pid].entities}
            matched|=seeded|{p.id for p in artifact.propositions if seed_entities&set(p.entities)}
        from workbench.retrieval.entity_candidates import candidate_entity_links, POLICY as ASSOCIATION_POLICY
        activated_names=[e.name for e in artifact.entities if e.id in entities]
        if config.seed_expansion:activated_names += [{'name':e.name,'type':e.type} for e in artifact.entities if e.id in seed_entities]
        entity_scores={}; entity_bindings={}
        for proposition in artifact.propositions:
            for eid in proposition.entities:
                entity_scores[eid]=max(entity_scores.get(eid,0),scores.get(proposition.id,0))
                if proposition.bindings:entity_bindings.setdefault(eid,proposition.bindings[0])
        source_metadata={}
        for entity in artifact.entities:
            binding=entity.name_bindings[0] if entity.name_bindings else entity_bindings.get(entity.id)
            if binding:source_metadata[entity.id]={'kb_id':kb,'index_revision':rid,'document_id':binding.document_id,'relevance':entity_scores.get(entity.id,0)}
        associations=candidate_entity_links(artifact.entities,activated_names,source_metadata)
        linked={a['entity_id'] for a in associations}
        entities &= linked
        matched|={p.id for p in artifact.propositions if linked&set(p.entities)}
        candidates=sorted(matched,key=lambda pid:(-scores.get(pid,0),pid))
        mode=config.projection_mode
        graph_seeds=sorted(set(candidates)|entities|seed_ids)
        identity=(ASSOCIATION_POLICY,str(root),fingerprint(scope.model_dump()),kb,rid,config.projection_max_nodes,config.projection_max_edges,
                  fingerprint(graph_seeds) if mode=='local_seeded' else '')
        def loader():
            store=GraphStore()
            try:
                return (load_local(store,kb,rid,graph_seeds,config.projection_max_nodes,config.projection_max_edges)
                    if mode=='local_seeded' else load(store,kb,rid))
            finally:store.close()
        loaded=CACHE.get(identity,manifest['projection_hash'],loader,mode)
        projection={'nodes':loaded.nodes,'edges':loaded.edges}
        if scope.document_ids:
            from workbench.graph.specialized import project
            scoped_projection = project(artifact)
            loaded_ids = {n['id'] for n in loaded.nodes}
            loaded_edges = {e['id'] for e in loaded.edges}
            projection = {'nodes': [n for n in scoped_projection['nodes'] if n['id'] in loaded_ids],
                          'edges': [e for e in scoped_projection['edges'] if e['id'] in loaded_edges]}
        if mode=='local_seeded':
            nodes={n['id'] for n in loaded.nodes}
            allowed={p.id for p in artifact.propositions if p.id in nodes}
            artifact=artifact.model_copy(update={'propositions':[p for p in artifact.propositions if p.id in allowed],
                'facts':[f for f in artifact.facts if f.proposition_id in allowed],
                'relations':[r for r in artifact.relations if r.proposition_id in allowed]})
            props={p.id:p for p in artifact.propositions};candidates=[p for p in candidates if p in props];matched&=allowed
        vectors={}
        if vector is not None and manifest.get('knowledge_index_ids') and (config.graph_strategy in {'proposition_ppr_beam','ensemble'} or config.graph_organization=='kg2_mst'):
            # Match the algorithm's bounded 40-passage exploration before vector backfill.
            from workbench.graph.algorithms import adjacency,ppr
            graph=adjacency(projection,{'CO_OCCURS','CONTAINED_IN'})
            seeds={e:1.0 for pid in candidates[:20] for e in props[pid].entities}
            scores_ppr,_=ppr(graph,seeds,.75,deadline=time.monotonic()+3)
            passages=set(n['id'] for n in sorted((n for n in projection['nodes'] if n['kind']=='passage' and scores_ppr.get(n['id'],0)>0),key=lambda n:(-scores_ppr.get(n['id'],0),n['id']))[:40])
            vector_ids={p.id for p in artifact.propositions if set(p.source_ids)&passages}|set(candidates)
            vectors=fetch_vectors(root,rid,kb,vector_ids)
            if vector_ids-set(vectors):raise ValueError('proposition_vectors_missing')
        with database.transaction() as db:check_scope(db,scope)
        from workbench.agent.source_verifier import applicability
        import re
        versions=set(re.findall(r'(?i)\bv(\d+(?:\.\d+)+)',query))
        constraints={'business_version':next(iter(versions))} if len(versions)==1 else {}
        if len(entities)==1: constraints['subject']=next(iter(entities))
        paths=[]; branch_trace={}; passage_order=[]; applicability_trace=[]
        if config.graph_strategy in {'proposition_ppr_beam','ensemble'} and vector is not None and candidates:
            passage_order, paths, branch_trace=proposition_search(artifact,projection,candidates,vectors,vector,embed_paths=embed_paths,deadline=time.monotonic()+3)
        if config.graph_strategy in {'relational_path','ensemble'}:
            seeds=entities|{e for pid in candidates[:4] for e in props[pid].entities}
            flow,flow_trace=flow_paths(projection,seeds,deadline=time.monotonic()+3)
            paths+=flow;branch_trace['flow']=flow_trace
        if config.graph_strategy in {'og_domain','ensemble'}:
            for f in artifact.facts:
                if f.id in scores or f.proposition_id in matched:
                    state=applicability(f,constraints)
                    applicability_trace.append({'fact_id':f.id,'state':state})
                    paths.append({'applicability':state,'kind':'fact','sources':f.source_ids,'items':[i['id'] for i in fact_items(f)],
                                  'facts':[f.model_dump()], 'score':scores.get(f.id,0), 'propositions':[f.proposition_id]})
        # Unmapped propositions remain a first-class retrieval entrance.
        paths += [{'kind':'proposition','sources':props[p].source_ids,'items':[p],'propositions':[p], 'score':scores.get(p,0)} for p in candidates[:config.top_k]]
        if config.graph_organization == 'kg2_mst' and vector is not None:
            from workbench.retrieval.organization import organize
            organized, organization_trace=organize(artifact,set(candidates),vectors,vector,deadline=time.monotonic()+3)
            paths=organized+paths
            branch_trace['organization']=organization_trace
        # Whole source groups may exceed top_k: budget selection happens atomically later.
        if passage_order:
            passage_rank={cid:i for i,cid in enumerate(passage_order)}
            paths.sort(key=lambda p:(min((passage_rank.get(c,100000) for c in p['sources']),default=100000),-p.get('score',0)))
        unique={fingerprint([p['kind'],p.get('propositions',[]),p['sources']]):p for p in paths}
        for rank,(group_id,path) in enumerate(unique.items(),1):
            if scope.document_ids and not set(path['sources']) <= set(scope.allowed_chunk_ids):
                continue
            path={**path,'group_id':group_id,'retriever_id':config.graph_strategy,'association_only':True}
            for cid in path['sources']:
                hits.append(RetrievalHit(query_id=fingerprint(query),round=round,channel='graph',kb_id=kb,
                    index_revision=rid,chunk_id=cid,rank=rank,score=path.get('score'),elapsed_ms=0,
                    config_fingerprint=fingerprint(config.model_dump()),graph_paths=[path],retriever_id=config.graph_strategy))
        traces.append({'kb':kb,'strategy':config.graph_strategy,'artifact':{'cache_status':cached.cache_status},'projection':{'mode':loaded.mode,'truncated':loaded.truncated,
            'cache_status':loaded.cache_status,'manifest_hash':loaded.manifest_hash,'fallback':loaded.fallback,'nodes':len(loaded.nodes),'edges':len(loaded.edges)},'entrances':[{k:r[k] for k in ['record_id','kind','rank','entrance']} for r in raw],
            'candidate_associations':associations,'seed_chunks':sorted(seed_ids),'branches':branch_trace,'applicability':applicability_trace,'groups':len(unique)})
    # Graph transport, vector work and optional path embedding can overlap a
    # permission/revision change. Revalidate before returning any cached result.
    with database.transaction() as db:
        check_scope(db,scope)
        for rid,expected_hash in artifact_hashes.items():
            current=_artifact_metadata(db,rid)
            if current is None or current[0]!=expected_hash:
                raise ValueError('specialized_artifact_hash_mismatch')
    return hits,traces


def groups_for(evidence, *, lossless=False):
    groups={}
    for e in evidence:
        for path in e.graph_paths:
            if path.get('association_only') and path.get('kind') not in {'fact','proposition'}:
                continue
            sources=['E'+s for s in path.get('sources',[])]
            if not sources: continue
            gid=path.get('group_id',fingerprint(path))
            previous=groups.get(gid)
            candidate=EvidenceGroup(id=gid,items=path.get('items') or path.get('propositions') or [gid],
                alternatives=[sources],score=path.get('score') or 1,kind=path.get('kind','path'),
                applicability=path.get('applicability','unknown'),path=path.get('propositions') or [edge['id'] for edge in path.get('edges',[])],task_id=path.get('task_id','original'))
            if lossless and previous:
                before=previous.model_dump(exclude={'alternatives'})
                after=candidate.model_dump(exclude={'alternatives'})
                if before==after:
                    alternatives=previous.alternatives+[a for a in candidate.alternatives if a not in previous.alternatives]
                    groups[gid]=previous.model_copy(update={'alternatives':alternatives})
                    continue
                gid=gid+':'+fingerprint(candidate.model_dump())
                candidate=candidate.model_copy(update={'id':gid})
            groups[gid]=candidate
    return list(groups.values())
