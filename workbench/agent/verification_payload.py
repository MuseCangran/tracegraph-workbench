"""Lossless content-addressed diagnostics; source originals remain complete."""
from copy import deepcopy
from workbench.agent.claim_review import verification_input
from workbench.domain.contracts import fingerprint


def build_verification_payload(question, answer, evidence, diagnostics):
    original=verification_input(question,answer,evidence,diagnostics,lossless=True)
    tables={'fact_table':{},'group_table':{},'binding_table':{}}
    indexes={name:{} for name in tables}
    def intern(value):
        if isinstance(value,list):return [intern(v) for v in value]
        if not isinstance(value,dict):return value
        table=('fact_table' if {'subject','predicate','value'}<=value.keys() else
               'group_table' if {'items','alternatives'}<=value.keys() else
               'binding_table' if {'chunk_id','start','end'}<=value.keys() else None)
        converted={k:intern(v) for k,v in value.items()}
        if table:
            identity=fingerprint(value)
            key=indexes[table].setdefault(identity,str(len(indexes[table])))
            tables[table][key]=converted
            return {'$table':table,'$id':key}
        return converted
    result=intern(original)
    result['source_table']=result.pop('source_context')
    result.update(tables)
    # Opaque graph/content IDs are represented by stable local aliases. Their
    # reversible binding map is audit data, not semantic evidence sent to the model.
    import re
    identifiers={}
    def alias(value, field=None):
        if isinstance(value,str) and field in {'id','subject','proposition_id','ontology_hash','items','path'} and re.fullmatch(r'[0-9a-f]{64}',value):
            return {'$identifier':identifiers.setdefault(value,'@id:'+str(len(identifiers)))}
        if isinstance(value,list):return [alias(v,field) for v in value]
        if isinstance(value,dict):return {k:alias(v,k) for k,v in value.items()}
        return value
    roots=['structural_support','source_diagnostics','fact_table','group_table','binding_table']
    for key in roots:result[key]=alias(result[key])
    result['identifier_table']={short:full for full,short in identifiers.items()}
    # Intern repeated diagnostic identifiers/text, preserving originals once. Source
    # text and answer claims remain directly readable and are never rewritten.
    from collections import Counter
    counts=Counter()
    roots=['structural_support','source_diagnostics','fact_table','group_table','binding_table']
    def count(value):
        if isinstance(value,str):counts[value]+=1
        elif isinstance(value,list):
            for item in value:count(item)
        elif isinstance(value,dict):
            for item in value.values():count(item)
    for key in roots:count(result[key])
    values={value:str(index) for index,value in enumerate(sorted(v for v,n in counts.items() if n>1 and len(v)>=32))}
    def compact(value):
        if isinstance(value,str) and value in values:return {'$value':values[value]}
        if isinstance(value,list):return [compact(v) for v in value]
        if isinstance(value,dict):return {k:compact(v) for k,v in value.items()}
        return value
    for key in roots:result[key]=compact(result[key])
    result['value_table']={key:value for value,key in values.items()}
    result['schema']='verification-payload-v1'
    return result


def expand_payload(payload):
    def expand(value):
        if isinstance(value,list):return [expand(v) for v in value]
        if not isinstance(value,dict):return value
        if set(value)=={'$identifier'}:return payload['identifier_table'][value['$identifier']]
        if set(value)=={'$value'}:return expand(payload['value_table'][value['$value']])
        if set(value)=={'$table','$id'}:
            return expand(payload[value['$table']][value['$id']])
        return {k:expand(v) for k,v in value.items()}
    original={k:expand(v) for k,v in payload.items() if k not in {'schema','fact_table','group_table','binding_table','value_table','identifier_table'}}
    original['source_context']=original.pop('source_table')
    return original


def preflight_evidence_payload(state: dict, policy: dict) -> dict:
    from workbench.domain.budgets import purpose_limits
    from workbench.models.request_budget import prepare_chat_request
    from workbench.domain.contracts import Evidence
    from workbench.agent.verification import Answer
    ids=set(state['context']['evidence_ids'])
    evidence={e['evidence_id']:Evidence.model_validate(e) for e in state['evidence'] if e['evidence_id'] in ids}
    payload=build_verification_payload(state.get('question',''),Answer(status='refused',claims=[],missing=[]),
        evidence,state.get('source_diagnostics',{}))
    import json
    prepared=prepare_chat_request([{'role':'user','content':json.dumps(model_payload(payload),ensure_ascii=False,separators=(',',':'))}],
        'verification',purpose_limits(policy,'verification'),{'model':policy.get('model','unresolved')})
    manifest=prepared['manifest'];limits=manifest['limits']
    # Preflight is an estimate; the actual answer and final envelope are measured again.
    manifest.update(reserved_bytes=32768,reserved_proxy_tokens=0,estimated_text_bytes=manifest['text_bytes']+32768)
    manifest['allowed']=(manifest['estimated_text_bytes']<=limits['max_input_bytes'] and
                         manifest['proxy_input_tokens']<=limits['proxy_input_tokens'])
    return manifest


def model_payload(payload):
    """Opaque identifier aliases preserve equality; exact originals stay in audit."""
    def wire(value):
        if isinstance(value,dict):
            if set(value)=={'$identifier'}:return value['$identifier']
            return {k:wire(v) for k,v in value.items()}
        if isinstance(value,list):return [wire(v) for v in value]
        return value
    result=wire({k:v for k,v in payload.items() if k!='identifier_table'})
    for table in ['fact_table','group_table','binding_table']:
        rows=result.get(table,{})
        if rows and len({tuple(row.keys()) for row in rows.values()})==1:
            columns=list(next(iter(rows.values())))
            result[table]={'columns':columns,'rows':{key:[row[c] for c in columns] for key,row in rows.items()}}
    return result
