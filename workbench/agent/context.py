"""Assemble authorized text and media evidence and persist the exact context."""

import re

from sqlalchemy import select

from workbench.agent.retrieval import QueryRetrieval
from workbench.agent.runs import event, require_run
from workbench.agent.runtime import QueryRuntime
from workbench.agent.state import State
from workbench.agent.tools import execute_tool
from workbench.domain.contracts import Evidence
from workbench.domain.evidence import hydrate, resolve_run_source
from workbench.domain.scope import ScopeError
from workbench.models.providers import ModelError
from workbench.retrieval.context import build_context
from workbench.storage.schema import Chunk, QueryRun, RunEvent, RunEvidence


class QueryContext:
    def __init__(self, run: QueryRuntime, retrieval: QueryRetrieval, evidence_feedback="off"):
        self.run = run
        self.retrieval = retrieval
        self.evidence_feedback = evidence_feedback

    def context(self, state: State) -> State:
        evidence = self.retrieval.evidence_for(state["hits"])
        evidence = self.expand_neighbors(evidence)
        evidence = self.rerank(state["query"], evidence)
        parents = self.parents_for(evidence)
        evidence = self.include_media(state, evidence)
        bundle = self.select(evidence, parents, state)
        evidence = list(
            {e.evidence_id: e for e in [*parents.values(), *evidence]}.values()
        )
        self.persist(evidence, bundle)
        return {
            "evidence": [e.model_dump() for e in evidence],
            "context": bundle.model_dump(),
        }

    def coverage(self, state: State, strategy: str) -> State:
        report = self.coverage_report(state, strategy)
        self.run.emit("evidence_coverage", report)
        return {"evidence_coverage": report}

    def coverage_report(self, state: State, strategy: str) -> dict:
        from workbench.agent.evidence_coverage import assess_coverage, original_sentences
        from workbench.storage.schema import ContentBlock

        selected = state["context"]["evidence_ids"]
        evidence = []
        with self.run.database.transaction() as db:
            require_run(db, self.run.run_id, self.run.token)
            for payload in state.get("evidence", []):
                if payload.get("source_kind", "text") != "text":
                    continue
                if payload.get("origin") == "parent" and payload["evidence_id"] not in selected:
                    continue
                current = resolve_run_source(db, self.run.spec.scope, payload)
                for span in current["spans"]:
                    block = db.get(ContentBlock, span["block_id"])
                    if block.extraction_method == "original_text":
                        source_version = {key: current[key] for key in
                                          ("document_version_id", "content_revision_id", "index_revision")}
                        evidence.extend((current["evidence_id"], region, quote, source_version)
                                        for region, quote in original_sentences(block.text, span))
        ledger = (state.get("agent_state") or {}).get("ledger") or {}
        sides = assess_coverage(self.run.spec.question, ledger, selected, evidence)
        return {"strategy": strategy, "extra_model_calls": 0,
                "comparison_kind": sides[0]["comparison_kind"], "sides": sides}

    def bounded_feedback(self, state: State) -> State:
        self.run.scope_guard()
        original_context = state["context"]
        report = state["evidence_coverage"]
        sides = report["sides"]
        updates = {}
        route = "covered"
        result = None
        if report.get("comparison_kind") == "not_comparison":
            route = "not_comparison"
        elif any(side["status"] == "unknown" for side in sides):
            route = "unknown"
        elif any(side["status"] == "candidate_only" for side in sides):
            updates = self.reselect(state, sides)
            sides = self.coverage_report({**state, **updates}, "bounded")["sides"]
            route = "reselected"
        missing = [side for side in sides if side["status"] == "missing"]
        if len(missing) == 1 and all(side["status"] in {"selected", "missing"} for side in sides):
            result, blocked = self.retrieval.feedback_search({**state, **updates}, missing[0])
            if result is None:
                route = blocked
            else:
                route = "supplemented"
                if result.status in {"ok", "partial"}:
                    updates["agent_state"] = self.record_feedback_action(
                        state, missing[0], result)
                if result.status in {"ok", "partial"} and result.data.get("hits"):
                    augmented = {**state, **updates}
                    known = {item["evidence_id"] for item in augmented["evidence"]}
                    new = [item for item in self.retrieval.evidence_for(result.data["hits"])
                           if item.evidence_id not in known]
                    augmented["evidence"] = [*augmented["evidence"], *(item.model_dump() for item in new)]
                    new_sides = self.coverage_report(augmented, "bounded")["sides"]
                    updates.update(self.reselect(augmented, new_sides))
                    updates["hits"] = [*state["hits"], *result.data["hits"]]
                    sides = self.coverage_report({**augmented, **updates}, "bounded")["sides"]
        elif missing and route == "covered":
            route = "no_supported_side"
        record = {
            "route": route, "deadline": self.run.spec.deadline,
            "comparison_kind": report.get("comparison_kind"),
            "initial_candidate_ids": [e["evidence_id"] for e in state["evidence"] if e.get("origin") != "parent"
                                      or e["evidence_id"] in original_context["evidence_ids"]],
            "initial_evidence_ids": original_context["evidence_ids"],
            "initial_sides": report["sides"],
            "supplemental_evidence_ids": result.evidence_ids if result else [],
            "final_evidence_ids": updates.get("context", original_context)["evidence_ids"],
            "tool_call_id": result.tool_call_id if result else None,
            "tool_status": result.status if result else None,
            "tool_stop_reason": result.stop_reason if result else None,
            "sides": sides,
        }
        self.run.emit("evidence_feedback", record)
        return {**updates, "evidence_feedback_result": record}

    def record_feedback_action(self, state, side, result):
        """A durable receipt can be replayed after the graph checkpoint."""
        from workbench.agent.controller import AgentState, apply_observation

        with self.run.database.transaction() as db:
            db.scalar(select(QueryRun).where(QueryRun.id == self.run.run_id).with_for_update())
            require_run(db, self.run.run_id, self.run.token)
            saved = db.scalar(select(RunEvent).where(
                RunEvent.run_id == self.run.run_id, RunEvent.kind == "agent_state"
            ).order_by(RunEvent.sequence.desc()).limit(1))
            agent = AgentState.model_validate(saved.payload if saved else state.get("agent_state") or {})
            if any(action.get("tool_call_id") == result.tool_call_id for action in agent.ledger.actions):
                return agent.model_dump(mode="json")
            ledger = apply_observation(agent.ledger, result)
            observation = {"name": "search_text", "task_id": side["task_id"], "status": result.status,
                           "comparison_version": side["version"],
                           "tool_call_id": result.tool_call_id, "evidence_ids": result.evidence_ids}
            agent = agent.model_copy(update={
                "ledger": ledger.model_copy(update={"actions": [*ledger.actions, observation]}),
                "hits": [*agent.hits, *result.data.get("hits", [])],
                "action_step": max(agent.action_step, result.action_step),
                "retrieval_round": agent.retrieval_round + 1,
            })
            payload = agent.model_dump(mode="json")
            event(db, self.run.run_id, "agent_state", payload)
            return payload

    def reselect(self, state: State, sides) -> State:
        evidence = [Evidence.model_validate(payload) for payload in state["evidence"]
                    if payload.get("origin") != "parent"]
        parents = self.parents_for([item for item in evidence if item.chunk_id])
        needed = {side["evidence_id"] for side in sides if side["evidence_id"]}
        evidence.sort(key=lambda item: item.evidence_id not in needed)
        bundle = self.select(evidence, parents, state)
        pinned = {side["evidence_id"] for side in sides if side["status"] == "selected"}
        if not pinned.issubset(bundle.evidence_ids):
            return {"evidence": state["evidence"], "context": state["context"]}
        all_evidence = list({item.evidence_id: item for item in [*parents.values(), *evidence]}.values())
        self.persist(all_evidence, bundle)
        return {"evidence": [item.model_dump() for item in all_evidence], "context": bundle.model_dump()}

    def expand_neighbors(self, evidence):
        config = self.run.spec.config
        scope = self.run.spec.scope
        if config.adjacent:
            extra = []
            seen = {e.chunk_id for e in evidence}
            with self.run.database.transaction() as db:
                for item in evidence[:6]:
                    chunk = db.get(Chunk, item.chunk_id)
                    nearby = db.scalars(
                        select(Chunk)
                        .where(
                            Chunk.content_revision_id == chunk.content_revision_id,
                            Chunk.ordinal.in_([chunk.ordinal - 1, chunk.ordinal + 1]),
                            Chunk.role == "leaf",
                        )
                        .order_by(Chunk.ordinal)
                    ).all()
                    for c in nearby:
                        if c.id not in seen:
                            extra.append(
                                hydrate(db, scope, c.id, item.kb_id, []).model_copy(
                                    update={"origin": "adjacent"}
                                )
                            )
                            seen.add(c.id)
            evidence += extra
        return evidence

    def rerank(self, query, evidence):
        config = self.run.spec.config
        if (
            config.rerank
            and evidence
            and (not self.run.room_for(2 + 3*int(config.verify)))
        ):
            self.run.emit("rerank_skipped", {"reason": "reserved_final_answer_budget"})
        elif config.rerank and evidence:
            before = [e.evidence_id for e in evidence]
            provider=self.run.provider('rerank')
            admitted=[e for e in evidence[:100] if len(e.retrieval_text.encode())<=provider.config.max_input_bytes]
            if len(admitted)!=len(evidence):
                self.run.emit('rerank_truncated',{'input_count':len(evidence),'admitted_count':len(admitted),'policy':'fusion_first_100_within_input_limit'})
            if not admitted:return evidence
            try:
                scores=provider.rerank(query,[e.retrieval_text for e in admitted])
            except ModelError as exc:
                if exc.code not in {'rerank_batch_mismatch','rerank_invalid_score','rerank_input_limit','model_connection_failed','model_rate_limited','model_http_error','model_invalid_json','model_invalid_response','model_call_budget_exceeded','model_retry_budget_exceeded'}:raise
                self.run.emit('rerank_fallback',{'reason':exc.code,'order':'fusion'})
                return evidence
            reranked=[admitted[r['index']] for r in scores]
            ranked_ids={e.evidence_id for e in reranked}
            evidence=reranked+[e for e in evidence if e.evidence_id not in ranked_ids]
            self.run.emit(
                "reranked",
                {
                    "input_ids": before,
                    "output_ids": [e.evidence_id for e in evidence],
                    "scores": scores,
                },
            )
        return evidence

    def parents_for(self, evidence):
        config = self.run.spec.config
        scope = self.run.spec.scope
        parents = {}
        if config.parent_context:
            known = {e.chunk_id: e for e in evidence}
            with self.run.database.transaction() as db:
                for item in evidence:
                    chunk = db.get(Chunk, item.chunk_id)
                    if not chunk.parent_id:
                        continue
                    parent = db.get(Chunk, chunk.parent_id)
                    if (
                        not parent
                        or parent.role != "parent"
                        or parent.content_revision_id != chunk.content_revision_id
                        or (parent.document_version_id != chunk.document_version_id)
                        or (
                            not all(
                                (
                                    any(
                                        (
                                            source["block_id"] == region["block_id"]
                                            and region["start"]
                                            <= source["start"]
                                            < source["end"]
                                            <= region["end"]
                                            for region in parent.source_spans
                                        )
                                    )
                                    for source in chunk.source_spans
                                )
                            )
                        )
                    ):
                        raise ScopeError("parent_source_unavailable")
                    if parent.id not in known:
                        known[parent.id] = hydrate(
                            db, scope, parent.id, item.kb_id, []
                        ).model_copy(update={"origin": "parent"})
                    parents[item.evidence_id] = known[parent.id]
        return parents

    def include_media(self, state, evidence):
        config = self.run.spec.config
        scope = self.run.spec.scope
        question = self.run.spec.question
        engine = self.run.spec.engine
        actions = list(self.run.spec.source_actions) if engine == "legacy" else []
        requested_images = {
            a
            for action in actions
            if action["name"] == "read_image"
            for a in action["asset_ids"]
        }
        image_ids = (
            [a for a in scope.attachment_ids if a not in requested_images]
            if engine == "legacy" and config.image_policy != "off"
            else []
        )
        if (
            engine == "legacy"
            and config.image_policy != "off"
            and (
                config.image_policy == "fixed"
                or re.search(
                    "图中|图片|流程图|看图|读图|image|diagram|figure|chart",
                    question,
                    re.I,
                )
            )
        ):
            image_ids += [
                a for e in evidence for a in e.asset_refs if a not in requested_images
            ]
        image_ids = list(dict.fromkeys(image_ids))
        for offset in range(0, len(image_ids), 2):
            actions.append(
                {
                    "name": "read_image",
                    "asset_ids": image_ids[offset : offset + 2],
                    "question": question,
                    "task_id": "explicit-media",
                }
            )
        media_evidence = []
        if engine == "agent-v1":
            with self.run.database.transaction() as db:
                require_run(db, self.run.run_id, self.run.token)
                db.info["asset_root"] = self.run.settings.asset_root
                for payload in state.get("agent_evidence", []):
                    if payload.get("source_kind", "text") != "text":
                        current = resolve_run_source(db, scope, payload)
                        media_evidence.append(Evidence.model_validate(current))
        for action in actions:
            result = execute_tool(self.run.tool_context(state.get("round", 1)), action)
            if result.status not in {"ok", "partial"}:
                raise ModelError(result.stop_reason)
            media_evidence.extend((Evidence.model_validate(e) for e in result.evidence))
        evidence = list(
            {e.evidence_id: e for e in [*evidence, *media_evidence]}.values()
        )
        return evidence

    def select(self, evidence, parents, state=None, *, parent_alternatives=None):
        from workbench.retrieval.group_selector import (
            agent_task_selection, annotate_selection, prioritize_task_sources, select_groups,
            task_evidence_map, task_topology,
        )

        config = self.run.spec.config
        state = state or {}
        agent = self.run.spec.engine == "agent-v1"
        membership, order = {}, []
        if agent:
            membership, order = agent_task_selection(
                (state.get("agent_state") or {}).get("ledger") or {},
                {item.evidence_id for item in evidence}, question=self.run.spec.question,
            )
        if config.evaluation_selection == "flat_top_k":
            from workbench.retrieval.context import build_flat_context

            bundle = build_flat_context(evidence, config.context_tokens, config.top_k)
        elif config.selection_strategy != "legacy":
            from workbench.retrieval.specialized import groups_for

            if not agent:
                membership = task_evidence_map(state.get("hits", []), state.get("ledger", {}), state.get("task_plan", {}))
                order = task_topology(state.get("task_plan", {}))
            if parent_alternatives is None:
                parent_alternatives = agent and config.parent_context and config.selection_strategy == "task_path_coverage"
            return select_groups(
                evidence, groups_for(evidence, lossless=bool(config.budget_policy)),
                config.context_tokens, config.selection_strategy, parents,
                budget_unit=config.context_budget_unit, task_membership=membership,
                task_order=order, prioritize_tasks=agent, parent_alternatives=parent_alternatives,
                relation_paths=agent, comparison_ledger=((state.get("agent_state") or {}).get("ledger") or {})
                if self.evidence_feedback == "bounded" else None,
                question=self.run.spec.question if agent or parent_alternatives else None,
            )
        else:
            if agent:
                evidence = prioritize_task_sources(evidence, membership, order)
            if agent and parents and self.evidence_feedback == "bounded":
                from workbench.agent.evidence_coverage import is_comparison
                from workbench.retrieval.group_selector import same_parent_source, provides_comparison_condition

                ledger = (state.get("agent_state") or {}).get("ledger") or {}
                if is_comparison(self.run.spec.question, ledger):
                    parents = {leaf.evidence_id: parent for leaf in evidence
                               if (parent := parents.get(leaf.evidence_id)) and same_parent_source(parent, leaf)
                               and provides_comparison_condition(self.run.spec.question, parent, leaf, ledger)}
            bundle = build_context(evidence, config.context_tokens, parents)
        return annotate_selection(bundle, evidence, parents, membership, order) if agent else bundle

    def persist(self, evidence, bundle):
        from sqlalchemy import update

        with self.run.database.transaction() as db:
            db.scalar(select(QueryRun).where(QueryRun.id == self.run.run_id).with_for_update())
            run = require_run(db, self.run.run_id, self.run.token)
            run.context_bundle = bundle.model_dump()
            selected = set(bundle.evidence_ids)
            db.execute(update(RunEvidence).where(
                RunEvidence.run_id == self.run.run_id,
                RunEvidence.in_context.is_(True),
                RunEvidence.evidence_id.not_in(selected),
            ).values(in_context=False))
            for item in evidence:
                row = db.get(RunEvidence, (self.run.run_id, item.evidence_id))
                if not row:
                    row = RunEvidence(
                        run_id=self.run.run_id,
                        evidence_id=item.evidence_id,
                        payload=item.model_dump(),
                        origin=item.origin,
                    )
                    db.add(row)
                row.in_context = item.evidence_id in selected
            event(
                db,
                self.run.run_id,
                "context_ready",
                {
                    "selected": bundle.evidence_ids,
                    "omitted": bundle.omitted,
                    "hash": bundle.sent_text_hash,
                },
            )
