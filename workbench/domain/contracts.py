"""Versioned, JSON-serializable RAG contracts. Scores are never probabilities."""

import hashlib
import json
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    ANSWERED = "answered"
    NOT_INDEXED = "not_indexed"
    SCOPE_INVALID = "scope_invalid"
    NO_EVIDENCE = "no_evidence"
    TOOL_ERROR = "tool_error"
    PARTIAL = "partial"
    REFUSED = "refused"
    CANCELLED = "cancelled"


EvidenceFeedback = Literal["off", "observe", "bounded"]


class QueryScope(Contract):
    user_id: str
    revisions: dict[str, str]
    permission_epochs: dict[str, int]
    conversation_id: str | None = None
    attachment_ids: list[str] = Field(default_factory=list)
    document_ids: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)
    allowed_chunk_ids: list[str] = Field(default_factory=list, exclude_if=lambda v: not v)
    source_manifest_id: str | None = Field(default=None, exclude_if=lambda v: v is None)


class RetrievalConfig(Contract):
    budget_policy: Literal["usability-v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    algorithm_version: Literal["specialized-v1"] = "specialized-v1"
    profile: Literal["legacy", "fast", "standard", "deep"] = "legacy"
    graph_strategy: Literal["legacy", "og_domain", "proposition_ppr_beam", "relational_path", "ensemble"] = "legacy"
    selection_strategy: Literal["legacy", "og_reference", "og_budgeted", "task_path_coverage"] = "legacy"
    adaptive_routing: bool = False
    task_planning: bool = False
    source_verification: bool = False
    self_alignment: bool = False
    seed_expansion: bool = True
    graph_organization: Literal['none', 'kg2_mst'] = 'none'
    image_policy: Literal['off','auto','fixed'] = 'auto'
    evaluation_selection: Literal['atomic','flat_top_k'] = 'atomic'
    projection_mode: Literal['full_cached','local_seeded'] = 'full_cached'
    projection_max_nodes: int = Field(500,ge=8,le=20000)
    projection_max_edges: int = Field(2000,ge=8,le=100000)

    mode: Literal["dense", "bm25", "hybrid"] = "hybrid"
    top_k: int = Field(20, ge=1, le=100)
    rrf_k: int = Field(60, ge=1, le=200)
    graph: bool = False
    rerank: bool = False
    followup: bool = False
    rewrite: bool = False
    decompose: bool = False
    adjacent: bool = False
    parent_context: bool = True
    verify: bool = False
    cache: bool = False
    context_budget_unit: Literal['strategy_default','utf8_bytes'] = 'strategy_default'
    context_tokens: int = Field(6000, ge=256, le=32000)
    max_model_calls: int = Field(6, ge=1, le=32)
    max_tool_calls: int = Field(6, ge=1, le=32)
    max_rounds: int = Field(2, ge=1, le=6)
    deadline_seconds: int = Field(120, ge=10, le=900)

    @model_validator(mode="before")
    @classmethod
    def profile_defaults(cls, value):
        if isinstance(value,dict) and value.get("budget_policy") == "usability-v1":
            from workbench.domain.budgets import resolve_budget
            defaults=resolve_budget("usability-v1",value.get("profile","standard"),"legacy")
            return {**{k:v for k,v in defaults.items() if k in cls.model_fields},**value}
        if isinstance(value, dict) and value.get("profile", "legacy") != "legacy":
            defaults = {"fast": (6, 2, 6), "standard": (14, 3, 12), "deep": (24, 4, 20)}
            if value.get("profile") in defaults:
                calls, rounds, tools = defaults[value["profile"]]
                value = {"max_model_calls": calls, "max_rounds": rounds, "max_tool_calls": tools, "deadline_seconds": {"fast":120,"standard":180,"deep":300}[value["profile"]], **value}
        return value

    @model_validator(mode="after")
    def profile_limits(self):
        calls, rounds, tools = {"legacy": (8, 2, 6), "fast": (6, 2, 6), "standard": (14, 3, 12), "deep": (24, 4, 20)}[self.profile]
        if self.budget_policy:
            from workbench.domain.budgets import PROFILES
            limits=PROFILES[self.profile]
            calls,rounds,tools=(limits[k] for k in ("max_model_calls","max_rounds","max_tool_calls"))
            if self.context_tokens>limits["context_tokens"] or self.deadline_seconds>limits["deadline_seconds"]:
                raise ValueError("profile_budget_exceeded")
        elif self.context_tokens>16000 or self.deadline_seconds>300:
            raise ValueError("legacy_budget_exceeded")
        if self.max_model_calls > calls or self.max_rounds > rounds or self.max_tool_calls > tools:
            raise ValueError("profile_budget_exceeded")
        if self.source_verification and not self.verify:
            raise ValueError("source_verification_requires_verify")
        if self.graph_strategy != "legacy" and self.selection_strategy == "legacy":
            raise ValueError("specialized_requires_atomic_group_selection")
        if self.graph_organization != 'none' and self.graph_strategy == 'legacy':
            raise ValueError('graph_organization_requires_specialized_strategy')
        if self.self_alignment and (self.profile != "deep" or not self.verify):
            raise ValueError("self_alignment_requires_deep_verification")
        return self


class AgentConfig(Contract):
    budget_policy: Literal["usability-v1"] | None = Field(default=None, exclude_if=lambda value: value is None)
    profile: Literal['fast','standard','deep'] = 'standard'
    max_actions: int = Field(default=8,ge=1,le=16)
    max_search_rounds: int = Field(default=4,ge=1,le=6)
    max_vision_calls: int = Field(default=4,ge=0,le=4)
    max_model_calls: int = Field(default=14,ge=1,le=32)
    max_tool_calls: int = Field(default=12,ge=1,le=24)
    deadline_seconds: int = Field(default=180,ge=10,le=900)

    @model_validator(mode='before')
    @classmethod
    def defaults(cls,value):
        if isinstance(value,dict) and value.get("budget_policy") == "usability-v1":
            from workbench.domain.budgets import resolve_budget
            defaults=resolve_budget("usability-v1",value.get("profile","standard"),"agent-v1")
            return {**{k:v for k,v in defaults.items() if k in cls.model_fields},**value}
        if isinstance(value,dict):
            profile=value.get('profile','standard')
            if profile in {'fast','standard','deep'}:
                actions,rounds,calls,tools,seconds={'fast':(4,2,6,6,120),'standard':(8,4,14,12,180),'deep':(12,4,24,20,300)}[profile]
                return {'max_actions':actions,'max_search_rounds':rounds,'max_model_calls':calls,'max_tool_calls':tools,'deadline_seconds':seconds,**value}
        return value

    @model_validator(mode='after')
    def limits(self):
        limits={'fast':(4,2,6,6,120),'standard':(8,4,14,12,180),'deep':(12,4,24,20,300)}[self.profile]
        if self.budget_policy:
            from workbench.domain.budgets import PROFILES
            limits=tuple(PROFILES[self.profile][k] for k in ("max_actions","max_search_rounds","max_model_calls","max_tool_calls","deadline_seconds"))
        if any(actual>limit for actual,limit in zip((self.max_actions,self.max_search_rounds,self.max_model_calls,self.max_tool_calls,self.deadline_seconds),limits)):
            raise ValueError('agent_profile_budget_exceeded')
        return self


class SourceSpan(Contract):
    block_id: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    locator: dict
    kind: str
    extraction_method: str = "original_text"


class RetrievalHit(Contract):
    query_id: str
    round: int = Field(ge=1, le=6)
    channel: Literal["dense", "bm25", "graph"]
    kb_id: str
    index_revision: str
    chunk_id: str
    rank: int = Field(ge=1)
    score: float | None
    elapsed_ms: float
    config_fingerprint: str
    graph_paths: list[dict] = Field(default_factory=list)
    retriever_id: str = "legacy"
    subquestion_id: str = "original"
    query_family: str = "original"


class Evidence(Contract):
    evidence_id: str
    kb_id: str | None = None
    index_revision: str | None = None
    document_id: str | None = None
    document_version_id: str | None = None
    content_revision_id: str | None = None
    document_name: str
    source_metadata: dict[str, str] = Field(default_factory=dict, exclude_if=lambda v: not v)
    document_sha256: str = ""
    chunk_id: str | None = None
    excerpt: str
    spans: list[SourceSpan]
    retrieval_text: str
    retrieved_by: list[str]
    graph_paths: list[dict] = Field(default_factory=list)
    origin: Literal["retrieved", "adjacent", "parent"] = "retrieved"
    asset_refs: list[str] = Field(default_factory=list)
    observation_refs: list[str] = Field(default_factory=list)

    source_kind: Literal["text", "image", "table"] = "text"
    observations: list[dict] = Field(default_factory=list)
    table_result: dict | None = None
    locator: dict | None = None


class ContextBundle(Contract):
    evidence_ids: list[str]
    additions: list[str]
    omitted: list[dict]
    sent_text: str
    sent_text_hash: str
    estimated_tokens: int
    token_budget: int
    estimation: str = "utf8_bytes_upper_bound"
    graph_path_status: list[dict] = Field(default_factory=list)
    renderer: str = "legacy-v1"
    selection_trace: list[dict] = Field(default_factory=list)
    candidate_order: list[str] = Field(default_factory=list)
