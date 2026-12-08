"""Offline paired reporting. Missing scores and protocol changes are not gains."""
import math
from collections import Counter

PROTOCOL_VERSION = 'ragas-quality-v3'


def metric_applicability(row, metric, protocol_version):
    if protocol_version != PROTOCOL_VERSION:
        return None
    verification = (row.get('source_run') or {}).get('verification') or {}
    if metric == 'faithfulness' and verification.get('final_claims') == []:
        return 'no_factual_claims'
    return None


def applicability_flags(row):
    return {
        'short_reference_requires_review': bool(row.get('reference','').strip()) and len(row['reference'].split()) <= 8,
        'question_ambiguity': row.get('question_ambiguity', 'not_reviewed'),
        'reference_changed': False,
    }


def metric_record(record):
    """Normalize only the reporting view, preserving original saved receipts."""
    if record.get('kind')=='categorical':
        from workbench.evaluation.reference_alignment import alignment_record
        if record.get('state') in {'assessed','skipped'} and 'assessment' in record:
            try:return alignment_record(record['assessment'])
            except ValueError:return {'state':'failed','value':None,'reason':'invalid_categorical_assessment','kind':'categorical'}
        return record
    if record.get('applicability') and record.get('state')=='scored':
        return {'state':'skipped','value':None,'reason':record['applicability'],'raw_value':record.get('value')}
    if record.get('state') == 'scored':
        value = record.get('value')
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0 <= value <= 1:
            return {'state':'failed','value':None,'reason':'non_finite_or_out_of_range_score'}
    return record


def _index(rows):
    result = {}
    for row in rows:
        key=(row['dataset_id'],row['case_id'])
        if key in result:raise ValueError('duplicate_dataset_case')
        result[key]=row
    return result


def _summary(records):
    records=[metric_record(r) for r in records]
    values=[r['value'] for r in records if r.get('state')=='scored']
    states=Counter(r.get('state','missing') for r in records)
    categorical=any(r.get('kind')=='categorical' for r in records)
    return {'total':len(records),'valid':states['assessed'] if categorical else len(values),'failed':states['failed'],
            'kind':'categorical' if categorical else 'numeric',
            'skipped':states['skipped'],'missing':states['missing'],
            'mean':sum(values)/len(values) if values else None,'states':dict(states),
            'assessed':states['assessed'],'categories':dict(Counter(r['assessment']['matches'] for r in records if r.get('state')=='assessed'))}


def compare_batches(old_rows, new_rows, old_scores, new_scores):
    from workbench.evaluation.audit import audit_saved_run
    old,new=_index(old_rows),_index(new_rows)
    if old.keys()!=new.keys():raise ValueError('fixed_case_set_changed')
    oscores,nscores=_index(old_scores),_index(new_scores)
    if not oscores.keys()<=old.keys() or not nscores.keys()<=new.keys():raise ValueError('scores_outside_fixed_case_set')
    cases=[]
    for key in old:
        a,b=old[key],new[key]
        if any(a.get(k)!=b.get(k) for k in ['user_input','reference','reference_answers','expected_status','gold_evidence']):
            raise ValueError('question_or_reference_changed')
        cases.append({'dataset_id':key[0],'case_id':key[1], 'old_status':a['status'],'new_status':b['status'],
                      'old_run_id':a.get('run_id'),'new_run_id':b.get('run_id'),
                      'old_audit':audit_saved_run(a),'new_audit':audit_saved_run(b),
                      'applicability_flags':applicability_flags(b),
                      'old_verification':(a.get('source_run') or {}).get('verification'),
                      'new_verification':(b.get('source_run') or {}).get('verification')})
    names=sorted({m for s in [*old_scores,*new_scores] for m in s.get('metrics',{})})
    metrics={}
    for name in names:
        sides=[];paired=[]
        for scores in [oscores,nscores]:
            sides.append([metric_record(scores.get(k,{}).get('metrics',{}).get(name,{'state':'missing','value':None})) for k in old])
        for key,a,b in zip(old,*sides):
            x,y=oscores.get(key,{}),nscores.get(key,{})
            if a.get('state')==b.get('state')=='scored' and x.get('protocol_hash') and x['protocol_hash']==y.get('protocol_hash'):
                paired.append(b['value']-a['value'])
        metrics[name]={'old':_summary(sides[0]),'new':_summary(sides[1]),'paired_count':len(paired),
                       'paired_delta':sum(paired)/len(paired) if paired else None,
                       'comparison_policy':'same question, references, protocol hash and finite applicable scores only'}
    return {'cases':cases,'metrics':metrics,
            'status_transitions':dict(Counter(c['old_status']+' -> '+c['new_status'] for c in cases)),
            'note':'Joint changes do not establish individual module causality; refusal status is not correctness.'}
