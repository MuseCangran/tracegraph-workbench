"""Durable user-owned runs, fenced execution and idempotent branch appends."""

from datetime import timedelta, timezone

from sqlalchemy import func, select

from workbench.configuration.runtime import current_revision

from workbench.domain.contracts import QueryScope
from workbench.domain.scope import ScopeError, check_scope
from workbench.storage.schema import (
    Conversation,
    ModelCall,
    QueryRun,
    RunEvent,
    Turn,
    uid,
    utcnow,
)

TERMINAL = {
    "answered",
    "partial",
    "refused",
    "not_indexed",
    "no_evidence",
    "scope_invalid",
    "tool_error",
    "cancelled",
}


def event(db, run_id, kind, payload):
    # All event writers acquire the run row lock first.
    db.scalar(select(QueryRun).where(QueryRun.id == run_id).with_for_update())
    number = (
        db.scalar(select(func.max(RunEvent.sequence)).where(RunEvent.run_id == run_id))
        or 0
    ) + 1
    if kind in {'draft_delta','draft_reset','final','cancelled','tool_error','scope_invalid'}:
        previous=db.scalar(select(RunEvent).where(RunEvent.run_id==run_id,
            RunEvent.kind.in_(['draft_delta','draft_reset'])).order_by(RunEvent.sequence.desc()).limit(1))
        payload={**payload,'run_id':run_id,'sequence':number,
            'draft_version':payload.get('draft_version',previous.payload.get('draft_version',0) if previous else 0)}
    db.add(RunEvent(run_id=run_id, sequence=number, kind=kind, payload=payload))


def claim_run(database, run_id):
    with database.transaction() as db:
        run = db.scalar(select(QueryRun).where(QueryRun.id == run_id).with_for_update())
        if not run or run.status in TERMINAL:
            return None
        if (
            run.status == "running"
            and run.lease_expires_at
            and (
                run.lease_expires_at.replace(tzinfo=timezone.utc)
                if run.lease_expires_at.tzinfo is None
                else run.lease_expires_at
            )
            > utcnow()
        ):
            return None
        if run.config.get('retrieval',{}).get('budget_policy') and run.status=='queued':
            created=run.created_at.replace(tzinfo=timezone.utc) if run.created_at.tzinfo is None else run.created_at
            if (utcnow()-created).total_seconds()>300:
                complete(db,run,'tool_error',stop='queue_wait_exceeded')
                return None
        if run.cancel_requested:
            complete(db, run, "cancelled", stop="user_cancelled_before_execution")
            return None
        if run.config.get('admission_token'):
            from workbench.runtime.admission import require_admission,AdmissionError
            try:require_admission(db,'query',run.id,run.config['admission_token'])
            except AdmissionError:
                complete(db,run,'tool_error',stop='admission_lease_expired')
                return None
        try:
            check_scope(db, QueryScope.model_validate(run.scope))
        except ScopeError:
            complete(db, run, "scope_invalid", stop="scope_invalid")
            return None
        from workbench.storage.schema import ModelCall

        for call in db.scalars(
            select(ModelCall).where(
                ModelCall.run_id == run_id, ModelCall.status == "started"
            )
        ):
            call.status = "response_unknown"
            call.details = {
                **call.details,
                "interrupted": True,
                "provider_processing": "unknown",
            }
        if run.config.get('retrieval',{}).get('budget_policy') and run.config.get('admission_token'):
            from workbench.storage.schema import AdmissionLease
            lease=db.get(AdmissionLease,('query',run.id))
            first=db.scalar(select(func.min(RunEvent.created_at)).where(RunEvent.run_id==run.id,RunEvent.kind=='run_started')) or utcnow()
            if first.tzinfo is None:first=first.replace(tzinfo=timezone.utc)
            expires=lease.expires_at.replace(tzinfo=timezone.utc) if lease.expires_at.tzinfo is None else lease.expires_at
            limits=run.config.get('agent_config') or run.config['retrieval']
            lease.expires_at=min(expires,first+timedelta(seconds=limits['deadline_seconds']+60))
        token = uid()
        run.status = "running"
        run.lease_token = token
        run.lease_expires_at = utcnow() + timedelta(seconds=45)
        event(
            db,
            run.id,
            "run_started",
            {
                "resumed": bool(run.context_bundle),
                "provider_retry_risk": "unknown_after_interruption",
                "execution_config_revision": current_revision(),
            },
        )
        return token


