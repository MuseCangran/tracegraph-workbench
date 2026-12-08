"""Run configuration snapshot and per-invocation lease/authorization services.

Graph State owns intermediate results. Retrieval owns vector/cache resources.
A runtime never carries hits, evidence, drafts, or mutable controller state.
"""

import json
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta, timezone
from threading import Event, Thread
from typing import Iterator

from sqlalchemy import func, select

from workbench.agent.runs import event, require_run
from workbench.agent.tool_contracts import RunContext
from workbench.domain.contracts import (
    AgentConfig,
    QueryScope,
    RetrievalConfig,
)
from workbench.domain.scope import ScopeError, check_scope
from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import (
    ModelCall,
    QueryRun,
    RunEvent,
    Turn,
    utcnow,
)


@dataclass(frozen=True)
class QuerySpec:
    # A single persisted configuration snapshot; consumers must not mutate it.
    scope: QueryScope
    config: RetrievalConfig
    engine: str
    agent_config: AgentConfig | None
    question: str
    conversation_id: str
    deadline: float
    provider_keys: dict[str, str]
    source_actions: list[dict]
    stream_answer: bool
    request_policy: dict | None = None

    @property
    def limits(self):
        return self.agent_config or self.config


def load_spec(database: Database, run_id: str) -> QuerySpec:
    with database.transaction() as db:
        run = db.get(QueryRun, run_id)
        scope = QueryScope.model_validate(run.scope)
        config = RetrievalConfig.model_validate(run.config["retrieval"])
        engine = run.config.get("engine", "legacy")
        agent_config = (
            AgentConfig.model_validate(run.config.get("agent_config") or {})
            if engine == "agent-v1"
            else None
        )
        limits = agent_config or config
        started_at = (
            db.scalar(
                select(func.min(RunEvent.created_at)).where(
                    RunEvent.run_id == run_id, RunEvent.kind == "run_started"
                )
            )
            or run.created_at
        )
        created = (
            started_at.replace(tzinfo=timezone.utc)
            if started_at.tzinfo is None
            else started_at
        )
        return QuerySpec(
            scope=scope,
            config=config,
            engine=engine,
            agent_config=agent_config,
            question=run.question,
            conversation_id=run.conversation_id,
            deadline=created.timestamp() + limits.deadline_seconds,
            provider_keys=run.config["providers"],
            source_actions=run.config.get("source_actions", []),
            stream_answer=run.config.get("stream_answer", False),
            request_policy=run.config.get("request_policy"),
        )


_IDENTIFIERS = {
    "product": re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+(?![A-Za-z0-9_-])"),
    "fault_code": re.compile(r"(?<![A-Za-z0-9_])E[0-9]+(?![A-Za-z0-9_])", re.I),
    "business_version": re.compile(r"(?<![A-Za-z0-9_.])V[0-9]+(?:\.[0-9]+)+(?![A-Za-z0-9_]|\.[0-9])", re.I),
}
_DECLARATION = re.compile(
    r"^\s*(?:correction\b|(?:(?:my|our|the|current|actual)\s+)*"
    r"(?:models?|products?|versions?|fault code|error code)\b"
    r"|(?:(?:我的|我们的|当前|实际)\s*)?(?:型号|产品|版本|故障码|错误码|更正))", re.I,
)
_CORRECTION = re.compile(
    r"^\s*(?:(?:actually|instead|sorry|no|不|更正)[,，:：]?\s*)?(?:please\s+)?"
    r"(?:use\b|switch to\b|change to\b|(?:i|we) (?:use|am using|are using)\b"
    r"|改用|换成|切换到|我(?:们)?(?:使用|用))", re.I,
)
_STATEMENT_END = re.compile(r"([。！？!?;；\n]|\.(?![0-9]))")
_FIELDS = frozenset(_IDENTIFIERS)


def declared_constraints(question: str) -> dict[str, str | None]:
    """Read user-stated identifiers verbatim. A present null marks ambiguity."""
    parts = _STATEMENT_END.split(question)
    statement = " ".join(
        part for part, terminator in zip(parts[::2], [*parts[1::2], ""])
        if terminator not in {"?", "？"} and not re.search(r"[吗么]\s*$", part)
        and (_DECLARATION.match(part) or _CORRECTION.match(part))
    )
    result = {}
    for key, pattern in _IDENTIFIERS.items():
        matches = {match.group().casefold(): match.group() for match in pattern.finditer(statement)}
        if matches:
            result[key] = next(iter(matches.values())) if len(matches) == 1 else None
    return result


def _within_current_scope(prior: QueryScope, current: QueryScope) -> bool:
    return (
        prior.user_id == current.user_id
        and all(current.revisions.get(kb) == revision for kb, revision in prior.revisions.items())
        and (not current.document_ids or set(prior.document_ids) <= set(current.document_ids))
        and set(prior.attachment_ids) <= set(current.attachment_ids)
    )


