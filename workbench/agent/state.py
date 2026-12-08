"""Checkpointed graph updates; each node returns only the fields it changes."""

from typing import TypedDict


class State(TypedDict, total=False):
    query: str
    queries: list[str]
    query_tasks: dict[str,str]
    hits: list[dict]
    evidence: list[dict]
    context: dict
    answer_parse: dict
    draft: dict
    verification: dict
    status: str
    stop: str | None
    tool_calls: int
    missing: list[str]
    round: int
    task_plan: dict
    ledger: dict
    seen_queries: list[str]
    agent_evidence: list[dict]
    agent_state: dict
    evidence_coverage: dict
    evidence_feedback_result: dict
