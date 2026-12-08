"""Feedback needs human annotation; historical scoring never regenerates answers."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from workbench.domain.contracts import QueryScope, RetrievalConfig, fingerprint
from workbench.domain.scope import ScopeError, check_scope
from workbench.evaluation.replay import Annotation, historical_metrics
from workbench.security import COOKIE_NAME, current_user
from workbench.storage.schema import (
    Conversation,
    EvaluationCase,
    EvaluationRun,
    QueryRun,
    uid,
)


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    dataset: str = Field(default="development-feedback", max_length=120, min_length=1)


def router(database):
    routes = APIRouter(prefix="/api")

    def session():
        with database.transaction() as db:
            yield db

    def actor(request: Request, db=Depends(session, scope="function")):
        return current_user(db, request.cookies.get(COOKIE_NAME))

    def owned_run(db, user_id, rid):
        run = db.get(QueryRun, rid)
        if not run or run.user_id != user_id:
            raise HTTPException(404, "运行不存在")
        try:
            check_scope(db, QueryScope.model_validate(run.scope))
        except ScopeError:
            raise HTTPException(410, "原运行来源权限或版本失效，不可完整评估") from None
        return run

    def owned_case(db, user_id, cid):
        case = db.get(EvaluationCase, cid)
        if not case or case.user_id != user_id:
            raise HTTPException(404, "案例不存在")
        owned_run(db, user_id, case.source_run_id)
        return case

    @routes.post("/evaluation-cases", status_code=201)
    def feedback(
        body: Feedback, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        owned_run(db, user.id, body.run_id)
        case = EvaluationCase(
            id=uid(), user_id=user.id, source_run_id=body.run_id, dataset=body.dataset
        )
        db.add(case)
        return {"id": case.id, "status": "needs_annotation"}

    @routes.get("/evaluation-cases")
    def cases(db=Depends(session, scope="function"), user=Depends(actor)):
        rows = db.scalars(
            select(EvaluationCase)
            .where(EvaluationCase.user_id == user.id)
            .order_by(EvaluationCase.created_at.desc())
            .limit(100)
        )
        result = []
        for case in rows:
            try:
                owned_run(db, user.id, case.source_run_id)
            except HTTPException:
                continue
            result.append(
                {
                    "id": case.id,
                    "run_id": case.source_run_id,
                    "dataset": case.dataset,
                    "version": case.version,
                    "status": case.status,
                    "annotation": case.annotation,
                }
            )
        return result

    @routes.get("/evaluation-cases/{case_id}/sources")
    def annotation_sources(
        case_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        from workbench.domain.evidence import hydrate
        from workbench.storage.schema import RevisionChunk

        case = owned_case(db, user.id, case_id)
        run = owned_run(db, user.id, case.source_run_id)
        scope = QueryScope.model_validate(run.scope)
        items = []
        for kb, rid in scope.revisions.items():
            ids = db.scalars(
                select(RevisionChunk.chunk_id)
                .where(RevisionChunk.revision_id == rid)
                .order_by(RevisionChunk.chunk_id)
                .limit(201)
            ).all()
            if len(ids) > 200:
                raise HTTPException(
                    409,
                    "该版本超过网页标注的 200 块上限，请使用评测 CLI 的版本化来源标注",
                )
            for cid in ids:
                items.append(hydrate(db, scope, cid, kb, []).model_dump())
        return items

    @routes.put("/evaluation-cases/{case_id}")
    def annotate(
        case_id: str,
        body: Annotation,
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        case = owned_case(db, user.id, case_id)
        if not body.human_reviewed:
            raise HTTPException(422, "需明确人工核对标注")
        # Validate and freeze original version/span bindings at annotation time.
        try:
            checked = historical_metrics(db, user.id, case.source_run_id, body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        case.annotation = {
            **body.model_dump(),
            "source_bindings": checked["source_bindings"],
        }
        case.version += 1
        case.status = "annotated"
        return {
            "id": case.id,
            "version": case.version,
            "annotation_hash": fingerprint(case.annotation),
        }

    @routes.post("/evaluation-cases/{case_id}/historical")
    def historical(
        case_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        case = owned_case(db, user.id, case_id)
        if case.status != "annotated":
            raise HTTPException(409, "案例尚未人工标注")
        try:
            result = historical_metrics(
                db,
                user.id,
                case.source_run_id,
                Annotation.model_validate(case.annotation),
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        evaluation = EvaluationRun(
            id=uid(),
            user_id=user.id,
            case_id=case.id,
            query_run_id=case.source_run_id,
            mode="historical",
            config={"case_version": case.version, "annotation": case.annotation},
            result=result,
        )
        db.add(evaluation)
        return {"id": evaluation.id, **result}

    @routes.post("/evaluation-cases/{case_id}/strategy", status_code=202)
    def strategy(
        case_id: str,
        body: RetrievalConfig,
        db=Depends(session, scope="function"),
        user=Depends(actor),
    ):
        from workbench.agent.runs import event

        case = owned_case(db, user.id, case_id)
        if case.status != "annotated":
            raise HTTPException(409, "案例尚未人工标注")
        old = owned_run(db, user.id, case.source_run_id)
        fixed_fields = {
            "top_k",
            "rrf_k",
            "context_tokens",
            "max_model_calls",
            "max_tool_calls",
            "max_rounds",
            "deadline_seconds",
        }
        original = RetrievalConfig.model_validate(old.config["retrieval"])
        if any(getattr(body, key) != getattr(original, key) for key in fixed_fields):
            raise HTTPException(
                422,
                "策略对照必须保持原运行的召回数量、RRF 常数和全部预算；只变更显式组件开关",
            )
        # Exact same pinned corpus and provider fingerprints. Different run and branch.
        conversation = Conversation(
            id=uid(), user_id=user.id, title="策略对照：" + old.question[:160]
        )
        db.add(conversation)
        db.flush()
        run = QueryRun(
            id=uid(),
            user_id=user.id,
            conversation_id=conversation.id,
            request_key=uid(),
            question=old.question,
            scope=old.scope,
            config={**old.config, "retrieval": body.model_dump()},
        )
        db.add(run)
        db.flush()
        conversation.active_run_id = run.id
        event(db, run.id, "queued", {"strategy_rerun_of": old.id})
        evaluation = EvaluationRun(
            id=uid(),
            user_id=user.id,
            case_id=case.id,
            query_run_id=run.id,
            mode="strategy",
            config={"case_version": case.version, "annotation": case.annotation},
            result={"status": "pending_query", "scores": None},
        )
        db.add(evaluation)
        return {
            "evaluation_id": evaluation.id,
            "run_id": run.id,
            "original_run_id": old.id,
            "status": "pending_query",
        }

    @routes.post("/evaluations/{evaluation_id}/score")
    def score(
        evaluation_id: str, db=Depends(session, scope="function"), user=Depends(actor)
    ):
        row = db.get(EvaluationRun, evaluation_id)
        if not row or row.user_id != user.id:
            raise HTTPException(404, "评测不存在")
        owned_run(db, user.id, row.query_run_id)
        try:
            result = historical_metrics(
                db,
                user.id,
                row.query_run_id,
                Annotation.model_validate(row.config["annotation"]),
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        row.result = {**result, "mode": row.mode}
        return {"id": row.id, **row.result}

    return routes
