"""Validated query dependency DAG. Only quoted original evidence can bind a slot."""
import re
from typing import Literal
from pydantic import Field, model_validator
from workbench.domain.contracts import Contract


class QueryTask(Contract):
    task_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,40}$')
    question_template: str = Field(min_length=1,max_length=1000)
    depends_on: list[str] = Field(default_factory=list,max_length=8)
    bound_entities: list[str] = Field(default_factory=list,max_length=8)
    required_attributes: list[str] = Field(default_factory=list,max_length=8)
    known_constraints: dict[str,str] = Field(default_factory=dict)


class TaskPlan(Contract):
    tasks: list[QueryTask] = Field(min_length=1,max_length=8)

    @model_validator(mode='after')
    def acyclic(self):
        by_id={t.task_id:t for t in self.tasks}
        if len(by_id)!=len(self.tasks): raise ValueError('duplicate_task')
        visited=set();active=set()
        def visit(key,depth):
            if key not in by_id or key in active or depth>4: raise ValueError('invalid_task_dependency')
            if key in visited:return
            active.add(key)
            t=by_id[key]
            slots=set(re.findall(r'\{([\w-]+)\}',t.question_template))
            if not slots<=set(t.depends_on):raise ValueError('unbound_task_slot')
            for dep in t.depends_on: visit(dep,depth+1)
            active.remove(key);visited.add(key)
        for key in by_id:visit(key,1)
        return self


class TaskFinding(Contract):
    task_id: str
    status: Literal['missing','supported','conflicting','not_applicable','unknown']
    value: str = ''
    citations: list[str] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list)


class Assessment(Contract):
    findings: list[TaskFinding] = Field(default_factory=list,max_length=8)
    next_query: str = ''
    next_channel: Literal['hybrid','graph','none'] = 'hybrid'
    discovered_terms: list[str] = Field(default_factory=list,max_length=12)


def accepted_findings(plan, assessment, evidence):
    by_id={e.evidence_id:e for e in evidence}
    tasks={t.task_id:t for t in plan.tasks}
    result={}
    for f in assessment.findings:
        if f.task_id not in tasks:raise ValueError('unknown_assessment_task')
        valid=bool(f.citations and f.quotes and f.value) and set(f.citations)<=by_id.keys()
        if valid:
            text='\n'.join(by_id[c].excerpt for c in f.citations)
            valid=all(q and q in text for q in f.quotes) and f.value in text
            valid=valid and all(e in text for e in tasks[f.task_id].bound_entities)
            valid=valid and all(v in text for v in tasks[f.task_id].known_constraints.values())
            # The binding value and object must co-occur in one cited support quote;
            # separate mentions elsewhere in concatenated context are insufficient.
            anchors=tasks[f.task_id].bound_entities + list(tasks[f.task_id].known_constraints.values())
            valid=valid and any(f.value in q and all(a in q for a in anchors) for q in f.quotes)
        if f.status=='supported' and not valid:
            f=f.model_copy(update={'status':'unknown','value':''})
        result[f.task_id]=f.model_dump()
    return result


def ready_queries(plan, ledger):
    result=[]
    for t in plan.tasks:
        if ledger.get(t.task_id,{}).get('status')=='supported': continue
        if any(ledger.get(d,{}).get('status')!='supported' for d in t.depends_on): continue
        query=t.question_template
        for dep in t.depends_on:query=query.replace('{'+dep+'}',ledger[dep]['value'])
        result.append((t.task_id,query))
    return result
