"""Authenticated RAG API. Submission is durable; SSE reads persisted events."""

import json
import time
from datetime import timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select, func

from workbench.agent.runs import TERMINAL, event
from workbench.configuration.runtime import current_revision
from workbench.agent.tool_contracts import SourceAction
from workbench.domain.contracts import AgentConfig, EvidenceFeedback, QueryScope, RetrievalConfig
from workbench.domain.evidence import resolve_run_source
from workbench.media.store import MediaError
from workbench.domain.scope import ScopeError, check_scope, resolve_scope
from workbench.ingestion.publication import queue_build
from workbench.ingestion.metrics import spans
from workbench.models.providers import ModelError, ProviderConfig
from workbench.security import COOKIE_NAME, current_user, membership
from workbench.storage.schema import (
    Conversation,
    IndexRevision,
    KnowledgeBase,
    QueryRun,
    RetrievalEvent,
    RunEvent,
    RunEvidence,
    Turn,
    uid, ModelCall, utcnow,
)


class Submit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=8000)
    kb_ids: list[str] = Field(default_factory=list, max_length=8)
    attachment_ids: list[str] = Field(default_factory=list, max_length=8)
    document_ids: list[str] = Field(default_factory=list, max_length=100)
    source_manifest_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    engine: Literal["legacy", "agent-v1"] = "legacy"
    agent_config: AgentConfig | None = None
    evidence_feedback: EvidenceFeedback = "off"
    stream_answer: bool = False
    source_actions: list[SourceAction] = Field(default_factory=list, max_length=4)
    request_key: str = Field(min_length=8, max_length=80)
    conversation_id: str | None = None
    config: RetrievalConfig = Field(default_factory=RetrievalConfig)

    @model_validator(mode='before')
    @classmethod
    def configured_defaults(cls, data):
        from workbench.configuration.service import query_defaults
        if not isinstance(data, dict):
            return data
        defaults = query_defaults()
        import os
        if os.environ.get('WORKBENCH_REQUEST_POLICY_JSON') and not data.get('config'):
            from workbench.domain.budgets import parse_policy
            parse_policy(os.environ['WORKBENCH_REQUEST_POLICY_JSON'])
            data={**data,'engine':data.get('engine','agent-v1'),'config':{'budget_policy':'usability-v1','profile':'standard','verify':True}}
        data = dict(data)
        explicit = data.get('config', {})
        if isinstance(explicit, dict):
            inherited = dict(defaults['retrieval'])
            if explicit.get('profile', inherited.get('profile', 'legacy')) != inherited.get('profile', 'legacy'):
                for key in ['max_model_calls', 'max_tool_calls', 'max_rounds', 'deadline_seconds', 'self_alignment']:
                    inherited.pop(key, None)
            data['config'] = {**inherited, **explicit}
        if data.get('engine') == 'agent-v1':
            agent = data.get('agent_config') or {}
            if isinstance(agent, dict):
                inherited = dict(defaults['agent'])
                if agent.get('profile', inherited.get('profile', 'standard')) != inherited.get('profile', 'standard'):
                    for key in ['max_actions', 'max_search_rounds', 'max_model_calls', 'max_tool_calls', 'deadline_seconds']:
                        inherited.pop(key, None)
                data['agent_config'] = {**inherited, **agent}
                if data['config'].get('budget_policy'):
                    data['agent_config'].setdefault('budget_policy',data['config']['budget_policy'])
                    data['agent_config'].setdefault('profile',data['config'].get('profile','standard'))
        return data

    @model_validator(mode='after')
    def required_scope(self):
        if not self.config.budget_policy and len(self.question)>2000:
            raise ValueError("question_too_long_for_policy")
        if self.engine == 'legacy' and self.evidence_feedback != 'off':
            raise ValueError('evidence_feedback_requires_agent_engine')
        if self.engine == 'legacy' and self.agent_config is not None:
            raise ValueError('agent_config_requires_agent_engine')
        if self.engine == 'agent-v1':
            if self.source_actions: raise ValueError('explicit_source_actions_require_legacy_engine')
            if self.agent_config is None: self.agent_config=AgentConfig()
        if self.config.image_policy=='off' and any(a.name=='read_image' for a in self.source_actions):
            raise ValueError('image_policy_forbids_read')
        if not self.kb_ids and not self.attachment_ids:
            raise ValueError('knowledge_or_attachment_required')
        if self.attachment_ids and not self.conversation_id:
            raise ValueError('attachment_conversation_required')
        return self


