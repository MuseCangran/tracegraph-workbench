"""Bounded presentation normalization; source semantics remain separately validated."""
import json
import re
from pydantic import ValidationError
from workbench.agent.task_graph import Assessment,TaskFinding


def parse_json_object(raw: str) -> dict:
    raw=raw.strip()
    fence=re.fullmatch(r'```(?:json)?\s*\n(.*?)\n```',raw,re.S|re.I)
    if fence:raw=fence.group(1)
    value=json.loads(raw)
    if not isinstance(value,dict):raise ValueError('expected_json_object')
    return value


def parse_task_assessment(raw,plan,evidence_ids):
    value=parse_json_object(raw); tasks={t.task_id for t in plan.tasks}; errors=[]; findings=[];seen=set()
    items=value.pop('findings',[])
    if not isinstance(items,list) or len(items)>8:raise ValueError('invalid_assessment_items')
    for n,item in enumerate(items):
        if not isinstance(item,dict) or not isinstance(item.get('task_id'),str) or item['task_id'] not in tasks:
            errors.append({'index':n,'code':'unknown_or_invalid_task'});continue
        key=item['task_id']
        if key in seen:
            findings=[f for f in findings if f.task_id!=key]
            findings.append(TaskFinding(task_id=key,status='unknown'))
            errors.append({'index':n,'code':'duplicate_task'});continue
        seen.add(key);item=dict(item)
        for name,default in [('value',''),('citations',[]),('quotes',[])]:
            if item.get(name) is None:item[name]=default
        if isinstance(item.get('citations'),list):
            item['citations']=[c[1:-1] if isinstance(c,str) and c.startswith('[') and c.endswith(']') and c[1:-1] in evidence_ids else c for c in item['citations']]
        try:f=TaskFinding.model_validate(item)
        except ValidationError:
            f=TaskFinding(task_id=key,status='unknown');errors.append({'index':n,'code':'invalid_finding'})
        if f.status=='supported' and (not f.value or not f.quotes or not f.citations or not set(f.citations)<=set(evidence_ids)):
            f=f.model_copy(update={'status':'unknown','value':''});errors.append({'index':n,'code':'unsupported_binding'})
        findings.append(f)
    for name,default in [('next_query',''),('next_channel','none'),('discovered_terms',[])]:
        if value.get(name) is None:value[name]=default
    # Malformed optional action metadata must not invalidate sound findings.
    metadata={}
    for name,default in [('next_query',''),('next_channel','none'),('discovered_terms',[])]:
        try:metadata[name]=getattr(Assessment.model_validate({name:value.get(name,default)}),name)
        except ValidationError:metadata[name]=default;errors.append({'field':name,'code':'invalid_metadata'})
    return Assessment(findings=findings,**metadata),errors
