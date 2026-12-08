"""Bounded graph browsing over the authorized active revision, with SQL evidence."""

import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from workbench.domain.evidence import hydrate
from workbench.domain.scope import ScopeError, resolve_scope
from workbench.graph.store import GraphStore
from workbench.security import COOKIE_NAME, current_user
from workbench.storage.schema import KnowledgeBase


def router(database):
    routes = APIRouter(prefix="/api")

    def session():
        with database.transaction() as db:
            yield db

    def actor(request: Request, db=Depends(session, scope="function")):
        return current_user(db, request.cookies.get(COOKIE_NAME))

    def scope_for(db, uid, kb):
        try:
            return resolve_scope(db, uid, [kb])
        except ScopeError:
            raise HTTPException(409, "该知识库尚无完整可用的发布版本") from None

    @routes.get("/rag/knowledge")
    def knowledge(kb_id: str, offset: int = Query(0,ge=0), limit: int = Query(30,ge=1,le=100),
                  db=Depends(session,scope="function"), user=Depends(actor)):
        from workbench.storage.schema import RevisionKnowledge
        from workbench.domain.contracts import fingerprint
        scope = scope_for(db,user.id,kb_id)
        row = db.get(RevisionKnowledge,scope.revisions[kb_id])
        if not row:
            return {"status":"legacy_revision","items":[],"facts":[],"entities":[],"total":0}
        if fingerprint(row.payload) != row.payload_hash:
            raise HTTPException(409,"知识表示校验失败")
        selected = row.payload['propositions'][offset:offset+limit]
        pids = {p['id'] for p in selected}
        entities = {e for p in selected for e in p['entities']}
        for p in selected:
            for cid in p['source_ids']:
                hydrate(db,scope,cid,kb_id,[])
        return {"status":"ready","revision":scope.revisions[kb_id],"items":selected,
                "facts":[f for f in row.payload['facts'] if f['proposition_id'] in pids],
                "entities":[e for e in row.payload['entities'] if e['id'] in entities],
                "total":len(row.payload['propositions'])}

    @routes.get("/rag/graph")
    def graph(
        kb_id: str,
        filter: str = Query("", max_length=200),
        offset: int = Query(0, ge=0),
        limit: int = Query(60, ge=1, le=100),
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        scope = scope_for(db, user.id, kb_id)
        rid = scope.revisions[kb_id]
        from workbench.storage.schema import IndexRevision
        capabilities = db.get(IndexRevision, rid).manifest.get("capabilities")
        if capabilities is not None and "legacy_graph" not in capabilities:
            raise HTTPException(409, "此版本仅发布专业知识图，请在证据问答的知识表示中查看实体、事实和原文")
        store = GraphStore()
        try:
            nodes = store.query(
                "MATCH (n:RagEntity {kb:$kb,revision:$rev}) WHERE toLower(n.name) CONTAINS toLower($filter) RETURN properties(n) AS node ORDER BY n.id SKIP $offset LIMIT $limit",
                kb=kb_id,
                rev=rid,
                filter=filter,
                offset=offset,
                limit=limit + 1,
            )
            more = len(nodes) > limit
            nodes = [r["node"] for r in nodes[:limit]]
            names = [n["name"] for n in nodes]
            edges = store.query(
                "MATCH (a:RagEntity {kb:$kb,revision:$rev})-[r:RAG_LINK]->(b:RagEntity {kb:$kb,revision:$rev}) WHERE a.name IN $names AND b.name IN $names RETURN properties(r) AS edge LIMIT 201",
                kb=kb_id,
                rev=rid,
                names=names,
            )
            more = more or len(edges) > 200
            edges = [r["edge"] for r in edges[:200]]
        except Exception:
            raise HTTPException(503, "图服务暂不可用") from None
        finally:
            store.close()
        cache = {}

        def sources(ids):
            result = []
            for cid in ids[:5]:
                if cid not in cache:
                    try:
                        cache[cid] = hydrate(db, scope, cid, kb_id, ["graph"])
                    except ScopeError:
                        raise HTTPException(
                            410, "图来源不完整，拒绝展示失效派生对象"
                        ) from None
                e = cache[cid]
                result.append(
                    {
                        "evidence_text": e.excerpt,
                        "source_path": e.document_name,
                        "source_locator": json.dumps(
                            [s.locator for s in e.spans], ensure_ascii=False
                        ),
                        "document_id": e.document_id,
                        "text_unit_id": cid,
                        "url": f"/api/rag/sources/{cid}?kb_id={kb_id}&revision={rid}",
                    }
                )
            return result

        name_to_id = {n["name"]: n["id"] for n in nodes}
        return {
            "workspace": db.get(KnowledgeBase, kb_id).name,
            "revision": rid,
            "synthetic": False,
            "source": "enterprise",
            "nodes": [
                {
                    "id": n["id"],
                    "human_readable_id": i,
                    "title": n["name"],
                    "type": " / ".join(n["types"]),
                    "description": "\n".join(n["descriptions"]),
                    "degree": sum(
                        e["source"] == n["name"] or e["target"] == n["name"]
                        for e in edges
                    ),
                    "frequency": len(n["sources"]),
                    "text_unit_ids": n["sources"],
                    "evidence": sources(n["sources"]),
                }
                for i, n in enumerate(nodes)
            ],
            "edges": [
                {
                    "id": e["id"],
                    "human_readable_id": i,
                    "source": name_to_id[e["source"]],
                    "target": name_to_id[e["target"]],
                    "description": e["description"],
                    "weight": e["weight"],
                    "text_unit_ids": e["sources"],
                    "evidence": sources(e["sources"]),
                }
                for i, e in enumerate(edges)
            ],
            "communities": [],
            "stats": {"entities": len(nodes), "relationships": len(edges)},
            "metadata": {
                "warnings": ["当前为有界图视图；每个对象最多预览五条来源。"]
                + (["存在未展示对象，请分页或缩小实体范围。"] if more else [])
            },
        }

    @routes.get("/rag/sources/{chunk_id}")
    def source(
        chunk_id: str,
        kb_id: str,
        revision: str,
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        scope = scope_for(db, user.id, kb_id)
        if scope.revisions[kb_id] != revision:
            raise HTTPException(410, "活动版本已变化，请通过原运行引用查看旧版本")
        try:
            e = hydrate(db, scope, chunk_id, kb_id, ["graph"])
        except ScopeError:
            raise HTTPException(410, "来源不可用") from None
        return {
            **e.model_dump(),
            "original_url": f"/api/document-versions/{e.document_version_id}/original",
        }

    return routes
