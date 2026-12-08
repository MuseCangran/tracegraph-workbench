"""Query-local retrieval adapters, tool accounting and evidence hydration."""

import time

from sqlalchemy import select

from workbench.agent.runs import event, require_run
from workbench.agent.runtime import QueryRuntime
from workbench.agent.state import State
from workbench.agent.tool_contracts import ToolResult
from workbench.agent.tools import execute_tool, feedback_blocked
from workbench.cache.retrieval import RetrievalCache
from workbench.domain.contracts import Evidence, RetrievalHit, fingerprint
from workbench.domain.evidence import hydrate
from workbench.ingestion.publication import index_root
from workbench.models.providers import ModelError
from workbench.retrieval.fusion import fuse
from workbench.retrieval.lance import LanceStore
from workbench.storage.schema import IndexRevision, QueryRun, RetrievalEvent, RunEvent


class QueryRetrieval:
    """Own per-query caches; candidate adapters do not reserve tool budgets.

    search_* wrappers enter execute_tool exactly once. The agent controller
    calls candidate adapters inside its own execute_tool, avoiding double charge.
    """

    def __init__(self, run: QueryRuntime):
        self.run = run
        self.query_vectors = {}
        self.cache = (
            RetrievalCache(run.settings.redis_url) if run.spec.config.cache else None
        )

    def close(self):
        if self.cache:
            self.cache.close()

    def text_candidates(self, query: str, round: int, mode: str) -> list[RetrievalHit]:
        config = self.run.spec.config
        scope = self.run.spec.scope
        self.run.scope_guard()
        vector = None
        cache_config = config.model_copy(update={"mode": mode})
        key = (
            self.cache.key(
                "candidates", scope, query, cache_config, self.run.spec.provider_keys
            )
            if self.cache
            else None
        )
        cached = self.cache.get(key) if self.cache else None
        if cached is not None:
            self.run.scope_guard()
            hits = [
                RetrievalHit.model_validate(h).model_copy(update={"round": round})
                for h in cached
            ]
            self.record(
                hits,
                round,
                mode,
                query,
                0,
                {"cache": "hit", "original_latencies_retained": True},
            )
            return hits
        if mode in {"hybrid", "dense"}:
            embedding = self.run.provider("embedding")
            with self.run.database.transaction() as db:
                for rid in scope.revisions.values():
                    indexed_config = db.get(IndexRevision, rid).manifest["config"]
                    matches = (
                        fingerprint(indexed_config["embedding_semantic"])
                        == fingerprint(embedding.config.semantic())
                        if "embedding_semantic" in indexed_config
                        else fingerprint(indexed_config["embedding"])
                        == embedding.config.key
                    )
                    if not matches:
                        raise ModelError("embedding_space_changed")
            vector_key = (
                self.cache.key(
                    "embedding",
                    scope,
                    query,
                    cache_config,
                    {"embedding": embedding.config.key},
                )
                if self.cache
                else None
            )
            vector = self.query_vectors.get(query)
            if vector is None:
                vector = self.cache.get(vector_key) if self.cache else None
            if vector is None:
                vector = embedding.embed([query])[0]
                if self.cache:
                    self.cache.put(vector_key, vector)
        if vector is not None:
            self.query_vectors[query] = vector
        start = time.monotonic()
        try:
            hits = LanceStore(index_root()).search(
                scope, query, config.model_copy(update={"mode": mode}), vector, round
            )
        except Exception as exc:
            self.record(
                [],
                round,
                mode,
                query,
                (time.monotonic() - start) * 1000,
                {
                    "status": "error",
                    "error_code": getattr(exc, "code", type(exc).__name__),
                },
            )
            raise
        if self.cache:
            self.cache.put(key, [h.model_dump() for h in hits])
        self.record(
            hits,
            round,
            mode,
            query,
            (time.monotonic() - start) * 1000,
            {"cache": self.cache.status if self.cache else "disabled"},
        )
        return hits

    def record(self, hits, round, channel, query, elapsed, extra=None):
        self.run.scope_guard()
        with self.run.database.transaction() as db:
            require_run(db, self.run.run_id, self.run.token)
            db.add(
                RetrievalEvent(
                    run_id=self.run.run_id,
                    round=round,
                    channel=channel,
                    payload={
                        "status": "ok",
                        "query": query,
                        "hits": [h.model_dump() for h in hits],
                        "elapsed_ms": elapsed,
                        **(extra or {}),
                    },
                )
            )
            event(
                db,
                self.run.run_id,
                "tool_finished",
                {
                    "channel": channel,
                    "round": round,
                    "candidates": len(hits),
                    "elapsed_ms": elapsed,
                },
            )

    def graph_candidates(
        self, query: str, round: int, communities: bool = False
    ) -> list[RetrievalHit]:
        config = self.run.spec.config
        scope = self.run.spec.scope
        self.run.scope_guard()
        from workbench.graph.store import GraphStore

        store = GraphStore()
        hits = []
        traces = []
        start = time.monotonic()
        try:
            for kb, rid in scope.revisions.items():
                paths = []
                with self.run.database.transaction() as db:
                    capabilities = db.get(IndexRevision, rid).manifest.get(
                        "capabilities"
                    )
                required = "community_reports" if communities else "legacy_graph"
                if capabilities is not None and required not in capabilities:
                    traces.append(
                        {
                            "kb_id": kb,
                            "status": "capability_unavailable",
                            "capability": required,
                        }
                    )
                    continue
                if communities:
                    result = store.communities(kb, rid, query)
                    for row in result:
                        c = row["community"]
                        paths.append(
                            {
                                "community_id": c["id"],
                                "sources": c["sources"],
                                "derived_report": c["report"],
                            }
                        )
                else:
                    result = store.search(kb, rid, query)
                    for path in result["paths"]:
                        paths.append(
                            {
                                "edges": path,
                                "sources": sorted(
                                    {s for edge in path for s in edge["sources"]}
                                ),
                            }
                        )
                    for seed in result["seeds"]:
                        paths.append(
                            {"entity": seed["name"], "sources": seed["sources"]}
                        )
                traces.append(result)
                for rank, path in enumerate(paths, 1):
                    if scope.document_ids and not set(path["sources"]) <= set(scope.allowed_chunk_ids):
                        continue
                    with self.run.database.transaction() as db:
                        for cid in path["sources"]:
                            hydrate(db, scope, cid, kb, ["graph"])
                    for cid in path["sources"]:
                        hits.append(
                            RetrievalHit(
                                query_id=fingerprint(query),
                                round=round,
                                channel="graph",
                                kb_id=kb,
                                index_revision=rid,
                                chunk_id=cid,
                                rank=rank,
                                score=None,
                                elapsed_ms=(time.monotonic() - start) * 1000,
                                config_fingerprint=fingerprint(config.model_dump()),
                                graph_paths=[path],
                            )
                        )
        except Exception as exc:
            self.record(
                [],
                round,
                "graph",
                query,
                (time.monotonic() - start) * 1000,
                {
                    "status": "error",
                    "error_code": getattr(exc, "code", type(exc).__name__),
                },
            )
            raise
        finally:
            store.close()
        self.record(
            hits,
            round,
            "graph",
            query,
            (time.monotonic() - start) * 1000,
            {"traces": traces},
        )
        return hits

    def specialized_candidates(
        self, query: str, round: int, seed_hits: list[RetrievalHit]
    ) -> list[RetrievalHit]:
        config = self.run.spec.config
        scope = self.run.spec.scope
        from workbench.retrieval.specialized import search as specialized_retrieve

        def embed_paths(texts):
            embedder = self.run.provider("embedding")
            batches = (
                len(texts) + embedder.config.batch_size - 1
            ) // embedder.config.batch_size
            if not self.run.room_for(
                batches + 1 + 3*int(config.verify) + int(config.rerank)
            ):
                return None
            try:
                return embedder.embed(texts)
            except ModelError as exc:
                if exc.code not in {"model_call_budget_exceeded","model_retry_budget_exceeded","model_connection_failed","model_rate_limited"}:raise
                self.run.emit("path_embedding_skipped",{"reason":exc.code})
                return None

        self.run.scope_guard()
        try:
            (hits, traces) = specialized_retrieve(
                self.run.database,
                index_root(),
                scope,
                query,
                config,
                seed_hits,
                self.query_vectors.get(query),
                round,
                embed_paths,
            )
        except (TimeoutError, ValueError) as exc:
            if not isinstance(exc, TimeoutError) and str(exc) not in {
                "specialized_projection_budget_exceeded",
                "specialized_edge_budget_exceeded",
                "proposition_vector_budget_exceeded",
            }:
                raise
            (hits, traces) = (
                [],
                [{"fallback": "retained_original_text_hits", "reason": str(exc)}],
            )
        for hit in hits:
            with self.run.database.transaction() as db:
                hydrate(db, scope, hit.chunk_id, hit.kb_id, ["graph"], hit.graph_paths)
        self.record(hits, round, "graph", query, 0, {"specialized": traces})
        return hits

    def search_text(
        self, query: str, round: int, mode: str, used: int
    ) -> tuple[list[RetrievalHit], int]:
        result = execute_tool(
            self.run.tool_context(
                round,
                tool_cost=2 if mode == "hybrid" else 1,
                search_text=lambda q, r: self.text_candidates(q, r, mode),
            ),
            {"name": "search_text", "query": query, "task_id": "retrieval"},
        )
        return (
            _tool_hits(result),
            used + (2 if mode == "hybrid" else 1),
        )

    def search_graph(
        self, query: str, round: int, used: int, communities: bool = False
    ) -> tuple[list[RetrievalHit], int]:
        result = execute_tool(
            self.run.tool_context(
                round,
                search_graph=lambda q, r: self.graph_candidates(q, r, communities),
            ),
            {"name": "search_graph", "query": query, "task_id": "retrieval"},
        )
        return (_tool_hits(result), used + 1)

    def search_specialized(
        self, query: str, round: int, used: int, seed_hits: list[RetrievalHit]
    ) -> tuple[list[RetrievalHit], int]:
        result = execute_tool(
            self.run.tool_context(
                round,
                search_graph=lambda q, r: self.specialized_candidates(q, r, seed_hits),
            ),
            {"name": "search_graph", "query": query, "task_id": "retrieval"},
        )
        return (_tool_hits(result), used + 1)

    def retrieve(self, state: State) -> State:
        config = self.run.spec.config
        scope = self.run.spec.scope
        (hits, used) = ([], state["tool_calls"])
        if not scope.revisions:
            return {"hits": [], "tool_calls": used}
        for query in state.get("queries", [state["query"]]):
            from workbench.agent.budget import finalization_reservation
            reserve=sum(finalization_reservation(config.model_dump()).values())
            if config.profile!='legacy' and not self.run.room_for(reserve+int(config.mode!='bm25')):
                self.run.emit('retrieval_stopped',{'reason':'reserved_finalization_budget'})
                break
            (found, used) = self.search_text(query, 1, config.mode, used)
            task_id=state.get("query_tasks",{}).get(query,"original")
            hits.extend(h.model_copy(update={"subquestion_id":task_id}) for h in found)
        if config.graph_strategy != "legacy":
            (found, used) = self.search_specialized(state["query"], 1, used, hits)
            hits += found
        elif config.graph:
            (graph, used) = self.search_graph(state["query"], 1, used)
            hits += graph
        return {"hits": [h.model_dump() for h in hits], "tool_calls": used}

    def agent_retrieve(self, state: State) -> State:
        config = self.run.spec.config
        scope = self.run.spec.scope
        question = self.run.spec.question
        from workbench.agent.controller import available_tool_names, run_controller

        def text_adapter(query, round):
            hits = self.text_candidates(query, round, config.mode)
            return hits

        def graph_adapter(query, round):
            hits = (
                self.specialized_candidates(
                    query,
                    round,
                    [RetrievalHit.model_validate(h) for h in runtime.seed_hits],
                )
                if config.graph_strategy != "legacy"
                else self.graph_candidates(query, round)
            )
            return hits

        with self.run.database.transaction() as db:
            available = available_tool_names(
                db, scope, config, self.run.spec.provider_keys
            )
        runtime = self.run.tool_context(
            search_text=text_adapter,
            search_graph=graph_adapter,
            available_tools=tuple(available),
        )
        runtime.question = state.get("query", question)
        result = run_controller(runtime)
        return {
            "hits": result.hits,
            "agent_evidence": result.ledger.evidence,
            "agent_state": result.model_dump(mode="json"),
            "round": max(1, result.retrieval_round),
            "tool_calls": result.action_step,
            "stop": result.stop_reason,
            "missing": result.ledger.missing,
        }

    def feedback_search(self, state: State, side: dict):
        """Persist one operation per run before invoking the existing text tool."""
        spec = self.run.spec
        agent = state.get("agent_state") or {}
        terms = [side["object"], side.get("version"), side.get("fault"), side["attribute"],
                 *side.get("constraints", [])]
        query = " ".join(dict.fromkeys(term for term in terms if term))
        normalized = " ".join(query.casefold().split())
        cost = 2 if spec.config.mode == "hybrid" else 1
        action = {"name": "search_text", "query": query, "task_id": side["task_id"]}
        versions = {"revisions": spec.scope.revisions, "source_manifest_id": spec.scope.source_manifest_id}
        query_hash = fingerprint(normalized)
        operation_id = fingerprint([self.run.run_id, side["task_id"], query_hash, spec.scope.model_dump()])
        with self.run.database.transaction() as db:
            db.scalar(select(QueryRun).where(QueryRun.id == self.run.run_id).with_for_update())
            run = require_run(db, self.run.run_id, self.run.token)
            previous = db.scalar(select(RunEvent).where(
                RunEvent.run_id == run.id, RunEvent.kind == "feedback_search_intent"))
            if previous is not None:
                if previous.payload["operation_id"] != operation_id:
                    return None, "feedback_operation_conflict"
                round_no = previous.payload["round"]
            else:
                calls = list(db.scalars(select(RunEvent).where(
                    RunEvent.run_id == run.id, RunEvent.kind == "tool_started")))
                searches = sum(call.payload["tool"] in {"search_text", "search_graph"} for call in calls)
                round_no = max(agent.get("retrieval_round", 0), searches) + 1
            context = self.run.tool_context(
                round_no, action_step=agent.get("action_step", 0), tool_cost=cost,
                search_text=lambda text, round_number: self.text_candidates(text, round_number, spec.config.mode))
            if previous is None:
                reason = feedback_blocked(db, run, context, query, calls)
                if reason:
                    return None, reason
                event(db, run.id, "feedback_search_intent", {
                    "operation_id": operation_id, "task_id": side["task_id"], "query_hash": query_hash,
                    "action_hash": fingerprint(action), "round": round_no, "source_version": versions,
                    "business_version": side["version"], "deadline": spec.deadline,
                })

        result = execute_tool(context, action, operation_id=operation_id)
        if result.data.get("admitted") is False:
            return None, result.stop_reason
        return result, None

    def evidence_for(self, hits: list[dict]) -> list[Evidence]:
        config = self.run.spec.config
        scope = self.run.spec.scope
        ranked = fuse([RetrievalHit.model_validate(h) for h in hits], config.rrf_k)
        with self.run.database.transaction() as db:
            require_run(db, self.run.run_id, self.run.token)
            return [
                hydrate(
                    db,
                    scope,
                    r["chunk_id"],
                    r["kb_id"],
                    r["channels"],
                    r["graph_paths"],
                )
                for r in ranked
            ]


def _tool_hits(result: ToolResult) -> list[RetrievalHit]:
    """Keep the same failure/status conversion for all retrieval tools."""
    if result.status not in {"ok", "partial"}:
        raise ModelError(result.stop_reason)
    return [RetrievalHit.model_validate(hit) for hit in result.data["hits"]]
