"""Traceable portfolio dataset contracts; this module never invokes a model."""

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class DatasetDocument(Contract):
    document_id: Nonempty
    document_family: Nonempty
    path: Nonempty
    sha256: Annotated[str, StringConstraints(pattern=r'^[a-f0-9]{64}$')]
    license: Nonempty
    synthetic: bool


class GoldSource(Contract):
    document_id: Nonempty
    locator: dict = Field(min_length=1)


class DatasetCase(Contract):
    case_id: Nonempty
    document_family: Nonempty
    split: Literal['dev', 'test']
    category: Literal['text', 'table', 'visual', 'cross_document', 'version', 'unanswerable']
    question: Nonempty
    reference_facts: list[Nonempty]
    # OR between groups, AND between all sources within each group.
    evidence_groups: list[Annotated[list[GoldSource], Field(min_length=1)]]
    needs_vision: bool
    expected_status: Literal['answer', 'partial', 'abstain', 'unreadable', 'conflict']
    review_status: Literal['unreviewed', 'single_reviewed', 'double_reviewed']


class DatasetManifest(Contract):
    schema_version: Literal[1]
    dataset_id: Nonempty
    documents: list[DatasetDocument] = Field(min_length=1)
    cases: list[DatasetCase] = Field(min_length=1)

    @property
    def manifest_hash(self) -> str:
        payload = json.dumps(self.model_dump(), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def validate_manifest(path: str | Path) -> DatasetManifest:
    """Validate bytes, local paths, complete references and family-level splits.

    Review status is a declaration, not certification of human review. Freezing
    and scoring additionally require auditable review records (T11).
    """
    path = Path(path).resolve()
    manifest = DatasetManifest.model_validate_json(path.read_bytes())
    documents = {doc.document_id: doc for doc in manifest.documents}
    if len(documents) != len(manifest.documents):
        raise ValueError('duplicate document_id')
    case_ids: set[str] = set()
    splits: dict[str, str] = {}
    # Identical bytes with relabeled families must not bypass split isolation.
    hash_splits: dict[str, str] = {}
    families = {doc.document_family for doc in manifest.documents}
    for doc in manifest.documents:
        file = (path.parent / doc.path).resolve()
        if Path(doc.path).is_absolute() or not file.is_relative_to(path.parent):
            raise ValueError('document path escapes manifest directory')
        if hashlib.sha256(file.read_bytes()).hexdigest() != doc.sha256:
            raise ValueError(f'document hash mismatch: {doc.document_id}')
    for case in manifest.cases:
        if case.case_id in case_ids:
            raise ValueError('duplicate case_id')
        case_ids.add(case.case_id)
        if case.document_family not in families:
            raise ValueError('unknown document family')
        if case.expected_status == 'answer' and (not case.reference_facts or not case.evidence_groups):
            raise ValueError('answer requires reference facts and evidence groups')
        referenced_families = {case.document_family}
        for group in case.evidence_groups:
            for source in group:
                if source.document_id not in documents:
                    raise ValueError('unknown evidence document')
                referenced_families.add(documents[source.document_id].document_family)
        for family in referenced_families:
            if splits.setdefault(family, case.split) != case.split:
                raise ValueError(f'document family leaks between splits: {family}')
            for doc in manifest.documents:
                if doc.document_family == family and hash_splits.setdefault(doc.sha256, case.split) != case.split:
                    raise ValueError('identical document bytes leak between splits')
    return manifest


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Offline dataset integrity check (zero model calls)')
    parser.add_argument('manifest', type=Path)
    args = parser.parse_args()
    result = validate_manifest(args.manifest)
    print(json.dumps({'dataset_id': result.dataset_id, 'manifest_hash': result.manifest_hash,
                      'documents': len(result.documents), 'cases': len(result.cases),
                      'human_quality_verified': False}, ensure_ascii=False))


if __name__ == '__main__':
    main()


def case_hash(case):
    from workbench.evaluation.files import identity
    return identity(case.model_dump() if hasattr(case,'model_dump') else case)


def artifact_hash(artifact):
    from workbench.evaluation.files import identity
    return identity(artifact)


def score_case(gold,artifact,review=None):
    """Only auditable human records unlock semantic quality scores."""
    if artifact.get('case_id')!=gold.case_id:raise ValueError('case_artifact_mismatch')
    approved=False;judged=None
    if review:
        reference=review.get('gold',{});judged=review.get('run')
        if reference.get('case_hash')!=case_hash(gold):raise ValueError('review_case_mismatch')
        approved=bool(reference.get('reviewer_id') and reference.get('approved') is True and gold.review_status!='unreviewed')
        if judged and judged.get('artifact_hash')!=artifact_hash(artifact):raise ValueError('review_artifact_mismatch')
        if judged and (not judged.get('reviewer_id') or judged.get('correctness') not in [0,0.5,1]):
            raise ValueError('invalid_human_judgment')
    sources=artifact.get('sources',[])
    def matched(source):
        return any(s.get('document_id')==source.document_id and all(s.get('locator',{}).get(k)==v for k,v in source.locator.items()) for s in sources)
    coverage=[all(matched(source) for source in alternative) for alternative in gold.evidence_groups]
    calls=artifact.get('model_calls',[])
    usages=[call.get('usage') for call in calls]
    def number(value):return type(value) in (int,float) and value>=0 and __import__('math').isfinite(value)
    def parts(usage):
        usage=usage or {}
        return usage.get('input_tokens',usage.get('prompt_tokens')),usage.get('output_tokens',usage.get('completion_tokens'))
    def tokens(usage):
        if usage and number(usage.get('total_tokens')):return usage['total_tokens']
        values=parts(usage)
        return sum(values) if all(number(v) for v in values) else None
    measured=[tokens(u) for u in usages];unknown=sum(n is None for n in measured)
    known=sum(n if n is not None else sum(v for v in parts(u) if number(v)) for n,u in zip(measured,usages))
    vision=any(e.get('kind')=='tool_started' and e.get('payload',{}).get('tool')=='read_image' for e in artifact.get('events',[]))
    correctness=None;support=None;handling=None
    if approved and judged:
        correctness=float(judged['correctness'])
        if gold.expected_status=='answer' and artifact.get('status') in {'refused','no_evidence','tool_error','cancelled','scope_invalid'}:correctness=0.
        labels=judged.get('claim_support');claims=artifact.get('claims',[])
        if labels is not None:
            if len(labels)!=len(claims) or any(type(v) is not bool for v in labels):raise ValueError('claim_review_mismatch')
            support=sum(labels)/len(labels) if labels else None
        if gold.expected_status in {'abstain','unreadable'}:handling=correctness
    opened=artifact.get('source_open_results',[])
    return {'case_id':gold.case_id,'document_family':gold.document_family,'case_hash':case_hash(gold),'artifact_hash':artifact_hash(artifact),
        'category':gold.category,'expected_status':gold.expected_status,'needs_vision':gold.needs_vision,
        'reviewed':bool(approved and judged),'answer_correctness':correctness,'claim_support':support,
        'complete_source_group':int(any(coverage)) if coverage and approved else None,
        'answer_coverage':int(artifact.get('status') in {'answered','partial'}),'handling_correctness':handling,
        'used_vision':vision,'unnecessary_vision':int(vision) if approved and not gold.needs_vision and gold.expected_status!='unreadable' else None,
        'required_vision_recall':int(vision) if approved and gold.needs_vision and gold.expected_status!='unreadable' else None,
        'source_open_rate':sum(opened)/len(opened) if opened else None,
        'model_calls':len(calls),'failed_calls':sum(c.get('status')!='received' for c in calls),'unknown_usage_calls':unknown,
        'known_tokens':known,'total_tokens':None if unknown else sum(measured),
        'cost':None,'timings':artifact.get('timings',{})}


def summarize_scores(scores):
    def mean(key,subset=None):
        rows=[s for s in scores if subset is None or subset(s)];values=[s[key] for s in rows if s.get(key) is not None]
        return {'value':sum(values)/len(values) if values else None,'denominator':len(values),'eligible':len(rows)}
    return {'cases':len(scores),'reviewed':sum(s['reviewed'] for s in scores),
        'answer_correctness':mean('answer_correctness')['value'],'claim_support':mean('claim_support'),
        'complete_source_group':mean('complete_source_group'),'answer_coverage':mean('answer_coverage'),
        'unnecessary_vision':mean('unnecessary_vision',lambda s:not s['needs_vision'] and s['expected_status']!='unreadable'),
        'required_vision':mean('required_vision_recall',lambda s:s['needs_vision'] and s['expected_status']!='unreadable'),
        'unreadable':mean('handling_correctness',lambda s:s['expected_status']=='unreadable'),
        'unanswerable':mean('handling_correctness',lambda s:s['expected_status']=='abstain'),
        'model_calls':sum(s['model_calls'] for s in scores),'cost':None}


def variant_policy(variant,ablation='none'):
    if variant not in {'B0','B1','B2','B3','B4'}:raise ValueError('unknown_variant')
    if ablation not in {'none','fixed_vision','flat_top_k'} or (ablation!='none' and variant!='B4'):raise ValueError('invalid_ablation')
    config={'profile':'standard','mode':'hybrid','rerank':True,'verify':True,'rewrite':False,'followup':False,
        'graph':variant=='B4','graph_strategy':'og_domain' if variant=='B4' else 'legacy',
        'selection_strategy':'task_path_coverage' if variant=='B4' else 'legacy','context_tokens':6000,'context_budget_unit':'utf8_bytes',
        'max_model_calls':14,'max_tool_calls':12,'max_rounds':3,'deadline_seconds':180,'cache':False,
        'image_policy':'off' if variant in {'B0','B1'} else 'fixed' if variant=='B2' or ablation=='fixed_vision' else 'auto',
        'evaluation_selection':'flat_top_k' if ablation=='flat_top_k' else 'atomic'}
    request={'engine':'agent-v1' if variant in {'B3','B4'} else 'legacy','stream_answer':True,'config':config}
    if request['engine']=='agent-v1':request['agent_config']={'profile':'standard'}
    return {'variant':variant,'ablation':ablation,'corpus_mode':'native_only' if variant=='B0' else 'native_ocr' if variant=='B1' else 'multimodal',
        'request':request,'per_run_model_ceiling':14,'quality_status':'not_evaluated'}


def paired_comparison(left,right):
    """Paired bootstrap over document families, only matching reviewed cases."""
    import random
    from statistics import mean
    right={s['case_id']:s for s in right};families={}
    for a in left:
        b=right.get(a['case_id'])
        if not b:continue
        if a['case_hash']!=b['case_hash']:raise ValueError('paired_gold_mismatch')
        if a['answer_correctness'] is None or b['answer_correctness'] is None:continue
        families.setdefault(a['document_family'],[]).append(b['answer_correctness']-a['answer_correctness'])
    values=[mean(rows) for rows in families.values()]
    if not values:return {'paired_families':0,'mean_delta':None,'ci95':None}
    rng=random.Random(0);samples=sorted(mean(rng.choices(values,k=len(values))) for _ in range(2000))
    return {'paired_families':len(values),'mean_delta':mean(values),'ci95':[samples[49],samples[1949]] if len(values)>1 else None}