@dataclass(frozen=True)
class QueryRuntime:
    database: Database
    settings: Settings
    run_id: str
    token: str
    spec: QuerySpec

    def guard(self) -> float:
        remaining = self.spec.deadline - time.time()
        if remaining <= 0:
            raise ModelError("run_deadline_exceeded")
        with self.database.transaction() as db:
            require_run(db, self.run_id, self.token)
            count = db.scalar(
                select(func.count())
                .select_from(ModelCall)
                .where(ModelCall.run_id == self.run_id)
            )
            if count >= self.spec.limits.max_model_calls:
                raise ModelError("model_call_budget_exceeded")
        return remaining

    def scope_guard(self) -> None:
        if time.time() > self.spec.deadline:
            raise ModelError("run_deadline_exceeded")
        with self.database.transaction() as db:
            require_run(db, self.run_id, self.token)

    def room_for(self, calls: int) -> bool:
        with self.database.transaction() as db:
            used = db.scalar(
                select(func.count())
                .select_from(ModelCall)
                .where(ModelCall.run_id == self.run_id)
            )
        return used + calls <= self.spec.limits.max_model_calls

    def emit(self, kind: str, payload: dict) -> None:
        with self.database.transaction() as db:
            require_run(db, self.run_id, self.token)
            event(db, self.run_id, kind, payload)

    def provider(self, kind: str) -> Provider:
        cfg = ProviderConfig.from_env(kind)
        if kind not in self.spec.provider_keys:
            raise ModelError("provider_not_configured_for_run")
        if cfg.key != self.spec.provider_keys[kind]:
            raise ModelError("provider_config_changed")
        return Provider(cfg, self.database, run_id=self.run_id, guard=self.guard, run_token=self.token,
            request_policy={"profile":self.spec.config.profile,"request_policy":self.spec.request_policy}
            if self.spec.config.budget_policy else None)

    def history_for_query(self) -> list[dict]:
        # Reauthorize each time, including after a slow retrieval/model call.
        from workbench.agent.controller import clip_utf8

        history = []
        expanded = bool(self.spec.config.budget_policy)
        window = 6 if expanded else 3
        byte_limit = 12000 if expanded else 2000
        question = self.spec.question
        resolve_reference = (
            self.spec.engine == "agent-v1"
            and re.search(r"\b(it|its|this|that|those)\b|它|这个|那个|该型号|该故障", question, re.I)
        )
        current = declared_constraints(question) if resolve_reference else {}
        remaining = _FIELDS - current.keys() if resolve_reference else set()
        product = current.get("product")
        current_product_confirmed = not product
        if "product" in current and product is None:
            remaining = set()
        resolved = dict(current)
        constraints = {}
        with self.database.transaction() as db:
            require_run(db, self.run_id, self.token)
            query = (
                select(QueryRun, Turn.position)
                .join(Turn, Turn.run_id == QueryRun.id)
                .where(
                    Turn.conversation_id == self.spec.conversation_id,
                    QueryRun.user_id == self.spec.scope.user_id,
                    QueryRun.id != self.run_id,
                )
                .order_by(Turn.position.desc())
            )
            for prior, position in db.execute(query.execution_options(yield_per=32)):
                if len(history) >= window and not remaining:
                    break
                try:
                    scope = QueryScope.model_validate(prior.scope)
                    if not _within_current_scope(scope, self.spec.scope):
                        continue
                    check_scope(db, scope)
                except ScopeError:
                    continue

                if resolve_reference:
                    declared = declared_constraints(prior.question)
                    if "product" in declared:
                        prior_product = declared["product"]
                        if not prior_product or (product and product.casefold() != prior_product.casefold()):
                            if not current_product_confirmed:
                                constraints.clear()
                            break
                        product = product or prior_product
                        current_product_confirmed = True
                    for key in remaining & declared.keys():
                        value = declared[key]
                        resolved[key] = value
                        if value is not None:
                            constraints[key] = {"value": value, "turn": position}
                        remaining.remove(key)
                    if any(
                        value is None or (key in resolved and (resolved[key] or "").casefold() != value.casefold())
                        for key, value in declared.items()
                    ):
                        continue

                if len(history) < window:
                    # An older KB-wide user statement can carry a constraint.
                    # Its answer may quote documents outside the current selection.
                    answer = prior.answer if scope.document_ids or not self.spec.scope.document_ids else ""
                    history.append({
                        "question": clip_utf8(prior.question, 1200 if expanded else 600),
                        "answer": clip_utf8(answer, 800 if expanded else 300),
                    })

        retained = []
        if constraints and current_product_confirmed:
            retained.append({
                "user_constraints": constraints,
                "instruction": "Latest authorized user constraints for reference resolution only. "
                               "Prefer values explicitly supplied in the current question. "
                               "Earlier answers and constraints are not source evidence.",
            })
        for entry in history:
            if len(json.dumps([*retained, entry], ensure_ascii=False).encode()) <= byte_limit:
                retained.append(entry)
        return list(reversed(retained))

    def tool_context(self, round: int = 1, **adapters) -> RunContext:
        return RunContext(
            database=self.database,
            settings=self.settings,
            run_id=self.run_id,
            token=self.token,
            scope=self.spec.scope,
            config=self.spec.config,
            deadline=self.spec.deadline,
            provider=self.provider,
            retrieval_round=round,
            agent_config=self.spec.agent_config,
            question=self.spec.question,
            original_question=self.spec.question,
            history_loader=self.history_for_query
            if self.spec.engine == "agent-v1"
            else None,
            **adapters,
        )

    @contextmanager
    def heartbeat(self) -> Iterator[None]:
        stopped = Event()

        def heartbeat():
            from sqlalchemy import update

            while not stopped.wait(10):
                try:
                    with self.database.transaction() as db:
                        changed = db.execute(
                            update(QueryRun)
                            .where(
                                QueryRun.id == self.run_id,
                                QueryRun.lease_token == self.token,
                                QueryRun.status == "running",
                            )
                            .values(lease_expires_at=utcnow() + timedelta(seconds=45))
                        )
                        if not changed.rowcount:
                            return
                except Exception:
                    return

        pulse = Thread(target=heartbeat, daemon=True)
        pulse.start()
        try:
            yield
        finally:
            stopped.set()
            pulse.join(timeout=2)