def require_run(db, run_id, token):
    run = db.get(QueryRun, run_id, populate_existing=True)
    if not run or run.lease_token != token or run.status != "running":
        raise ScopeError("lease_lost")
    if run.cancel_requested:
        raise ScopeError("cancelled")
    if run.config.get('admission_token'):
        from workbench.runtime.admission import require_admission,AdmissionError
        try:require_admission(db,'query',run.id,run.config['admission_token'])
        except AdmissionError:raise ScopeError('admission_lease_expired') from None
    check_scope(db, QueryScope.model_validate(run.scope))
    return run


def complete(db, run, status, answer=None, citations=None, stop=None):
    db.scalar(select(QueryRun).where(QueryRun.id==run.id).with_for_update())
    if run.status in TERMINAL: return
    if status in {'answered','partial','refused','no_evidence'}:
        from workbench.agent.streaming import finalize_draft
        finalize_draft(db,run.id,answer)
    # Persist attempted/unknown calls on every terminal path, including failures.
    calls = db.scalars(select(ModelCall).where(ModelCall.run_id == run.id)).all()
    tools = db.scalars(
        select(RunEvent).where(
            RunEvent.run_id == run.id, RunEvent.kind == "tool_started"
        )
    ).all()
    run.usage = {
        "calls": [
            {"id": c.id, "purpose": c.purpose, "status": c.status, **c.details}
            for c in calls
        ],
        "tool_calls": sum(e.payload["cost"] for e in tools),
        "unknown_usage_calls": sum(c.details.get("usage") is None for c in calls),
    }
    if run.config.get('admission_token'):
        from workbench.runtime.admission import release_request
        release_request(db,'query',run.id,run.config['admission_token'])
    if run.config.get('retrieval',{}).get('budget_policy') and run.config.get('finalization_reservation'):
        event(db,run.id,'finalization_reservation_released',{'unused':run.config['finalization_reservation']})
        run.config={**run.config,'finalization_reservation':{}}
    run.status = status
    run.answer = answer
    run.citations = citations or []
    from workbench.domain.run_graph import capture_run_graph
    event(db, run.id, 'knowledge_graph_snapshot', capture_run_graph(db, run))
    run.stop_reason = stop
    run.finished_at = utcnow()
    run.lease_token = None
    run.lease_expires_at = None
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.id == run.conversation_id)
        .with_for_update()
    )
    if not db.scalar(select(Turn).where(Turn.run_id == run.id)):
        db.add(
            Turn(
                conversation_id=conversation.id,
                position=conversation.next_position,
                run_id=run.id,
            )
        )
        conversation.next_position += 1
    if conversation.active_run_id == run.id:
        conversation.active_run_id = None
    event(
        db,
        run.id,
        "final"
        if status in {"answered", "partial", "refused", "no_evidence"}
        else status,
        {
            "status": status,
            "answer": answer,
            "citations": citations or [],
            "stop_reason": stop,
        },
    )


def dispatch_runs(database, send):
    with database.transaction() as db:
        rows = db.scalars(
            select(QueryRun)
            .where(
                (QueryRun.status == "queued")
                | (
                    (QueryRun.status == "running")
                    & (QueryRun.lease_expires_at < utcnow())
                )
            )
            .order_by(QueryRun.created_at)
            .limit(20)
        ).all()
        ids = [r.id for r in rows]
    for rid in ids:
        send(rid)
    return len(ids)