def budget_capabilities():
    import os
    from workbench.domain.budgets import parse_policy,resolve_budget,purpose_limits
    active=bool(os.environ.get('WORKBENCH_REQUEST_POLICY_JSON'))
    policy=parse_policy(os.environ.get('WORKBENCH_REQUEST_POLICY_JSON')) if active else None
    profiles={p:RetrievalConfig(budget_policy='usability-v1',profile=p,verify=True).model_dump() for p in ('fast','standard','deep')} if active else {}
    return {'effective_budget':{'policy':'usability-v1' if active else 'legacy','profiles':profiles,
        'purposes':{p:purpose_limits({'request_policy':policy},p) for p in ('answer','verification','answer_structure')} if active else {},
        'question_characters':8000 if active else 2000,'queue_wait_seconds':300 if active else None},
        'limit_units':{'question':'characters','context':'proxy_tokens','request':'utf8_bytes','deadline':'seconds',
                       'upload':'bytes; 0 disables application size cap; other media limits still apply','session_image':'52428800 bytes'}}


def router(database, settings):
    routes = APIRouter(prefix="/api")

    def session():
        with database.transaction() as db:
            yield db

    def actor(request: Request, db=Depends(session, scope="function")):
        return current_user(db, request.cookies.get(COOKIE_NAME))

    def accessible(db, user_id, run_id):
        run = db.get(QueryRun, run_id)
        if not run or run.user_id != user_id:
            raise HTTPException(404, "运行不存在")
        try:
            check_scope(db, QueryScope.model_validate(run.scope))
        except ScopeError:
            raise HTTPException(410, "来源权限或版本已失效，运行内容不可读取") from None
        return run

    def run_payload(run):
        now=utcnow()
        def aware(value):return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value
        with database.transaction() as state_db:
            started=state_db.scalar(select(func.min(RunEvent.created_at)).where(RunEvent.run_id==run.id,RunEvent.kind=='run_started'))
            pending=state_db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id==run.id,ModelCall.status=='started'))
            unknown=state_db.scalar(select(func.count()).select_from(ModelCall).where(ModelCall.run_id==run.id,ModelCall.status=='response_unknown'))
        submitted=aware(run.created_at);started=aware(started);finished=aware(run.finished_at)
        limits=run.config.get('agent_config') or run.config.get('retrieval',{})
        policy=run.config.get('retrieval',{}).get('budget_policy')
        queue_limit=300 if policy else None
        blocked=run.stop_reason if run.status in {'tool_error','scope_invalid','not_indexed'} else 'unknown_model_receipt' if unknown else None
        phase='blocked' if blocked else 'awaiting_response' if pending and run.status=='running' else run.status
        timing={'submitted_at':submitted,'started_at':started,'finished_at':finished,'observed_at':now,
            'queue_deadline':submitted+timedelta(seconds=queue_limit) if queue_limit else None,
            'execution_deadline':started+timedelta(seconds=limits['deadline_seconds']) if started and limits.get('deadline_seconds') else None,
            'queue_limit_seconds':queue_limit,'execution_limit_seconds':limits.get('deadline_seconds'),
            'queue_elapsed_seconds':max(0,((started or finished or now)-submitted).total_seconds()),
            'execution_elapsed_seconds':max(0,((finished or now)-started).total_seconds()) if started else 0}
        return {
            'execution_state':phase,'blocked_reason':blocked,'timing':timing,
            'effective_budget':{'policy':policy or 'legacy','profile':limits.get('profile','legacy'),**limits},
            "id": run.id,
            "conversation_id": run.conversation_id,
            "question": run.question,
            "status": run.status,
            "answer": run.answer,
            "citations": run.citations,
            "scope": run.scope,
            "config": run.config,
            "context_bundle": run.context_bundle,
            "verification": run.verification,
            "usage": run.usage,
            "stop_reason": run.stop_reason,
            "cancel_requested": run.cancel_requested,
            "provider_stop_status": "not_confirmed" if run.cancel_requested else None,
            "created_at": run.created_at,
            "finished_at": run.finished_at,
        }

    @routes.get('/runtime/capabilities')
    def capabilities(db=Depends(session,scope='function'),user=Depends(actor)):
        from workbench.runtime.diagnostics import snapshot
        return snapshot(db,user.id)

    @routes.get("/rag/configuration")
    def configuration(user=Depends(actor)):
        from workbench.configuration.service import query_defaults
        result = {}
        for name in ["chat", "extraction", "embedding", "rerank", "vision"]:
            config = None
            try:
                config = ProviderConfig.from_env(name)
                config.validate_ready()
                status = "configured_unverified"
            except ModelError as exc:
                status = exc.code
            result[name] = {
                "status": status,
                "provider": config.provider if config else None,
                "config_fingerprint": config.key if config else None,
                "model_revision": config.model_revision if config else None,
                "model": (config.model or None) if config else None,
                "dimensions": (config.dimensions or None) if config else None,
            }
        return {
            "providers": result,
            "query_defaults": query_defaults(),
            "real_model_validation": "pending",
            "index_backend": "LanceDB 0.38.0 / ICU",
            "budgets": RetrievalConfig().model_dump(),
            **budget_capabilities(),
        }

    @routes.get("/knowledge-bases/{kb_id}/indexes")
    def indexes(kb_id: str, db=Depends(session, scope="function"), user=Depends(actor)):
        membership(db, user.id, kb_id)
        kb = db.get(KnowledgeBase, kb_id)
        rows = db.scalars(
            select(IndexRevision)
            .where(IndexRevision.kb_id == kb_id)
            .order_by(IndexRevision.created_at.desc())
            .limit(30)
        )
        return {
            "active_revision": kb.active_index_revision_id,
            "items": [
                {
                    "id": r.id,
                    "status": r.status,
                    "text_status": r.text_status,
                    "graph_status": r.graph_status,
                    "error_code": r.error_code,
                    "job_id": r.job_id,
                    "documents": len(r.manifest["documents"]),
                    "chunks": len(
                        r.manifest.get("retrieval_chunk_ids", r.manifest["chunk_ids"])
                    ),
                    "extraction_chunks": len(
                        r.manifest.get("extraction_chunk_ids", r.manifest["chunk_ids"])
                    ),
                    "created_at": r.created_at,
                    "published_at": r.published_at,
                    "build_profile": r.manifest.get("config", {}).get("build", {}).get("profile", "reference_full"),
                    "capabilities": r.manifest.get("capabilities", ["text_hybrid", "legacy_graph", "community_reports"]),
                    "extraction_quality": r.manifest.get("extraction_quality", {}),
                    "build_stages": spans(db, r.id),
                }
                for r in rows
            ],
        }

    @routes.post("/knowledge-bases/{kb_id}/indexes", status_code=202)
    def build(kb_id: str, db=Depends(session, scope="function"), user=Depends(actor)):
        membership(db, user.id, kb_id, write=True)
        try:
            job, revision = queue_build(db, kb_id, user.id)
        except ModelError as exc:
            raise HTTPException(503, "模型配置未就绪：" + exc.code) from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"job_id": job.id, "revision_id": revision.id, "status": job.status}

    @routes.post("/indexes/{revision_id}/cleanup", status_code=202)
    def cleanup(
        revision_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        from workbench.storage.schema import Job, OutboxEvent

        revision = db.get(IndexRevision, revision_id)
        if not revision:
            raise HTTPException(404, "索引不存在")
        membership(db, user.id, revision.kb_id, write=True)
        if revision.status not in {"failed", "cancelled", "superseded", "invalidated"}:
            raise HTTPException(409, "不能清理可用或构建中的版本")
        build_job = db.get(Job, revision.job_id) if revision.job_id else None
        if build_job and build_job.status in {"queued", "running"}:
            raise HTTPException(409, "请等待构建任务结束后清理")
        kind = "purge_" + revision.id
        job = db.scalar(select(Job).where(Job.kind == kind))
        if not job:
            job = Job(
                id=uid(),
                kb_id=revision.kb_id,
                document_version_id=revision.manifest["documents"][0][
                    "document_version_id"
                ],
                kind=kind,
            )
            db.add(job)
            db.flush()
            db.add(OutboxEvent(job_id=job.id))
        return {"job_id": job.id, "status": job.status}

    @routes.post("/runs", status_code=202)
    def submit(
        body: Submit, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        # Serialize idempotency across conversations for this account.
        from workbench.storage.schema import User

        db.scalar(select(User).where(User.id == user.id).with_for_update())
        old = db.scalar(
            select(QueryRun).where(
                QueryRun.user_id == user.id, QueryRun.request_key == body.request_key
            )
        )
        if old:
            if (
                old.question != body.question
                or old.config.get("engine", "legacy") != body.engine
                or old.config.get("agent_config") != (body.agent_config.model_dump() if body.agent_config else None)
                or old.config.get("evidence_feedback", "off") != body.evidence_feedback
                or old.config.get("stream_answer", False) != body.stream_answer
                or old.config.get("source_actions", []) != [a.model_dump(mode="json") for a in body.source_actions]
                or sorted(old.scope.get("document_ids", [])) != sorted(set(body.document_ids))
                or old.scope.get("source_manifest_id") != body.source_manifest_id
                or sorted(old.scope.get("attachment_ids", [])) != sorted(set(body.attachment_ids))
                or sorted(old.scope["revisions"]) != sorted(set(body.kb_ids))
                or old.config.get("requested_retrieval", old.config["retrieval"]) != body.config.model_dump()
                or (
                    body.conversation_id and body.conversation_id != old.conversation_id
                )
            ):
                raise HTTPException(409, "幂等键已用于不同请求")
            accessible(db, user.id, old.id)
            return {
                "run_id": old.id,
                "conversation_id": old.conversation_id,
                "status": old.status,
                "duplicate": True,
            }
        try:
            scope = (resolve_scope(db, user.id, body.kb_ids) if body.kb_ids else QueryScope(user_id=user.id,revisions={},permission_epochs={}))
            if body.document_ids or body.source_manifest_id:
                from workbench.domain.scope import bind_source_scope
                scope = bind_source_scope(db, scope, body.document_ids, body.source_manifest_id)
            if body.attachment_ids:
                scope=scope.model_copy(update={'conversation_id':body.conversation_id,'attachment_ids':sorted(set(body.attachment_ids))})
                check_scope(db,scope)
        except ScopeError as exc:
            raise HTTPException(
                409, {"code": exc.code, "message": "知识库尚未完整发布或范围已失效"}
            ) from None
        needed = (
            ["chat"]
            + (
                ["embedding"]
                if body.kb_ids and (body.config.mode != "bm25" or body.config.followup or body.config.task_planning)
                else []
            )
            + (["rerank"] if body.config.rerank and body.kb_ids else [])
            + (["vision"] if body.attachment_ids or any(a.name == "read_image" for a in body.source_actions) else [])
        )
        try:
            providers = {k: ProviderConfig.from_env(k) for k in needed}
            for k in needed:
                providers[k].validate_ready()
        except ModelError as exc:
            raise HTTPException(503, "模型配置未就绪：" + exc.code) from None
        # Pin optional vision configuration without requiring it for text-only work.
        if 'vision' not in providers:
            optional_vision = ProviderConfig.from_env('vision')
            try:
                optional_vision.validate_ready()
                providers['vision'] = optional_vision
            except ModelError:
                pass
        if body.conversation_id:
            conversation = db.scalar(
                select(Conversation)
                .where(
                    Conversation.id == body.conversation_id,
                    Conversation.user_id == user.id,
                )
                .with_for_update()
            )
            if not conversation:
                raise HTTPException(404, "会话不存在")
            if conversation.legacy_id:
                raise HTTPException(409, "历史归档只读，请创建新会话")
            if conversation.active_run_id:
                raise HTTPException(409, "该会话仍有运行中的回答")
        else:
            conversation = Conversation(
                id=uid(), user_id=user.id, title=body.question[:200]
            )
            db.add(conversation)
            db.flush()
        from workbench.agent.routing import route
        effective_config, routing_trace = (route(body.question, body.config) if body.engine == "legacy" else (body.config,{"policy":"agent-v1","reason":"evidence_driven_decisions"}))
        if effective_config.graph and effective_config.graph_strategy == "legacy":
            for rid in scope.revisions.values():
                capabilities = db.get(IndexRevision, rid).manifest.get("capabilities")
                if capabilities is not None and "legacy_graph" not in capabilities:
                    raise HTTPException(409, "此版本仅发布专业图，请选择领域事实、命题传播或关系路径策略")
        run = QueryRun(
            id=uid(),
            user_id=user.id,
            conversation_id=conversation.id,
            request_key=body.request_key,
            question=body.question,
            scope=scope.model_dump(),
            config={
                **({"request_policy": __import__("workbench.domain.budgets",fromlist=["parse_policy"]).parse_policy(__import__("os").environ.get("WORKBENCH_REQUEST_POLICY_JSON"))} if effective_config.budget_policy else {}),
                "retrieval": effective_config.model_dump(),
                "requested_retrieval": body.config.model_dump(),
                "source_actions": [a.model_dump(mode="json") for a in body.source_actions],
                "stream_answer": body.stream_answer,
                "engine": body.engine,
                **({"evidence_feedback": body.evidence_feedback} if body.engine == "agent-v1" else {}),
                "agent_config": body.agent_config.model_dump() if body.agent_config else None,
                "routing": routing_trace,
                "providers": {k: v.key for k, v in providers.items()},
                "submission_config_revision": current_revision(),
            },
        )
        from workbench.runtime.admission import AdmissionPolicy,AdmissionError,admit_request
        try:
            token=admit_request(db,'query',user.id,run.id,AdmissionPolicy(
                window_seconds=settings.request_window_seconds,window_requests=settings.query_window_requests,
                user_slots=settings.user_active_slots,global_slots=settings.global_active_slots,
                lease_seconds=(body.agent_config or body.config).deadline_seconds+60+(300 if body.config.budget_policy else 0)))
        except AdmissionError as exc:raise HTTPException(429,str(exc),headers={'Retry-After':'60'}) from None
        run.config={**run.config,'admission_token':token}
        db.add(run)
        db.flush()
        conversation.active_run_id = run.id
        event(db, run.id, "queued", {"status": "queued"})
        return {
            "run_id": run.id,
            "conversation_id": conversation.id,
            "status": "queued",
            "duplicate": False,
        }

    @routes.get("/runs/{run_id}")
    def get_run(
        run_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        return run_payload(accessible(db, user.id, run_id))

    @routes.post("/knowledge-bases/{kb_id}/indexes/{revision_id}/activate")
    def activate(kb_id: str, revision_id: str, db=Depends(session,scope="function"), user=Depends(actor)):
        from workbench.ingestion.publication import activate_revision
        try:
            revision = activate_revision(db,kb_id,revision_id,user.id)
        except ScopeError as exc:
            raise HTTPException(409,exc.code) from None
        return {"active_revision":revision.id}

    @routes.get("/runs/{run_id}/retrieval")
    def retrieval(
        run_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        run = accessible(db, user.id, run_id)
        rows = db.scalars(
            select(RetrievalEvent)
            .where(RetrievalEvent.run_id == run_id)
            .order_by(RetrievalEvent.created_at)
        )
        evidence = db.scalars(select(RunEvidence).where(RunEvidence.run_id == run_id))
        return {
            "execution_events": [{"kind": e.kind, "payload": e.payload, "sequence": e.sequence,"created_at":e.created_at.isoformat()}
                for e in db.scalars(select(RunEvent).where(RunEvent.run_id == run_id,
                    RunEvent.kind.in_(["queued","run_started","draft_delta","draft_reset","final","task_plan", "task_assessment", "evidence_updated", "source_verification", "self_alignment", "tool_started", "tool_result", "agent_decision", "agent_observation", "task_revision", "agent_stopped",
                        "reranked", "rerank_skipped", "rerank_fallback", "rerank_truncated", "task_assessment_item_errors", "retrieval_stopped", "path_embedding_skipped"])).order_by(RunEvent.sequence))],
            "raw_events": [
                {"round": r.round, "channel": r.channel, **r.payload} for r in rows
            ],
            "evidence": [
                {**e.payload, "in_context": e.in_context, "cited": e.cited}
                for e in evidence
            ],
            "context_bundle": run.context_bundle,
            "citations": run.citations,
        }

    @routes.get("/runs/{run_id}/knowledge-graph")
    def knowledge_graph(
        run_id: str,
        view: Literal["cited", "related"] = "cited",
        focus: str | None = Query(None, max_length=80),
        cursor: str | None = Query(None, max_length=1024),
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        from workbench.domain.run_graph import build_run_graph, graph_page, fixed_artifacts, authorized_snapshot

        run = accessible(db, user.id, run_id)
        scope = QueryScope.model_validate(run.scope)
        db.info['asset_root'] = settings.asset_root
        evidence = []
        for row in db.scalars(select(RunEvidence).where(RunEvidence.run_id == run_id).order_by(RunEvidence.evidence_id)):
            try:
                current = resolve_run_source(db, scope, row.payload)
            except (ScopeError, MediaError, KeyError, ValueError):
                continue
            evidence.append({**current, "in_context":row.in_context, "cited":row.cited})
        accessible(db, user.id, run_id)
        saved = db.scalar(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.kind == 'knowledge_graph_snapshot').order_by(RunEvent.sequence.desc()).limit(1))
        if saved and saved.payload.get('schema_version') == 'run-graph-v1':
            graph = authorized_snapshot(saved.payload, evidence)
        else:
            graph = build_run_graph(run, evidence, fixed_artifacts(db, run.scope))
        try:
            return graph_page(graph, view=view, focus=focus, cursor=cursor)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @routes.get("/runs/{run_id}/sources/{evidence_id}")
    def source(
        run_id: str,
        evidence_id: str,
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        run = accessible(db, user.id, run_id)
        row = db.get(RunEvidence, (run_id, evidence_id))
        if not row:
            raise HTTPException(404, "证据不存在")
        item = row.payload
        try:
            db.info['asset_root'] = settings.asset_root
            current = resolve_run_source(db, QueryScope.model_validate(run.scope), item)
        except (ScopeError, MediaError):
            raise HTTPException(410, "来源已不可用") from None
        from workbench.retrieval.context import source_text
        from workbench.domain.contracts import Evidence
        display_text=source_text(Evidence.model_validate(current))
        asset_ids = current.get('asset_refs', [])
        revision = current.get('index_revision')
        return {
            **current,
            "display_text":display_text,
            "original_url": f"/api/document-versions/{current['document_version_id']}/original" if current.get('document_version_id') else None,
            "media_url": (f"/api/media/{asset_ids[0]}" + (f"?revision_id={revision}" if revision else "")) if asset_ids else None,
            "in_context": row.in_context,
            "cited": row.cited,
        }

    @routes.post("/runs/{run_id}/cancel")
    def cancel(run_id: str, db=Depends(session, scope="function"), user=Depends(actor)):
        run = db.scalar(
            select(QueryRun)
            .where(QueryRun.id == run_id, QueryRun.user_id == user.id)
            .with_for_update()
        )
        if not run:
            raise HTTPException(404, "运行不存在")
        if run.status not in TERMINAL:
            run.cancel_requested = True
            event(
                db,
                run.id,
                "cancel_requested",
                {"provider_stop_status": "not_confirmed"},
            )
        return {
            "status": run.status,
            "cancel_requested": run.cancel_requested,
            "provider_stop_status": "not_confirmed",
        }

    @routes.get("/runs/{run_id}/events")
    def events(
        run_id: str,
        request: Request,
        after: int = Query(0, ge=0),
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        accessible(db, user.id, run_id)
        last = request.headers.get("last-event-id", "")
        cursor = max(after, int(last)) if last.isdigit() else after
        cookie = request.cookies.get(COOKIE_NAME)

        def stream():
            nonlocal cursor
            end = time.monotonic() + 25
            while time.monotonic() < end:
                try:
                    with database.transaction() as transaction:
                        current = current_user(transaction, cookie)
                        run = accessible(transaction, current.id, run_id)
                        rows = transaction.scalars(
                            select(RunEvent)
                            .where(
                                RunEvent.run_id == run_id, RunEvent.sequence > cursor
                            )
                            .order_by(RunEvent.sequence)
                            .limit(100)
                        ).all()
                        done = run.status in TERMINAL
                        # Validate access again immediately before each event leaves this generator.
                    for row in rows:
                        with database.transaction() as transaction:
                            current = current_user(transaction, cookie)
                            accessible(transaction, current.id, run_id)
                        cursor = row.sequence
                        yield f"id: {cursor}\nevent: {row.kind}\ndata: {json.dumps(row.payload, ensure_ascii=False)}\n\n"
                    if done and len(rows) < 100:
                        return
                    if done:
                        continue
                except HTTPException:
                    yield 'event: access_revoked\ndata: {"status":"scope_invalid"}\n\n'
                    return
                yield ": keepalive\n\n"
                time.sleep(0.5)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @routes.get("/rag/conversations")
    def conversations(db=Depends(session, scope="function"), user=Depends(actor)):
        rows = db.scalars(
            select(Conversation)
            .where(Conversation.user_id == user.id, Conversation.legacy_id.is_(None))
            .order_by(Conversation.created_at.desc())
            .limit(50)
        )
        # Titles may contain restricted questions; hide the whole conversation if any run scope is revoked.
        result = []
        for c in rows:
            runs = db.scalars(
                select(QueryRun).where(QueryRun.conversation_id == c.id)
            ).all()
            try:
                for r in runs:
                    check_scope(db, QueryScope.model_validate(r.scope))
            except ScopeError:
                continue
            result.append({
                "id": c.id,
                "title": c.title,
                "branch_id": c.branch_id,
                "parent_id": c.parent_id,
                "active_run_id": c.active_run_id,
            })
        return result

    @routes.get("/rag/conversations/{conversation_id}")
    def conversation(
        conversation_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        c = db.get(Conversation, conversation_id)
        if not c or c.user_id != user.id:
            raise HTTPException(404, "会话不存在")
        runs = db.scalars(
            select(QueryRun)
            .join(Turn, Turn.run_id == QueryRun.id)
            .where(Turn.conversation_id == c.id)
            .order_by(Turn.position)
        )
        return {
            "id": c.id,
            "turns": [run_payload(accessible(db, user.id, r.id)) for r in runs],
            "active_run": run_payload(accessible(db, user.id, c.active_run_id)) if c.active_run_id else None,
        }

    return routes
