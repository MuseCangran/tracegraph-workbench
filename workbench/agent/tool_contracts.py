"""Validated actions carry no authorization; RunContext is server constructed."""
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, Literal

from pydantic import Field, TypeAdapter, model_validator
from workbench.domain.contracts import Contract, QueryScope, RetrievalConfig
from workbench.domain.media import VisualObservation
from workbench.agent.task_graph import TaskPlan


class SearchText(Contract):
    name: Literal['search_text']
    query: str = Field(min_length=1, max_length=2000)
    task_id: str = Field(min_length=1)


class SearchGraph(SearchText):
    name: Literal['search_graph']


class ReadSource(Contract):
    name: Literal['read_source']
    evidence_id: str = Field(min_length=1, max_length=80)


class ReadImage(Contract):
    name: Literal['read_image']
    asset_ids: list[str] = Field(min_length=1, max_length=2)
    regions: list[tuple[float,float,float,float] | None] | None = None
    question: str = Field(min_length=1, max_length=2000)
    task_id: str = Field(min_length=1)

    @model_validator(mode='after')
    def aligned(self):
        if len(set(self.asset_ids)) != len(self.asset_ids) or (self.regions is not None and len(self.regions) != len(self.asset_ids)):
            raise ValueError('invalid_image_regions')
        return self


class TableFilter(Contract):
    column: str = Field(pattern=r'^[A-Z]+$')
    operator: Literal['eq','ne','lt','le','gt','ge'] = 'eq'
    value: str = Field(max_length=200)


class QueryTable(Contract):
    name: Literal['query_table']
    table_id: str = Field(min_length=1, max_length=80)
    filters: list[TableFilter] = Field(default_factory=list, max_length=8)
    columns: list[str] = Field(default_factory=list, max_length=64)
    operation: Literal['select','count','sum','min','max','compare'] = 'select'


ToolAction = Annotated[SearchText|SearchGraph|ReadSource|ReadImage|QueryTable, Field(discriminator='name')]
SourceAction = Annotated[ReadSource|ReadImage|QueryTable, Field(discriminator='name')]
ACTION = TypeAdapter(ToolAction)


class ToolResult(Contract):
    tool_call_id: str
    action_step: int = 0
    status: Literal['ok','partial','unavailable','error'] = 'ok'
    evidence_ids: list[str] = Field(default_factory=list)
    asset_ids: list[str] = Field(default_factory=list)
    observations: list[VisualObservation] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    usage: dict = Field(default_factory=dict)
    duration_ms: float = 0
    stop_reason: str | None = None
    data: dict = Field(default_factory=dict)
    evidence: list[dict] = Field(default_factory=list)


@dataclass
class RunContext:
    database: Any
    settings: Any
    run_id: str
    token: str
    scope: QueryScope
    config: RetrievalConfig
    deadline: float
    provider: Callable
    # Existing workflow adapters; their own channel accounting is suppressed by the caller.
    search_text: Callable | None = None
    search_graph: Callable | None = None
    retrieval_round: int = 1
    action_step: int = 0
    tool_cost: int = 1
    agent_config: Any = None
    question: str = ''
    original_question: str | None = None
    history: list[dict] = field(default_factory=list)
    history_loader: Callable | None = None
    seed_hits: list[dict] = field(default_factory=list)
    available_tools: tuple[str,...] = ('search_text','search_graph','read_source','read_image','query_table')

    @property
    def limits(self):
        return self.agent_config or self.config


class ActionDecision(Contract):
    action: Literal['search_text','search_graph','read_source','read_image','query_table','answer','stop']
    task_id: str
    arguments: dict = Field(default_factory=dict)
    evidence_gap: str = ''
    expected_evidence: str = ''
    reason_summary: str = Field(default='',max_length=500)
    evidence_ids: list[str] = Field(default_factory=list,max_length=20)
    bound_terms: list[str] = Field(default_factory=list,max_length=12)
    plan: TaskPlan | None = None


class EvidenceLedger(Contract):
    evidence: list[dict] = Field(default_factory=list)
    actions: list[dict] = Field(default_factory=list)
    tasks: list[dict] = Field(default_factory=list)
    source_keys: list[str] = Field(default_factory=list)
    revisions: list[dict] = Field(default_factory=list)
    action_fingerprints: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    source_increments: list[list[str]] = Field(default_factory=list)
