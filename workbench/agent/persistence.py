"""Fenced final answer/citation persistence and terminal failure classification."""

from sqlalchemy import select

from workbench.agent.runs import complete, require_run
from workbench.agent.runtime import QueryRuntime
from workbench.agent.state import State
from workbench.agent.verification import Answer, answer_text, validate_citations
from workbench.storage.schema import QueryRun, RunEvidence
from workbench.models.providers import ModelError


def save_result(run_context: QueryRuntime, state: State) -> State:
    try:
        run_context.scope_guard()
    except ModelError as exc:
        # A deadline stops further model work, not publication of completed
        # verification. require_run below still fences permissions and lease.
        if (exc.code != "run_deadline_exceeded"
                or state.get("verification", {}).get("status") != "model_supported"
                or not state.get("draft", {}).get("claims")):
            raise
    draft = Answer.model_validate(state["draft"]) if state.get("draft") else None
    citations = (
        validate_citations(draft, state["context"]["evidence_ids"]) if draft else []
    )
    with run_context.database.transaction() as db:
        run = db.scalar(
            select(QueryRun).where(QueryRun.id == run_context.run_id).with_for_update()
        )
        require_run(db, run_context.run_id, run_context.token)
        run.verification = {
            **state.get("verification", {"status": "not_run"}),
            "final_claims": [c.model_dump() for c in draft.claims] if draft else [],
        }
        for eid in citations:
            db.get(RunEvidence, (run_context.run_id, eid)).cited = True
        complete(
            db,
            run,
            state["status"],
            answer_text(draft) if draft else "未找到可用于回答的原文证据。",
            citations,
            state.get("stop") or "completed",
        )
    return {}


def save_failure(run_context: QueryRuntime, exc: Exception) -> None:
    code = getattr(exc, "code", type(exc).__name__)
    with run_context.database.transaction() as db:
        run = db.scalar(
            select(QueryRun).where(QueryRun.id == run_context.run_id).with_for_update()
        )
        if run.lease_token == run_context.token and run.status == "running":
            status = (
                "cancelled"
                if code == "cancelled"
                else "scope_invalid"
                if code
                in {"scope_invalid", "source_unavailable", "source_outside_scope"}
                else "tool_error"
            )
            run.verification = {"status": "unavailable", "error": code}
            complete(db, run, status, stop=code)
