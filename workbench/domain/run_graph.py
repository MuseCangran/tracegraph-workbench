"""Display projection of persisted run evidence, never the active knowledge graph.

Only complete, currently authorized support groups can contribute labels or edges.
The SQL artifact supplied by the caller must belong to the run's fixed revision.
"""
import base64
import hashlib
import hmac
import json
import secrets

from workbench.domain.contracts import fingerprint

_CURSOR_KEY = secrets.token_bytes(32)
_TERMINAL = {'answered', 'partial', 'refused', 'not_indexed', 'no_evidence', 'scope_invalid', 'tool_error', 'cancelled'}


def build_run_graph(run, evidence, artifacts):
    by_id = {e['evidence_id']: e for e in evidence}
    nodes, edges, paths, sources = {}, {}, {}, {}
    had_paths = False
    safety_limited = False
    for record in evidence:
        kb, revision = record.get('kb_id'), record.get('index_revision')
        if not kb or run.scope.get('revisions', {}).get(kb) != revision:
            continue
        artifact = artifacts.get((kb, revision), {})
        entities = {e['id']: e for e in artifact.get('entities', [])}
        propositions = {p['id']: p for p in artifact.get('propositions', [])}
        for path in record.get('graph_paths', []):
            if not isinstance(path, dict):
                continue
            had_paths = True
            support = sorted({'E'+str(cid) for cid in path.get('sources', [])})
            if not support or not all(eid in by_id and by_id[eid].get('kb_id') == kb and by_id[eid].get('index_revision') == revision for eid in support):
                continue
            complete = all(by_id[eid].get('in_context') for eid in support)
            path_status = next((item for item in (run.context_bundle or {}).get('graph_path_status',[]) if item.get('path_id') == fingerprint(path)),None)
            if path_status is not None:
                complete = complete and path_status.get('complete_in_context',False)
            cited = complete and any(eid in (run.citations or []) for eid in support)
            status = 'cited' if cited else 'context_only' if complete else 'retrieved_only'
            pid = fingerprint([kb, revision, path])
            local_nodes, local_edges = {}, {}

            def node(identifier, kind, label):
                key = f'{kb}:{revision}:{kind}:{identifier}'
                local_nodes[key] = {'id': key, 'kind': kind, 'label': label, 'source_ids': support, 'relation_to_run': status, 'kb_id': kb, 'index_revision': revision}
                return key

            def edge(a, b, label, original=None, origin='资料关联'):
                original = original or {}
                key = fingerprint([pid, a, b, label, original.get('id')])
                local_edges[key] = {'id':key, 'source':a, 'target':b, 'relation_label':label, 'association_only':path.get('association_only', True), 'evidence_groups':[support], 'evidence_status':status, 'origin':origin, 'path_id':pid, 'conditions':original.get('conditions',{}), 'exceptions':original.get('exceptions',[]), 'polarity':original.get('polarity','positive'), 'unit':original.get('unit',''), 'business_version':original.get('business_version',''), 'applicability':path.get('applicability','unknown'), 'description':original.get('description','')}

            prop_ids = path.get('propositions', [])
            # Show only propositions actually recorded in this retrieval path.
            for prop_id in prop_ids:
                p = propositions.get(prop_id)
                if not p or not set('E'+s for s in p['source_ids']) <= set(support):
                    continue
                pn = node(p['id'], 'proposition', p['text'])
                for eid in p.get('entities', []):
                    if eid in entities:
                        edge(node(eid,'entity',entities[eid]['name']),pn,'相关')
                for fact in artifact.get('facts', []):
                    if fact['proposition_id'] != prop_id or fact['subject'] not in entities:
                        continue
                    a = node(fact['subject'],'entity',entities[fact['subject']]['name'])
                    b = node(fact['id'],'proposition',fact['value'] + (' '+fact['unit'] if fact.get('unit') else ''))
                    edge(a,b,fact['predicate'],fact)
                for relation in artifact.get('relations', []):
                    if relation['proposition_id'] == prop_id and relation['source'] in entities and relation['target'] in entities:
                        edge(node(relation['source'],'entity',entities[relation['source']]['name']),node(relation['target'],'entity',entities[relation['target']]['name']),relation['predicate'],relation)
            # Relational paths may contain explicit saved edges with no proposition list.
            for saved in path.get('edges', []):
                if not isinstance(saved, dict):
                    continue
                a, b = saved.get('source'), saved.get('target')
                if a in entities and b in entities:
                    original = next((relation for relation in artifact.get('relations', []) if relation['id'] == saved.get('id')), saved)
                    if original.get('source_ids') and not set('E'+source for source in original['source_ids']) <= set(support):
                        continue
                    edge(node(a,'entity',entities[a]['name']),node(b,'entity',entities[b]['name']),original.get('predicate') or '相关',original,'检索关联')
                elif not path.get('kind') and not path.get('retriever_id') and isinstance(a,str) and isinstance(b,str) and saved.get('description') and set('E'+s for s in saved.get('sources',[])) <= set(support):
                    edge(node(a,'entity',a),node(b,'entity',b),'相关',saved,'检索关联')
            if not local_edges:
                continue
            if len(set(nodes)|set(local_nodes)) > 200 or len(set(edges)|set(local_edges)) > 400:
                safety_limited = True
                continue
            for eid in support:
                source = by_id[eid]
                sources[eid] = {key:source.get(key) for key in ['evidence_id','document_name','source_kind','document_version_id','locator','spans']}
            nodes.update(local_nodes)
            edges.update(local_edges)
            paths[pid] = {'id':pid, 'node_ids':list(local_nodes), 'edge_ids':list(local_edges), 'source_ids':support, 'evidence_status':status}
    result = {'schema_version':'run-graph-v1', 'run_id':run.id, 'scope_revision_fingerprint':fingerprint(run.scope), 'status':'ready' if edges else 'unavailable' if had_paths else 'no_graph', 'nodes':list(nodes.values()), 'edges':list(edges.values()), 'paths':list(paths.values()), 'sources':list(sources.values()), 'claim_links':[], 'safety_limited':safety_limited}
    if run.status not in _TERMINAL:
        result['status'] = 'building'
    result['snapshot_id'] = fingerprint(result)
    return result


def graph_page(graph, *, view='cited', focus=None, cursor=None):
    binding = fingerprint([graph['run_id'],graph['snapshot_id'],graph['scope_revision_fingerprint'],view,focus])
    offset = 0
    if cursor:
        try:
            payload, signature = cursor.split('.')
            if not hmac.compare_digest(signature,hmac.new(_CURSOR_KEY,payload.encode(),hashlib.sha256).hexdigest()):
                raise ValueError()
            identity, offset = json.loads(base64.urlsafe_b64decode(payload+'='*(-len(payload)%4)))
            if identity != binding or not isinstance(offset,int) or not 0 <= offset <= 400:
                raise ValueError()
        except (ValueError,TypeError,json.JSONDecodeError):
            raise ValueError('图谱分页范围已变化，请重新打开') from None
    candidates = [e for e in graph['edges'] if (view=='related' or e['evidence_status']=='cited') and (not focus or any(focus in group for group in e['evidence_groups']))]
    all_nodes = set()
    bounded = []
    for edge in candidates:
        addition = {edge['source'],edge['target']}
        if len(all_nodes|addition)>200 or len(bounded)>=400:
            break
        bounded.append(edge)
        all_nodes |= addition
    selected, node_ids = [], set()
    for edge in bounded[offset:]:
        addition = {edge['source'],edge['target']}
        if len(node_ids|addition)>40 or len(selected)>=60:
            break
        selected.append(edge)
        node_ids |= addition
    end = offset + len(selected)
    has_more = end < len(bounded)
    next_cursor = None
    if has_more:
        payload = base64.urlsafe_b64encode(json.dumps([binding,end]).encode()).decode().rstrip('=')
        next_cursor = payload+'.'+hmac.new(_CURSOR_KEY,payload.encode(),hashlib.sha256).hexdigest()
    source_ids = {s for e in selected for group in e['evidence_groups'] for s in group}
    edge_ids = {e['id'] for e in selected}
    result = {**graph,'view':view,'nodes':[n for n in graph['nodes'] if n['id'] in node_ids], 'edges':selected, 'sources':[s for s in graph['sources'] if s['evidence_id'] in source_ids], 'paths':[{**p,'node_ids':[n for n in p['node_ids'] if n in node_ids],'edge_ids':[e for e in p['edge_ids'] if e in edge_ids]} for p in graph['paths'] if set(p['edge_ids'])&edge_ids], 'truncation':{'has_more':has_more,'next_cursor':next_cursor,'reason':'display_limit' if has_more else 'safety_limit' if len(bounded)<len(candidates) or graph.get('safety_limited') else None}}
    result['summary'] = {'visible_nodes':len(result['nodes']),'visible_edges':len(selected),'visible_sources':len(result['sources'])}
    return result


def fixed_artifacts(db, scope):
    """Verify SQL artifacts against the hash committed with each fixed revision."""
    from pydantic import ValidationError
    from workbench.domain.knowledge import KnowledgeArtifact
    from workbench.storage.schema import IndexRevision, RevisionKnowledge
    artifacts = {}
    for kb, revision_id in scope.get('revisions', {}).items():
        row = db.get(RevisionKnowledge, revision_id)
        revision = db.get(IndexRevision, revision_id)
        if row and revision and fingerprint(row.payload) == row.payload_hash == revision.manifest.get('knowledge_hash'):
            try:
                artifacts[(kb, revision_id)] = KnowledgeArtifact.model_validate(row.payload).model_dump()
            except ValidationError:
                pass
    return artifacts


def capture_run_graph(db, run):
    """Capture the minimal display projection inside the run completion transaction."""
    from sqlalchemy import select
    from workbench.storage.schema import RunEvidence
    evidence = [{**row.payload,'in_context':row.in_context,'cited':row.cited} for row in db.scalars(select(RunEvidence).where(RunEvidence.run_id==run.id).order_by(RunEvidence.evidence_id))]
    return build_run_graph(run,evidence,fixed_artifacts(db,run.scope))


def authorized_snapshot(snapshot, evidence):
    """Filter the immutable projection by complete reauthorized source groups."""
    available = {row['evidence_id'] for row in evidence}
    edges = [edge for edge in snapshot['edges'] if all(set(group)<=available for group in edge['evidence_groups'])]
    nodes = {node for edge in edges for node in [edge['source'],edge['target']]}
    sources = {source for edge in edges for group in edge['evidence_groups'] for source in group}
    ids = {edge['id'] for edge in edges}
    result = {**snapshot,'edges':edges,'nodes':[node for node in snapshot['nodes'] if node['id'] in nodes], 'sources':[source for source in snapshot['sources'] if source['evidence_id'] in sources], 'paths':[{**path,'edge_ids':[e for e in path['edge_ids'] if e in ids],'node_ids':[n for n in path['node_ids'] if n in nodes]} for path in snapshot['paths'] if set(path['edge_ids'])&ids]}
    if snapshot['edges'] and not edges:
        result['status']='unavailable'
    result['snapshot_id']=fingerprint([snapshot['snapshot_id'],sorted(available)])
    return result
