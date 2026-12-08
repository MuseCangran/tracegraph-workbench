"""V3 claim-local validation. Anchors prove location, never semantic entailment."""
import re
from typing import Literal
from pydantic import Field, StrictInt
from workbench.agent.verification import Answer, Strict
from workbench.agent.model_output import parse_json_object
from workbench.domain.contracts import fingerprint
from workbench.retrieval.context import source_text


class EvidenceAnchor(Strict):
    evidence_id: str = Field(min_length=1)
    quote: str = Field(min_length=1,max_length=16000)
    metadata_field: Literal['title','url','source','published_at'] | None = None


class ClaimReview(Strict):
    index: int = Field(ge=0,strict=True)
    support: Literal['supported','unsupported','unknown']
    kind: Literal['domain_fact','evidence_gap','process_commentary']
    anchors: list[EvidenceAnchor] = Field(max_length=12)
    reason: str = Field(min_length=1,max_length=4000)


class CoreRequirement(Strict):
    text: str = Field(min_length=1,max_length=4000)
    status: Literal['fulfilled','partial','missing','unknown','not_required']
    claim_indexes: list[StrictInt] = Field(max_length=30)
    reason: str = Field(min_length=1,max_length=4000)


class ReviewGap(Strict):
    text: str = Field(min_length=1,max_length=4000)
    kind: Literal['blocking','advisory','unclassified']
    requirement_indexes: list[StrictInt] = Field(max_length=12)


class VerificationV3(Strict):
    claims: list[ClaimReview] = Field(max_length=30)
    requirements: list[CoreRequirement] = Field(max_length=12)
    gaps: list[ReviewGap] = Field(max_length=12)


class ReviewEnvelope(Strict):
    claims: list = Field(max_length=30)
    requirements: list[CoreRequirement] = Field(max_length=12)
    gaps: list[ReviewGap] = Field(max_length=12)


def claim_hash(claim):
    return fingerprint(claim.model_dump() if hasattr(claim,'model_dump') else claim)


def quote_spans(text, quote):
    """Whitespace-only normalization with complete mapping, including repeats."""
    tokens=list(re.finditer(r'\S+',text));parts=quote.split()
    if not parts:return []
    normalized=' '.join(t.group() for t in tokens)
    starts=[];ends=[]
    for i,t in enumerate(tokens):
        if i:starts.append(tokens[i-1].end());ends.append(t.start())
        starts.extend(range(t.start(),t.end()));ends.extend(range(t.start()+1,t.end()+1))
    needle=' '.join(parts);result=[];offset=0
    while (offset:=normalized.find(needle,offset))>=0:
        result.append((starts[offset],ends[offset+len(needle)-1]));offset+=1
    return result


def original_text(evidence):
    from workbench.retrieval.context import original_source_text
    return original_source_text(evidence)


def anchor_matches(anchor, evidence):
    source=evidence.get(anchor.evidence_id)
    if source is None:return []
    if anchor.metadata_field:
        value=getattr(source,'source_metadata',{}).get(anchor.metadata_field)
        return [(0,len(value))] if isinstance(value,str) and value==anchor.quote else []
    return quote_spans(original_text(source),anchor.quote)


def validate_review_v3(raw, answer, evidence):
    envelope=ReviewEnvelope.model_validate(parse_json_object(raw),strict=True)
    valid={};seen=set();bad=set();errors=[]
    for position,item in enumerate(envelope.claims):
        index=item.get('index') if isinstance(item,dict) else None
        if type(index) is not int or not 0<=index<len(answer.claims):
            errors.append({'position':position,'code':'invalid_index'});continue
        if index in seen:
            bad.add(index);errors.append({'index':index,'code':'duplicate_index'});continue
        seen.add(index)
        try:
            checked=ClaimReview.model_validate(item,strict=True)
            if checked.support=='supported':
                citations=set(answer.claims[index].citations)
                if not checked.anchors or {a.evidence_id for a in checked.anchors}!=citations:
                    raise ValueError('all_actual_citations_need_anchors')
                for anchor in checked.anchors:
                    if not anchor_matches(anchor,evidence):
                        raise ValueError('anchor_not_in_cited_original')
            valid[index]=checked
        except ValueError:
            bad.add(index);errors.append({'index':index,'code':'invalid_claim_review'})
    claims=[]
    for i in range(len(answer.claims)):
        if i not in valid or i in bad:
            claims.append(ClaimReview(index=i,support='unknown',kind='domain_fact',anchors=[],reason='Invalid or missing item; no publication authorization.'))
            if i not in seen:errors.append({'index':i,'code':'missing_review'})
        else:claims.append(valid[i])
    identities={}
    for c in claims:identities.setdefault(claim_hash(answer.claims[c.index]),[]).append(c)
    for duplicates in identities.values():
        if len({(c.support,c.kind) for c in duplicates})>1:
            for c in duplicates:
                c.support='unknown';c.reason='Conflicting reviews of the identical assertion.'
                errors.append({'index':c.index,'code':'conflicting_claim_identity'})
    requirements=[]
    supported={c.index for c in claims if c.support=='supported' and c.kind=='domain_fact'}
    for requirement in envelope.requirements:
        if (any(i<0 or i>=len(answer.claims) for i in requirement.claim_indexes)
                or (requirement.status in {'fulfilled','partial'} and (not requirement.claim_indexes or not set(requirement.claim_indexes)<=supported))):
            errors.append({'requirement_index':len(requirements),'code':'invalid_core_binding'})
            requirement=requirement.model_copy(update={'status':'unknown','reason':'Core coverage references no valid supported domain claims.'})
        requirements.append(requirement)
    for gap in envelope.gaps:
        if any(i<0 or i>=len(requirements) for i in gap.requirement_indexes):
            raise ValueError('invalid_gap_requirement_index')
    return VerificationV3(claims=claims,requirements=requirements,gaps=envelope.gaps),errors


def decide_answer_v3(answer, review, evidence_ids):
    if not isinstance(review,VerificationV3):raise ValueError('verification_v3_required')
    supported={c.index for c in review.claims if c.support=='supported' and c.kind=='domain_fact'
        and 0<=c.index<len(answer.claims) and set(answer.claims[c.index].citations)<=set(evidence_ids)}
    necessary=[r for r in review.requirements if r.status!='not_required']
    fulfilled=[r for r in necessary if r.status=='fulfilled' and r.claim_indexes and set(r.claim_indexes)<=supported]
    missing=list(dict.fromkeys([r.text+': '+r.reason for r in necessary if r not in fulfilled]+
                              [g.text for g in review.gaps]))[:12]
    partially_covered=[r for r in necessary if r.status=='partial' and r.claim_indexes and set(r.claim_indexes)<=supported]
    if not fulfilled and not partially_covered:
        return Answer(status='refused',claims=[],missing=missing or ['没有核验通过的核心回答。'])
    claims=[];seen=set()
    for i,claim in enumerate(answer.claims):
        digest=claim_hash(claim)
        if i in supported and digest not in seen:claims.append(claim);seen.add(digest)
    blocking=any(g.kind=='blocking' and g.requirement_indexes for g in review.gaps)
    return Answer(status='answered' if len(fulfilled)==len(necessary) and not blocking else 'partial',claims=claims,missing=missing)


def review_records(answer, review, evidence, source_indexes):
    return [{'index':c.index,'source_index':source_indexes[c.index], 'claim_hash':claim_hash(answer.claims[c.index]),
             **c.model_dump(), 'anchor_matches':[{'evidence_id':a.evidence_id,'quote':a.quote,
                'spans':anchor_matches(a,evidence),'metadata_field':a.metadata_field} for a in c.anchors if a.evidence_id in evidence]}
            for c in review.claims]


def verification_input(question, answer, evidence, diagnostics, *, lossless=False):
    """One shared full-source table; per-claim roles never duplicate the context."""
    from workbench.agent.source_verifier import claim_diagnostics
    partitions=claim_diagnostics(answer,list(evidence.values()),[])
    for claim in partitions:
        claim['cited_sources']=[s['evidence_id'] for s in claim['cited_sources']]
        claim['counterevidence']=[s['evidence_id'] for s in claim['counterevidence']]
        claim.pop('candidate_relationships',None)
    from workbench.retrieval.specialized import groups_for
    from workbench.retrieval.group_selector import complete_group_ids, covers
    groups=groups_for(list(evidence.values()),lossless=lossless)
    complete=complete_group_ids(groups,list(evidence),evidence)
    structural=[]
    for group in groups:
        missing=sorted({eid for alt in group.alternatives for eid in alt
                        if eid not in evidence or not any(s==eid or covers(evidence[s],evidence[eid]) for s in evidence)})
        structural.append({**group.model_dump(),'complete':group.id in complete,
                           'missing_source_ids':missing if group.id not in complete else [],
                           'publication_policy':'Partial original text does not authorize the whole AND proposition; assess each claim and preserve necessary qualifiers.'})
    return {'structural_support':structural,'question':question,'user_scenario':{'text':question,'role':'user supplied scenario, not external evidence'},
            'answer':answer.model_dump(),'claims':partitions,'source_context':{
                eid:{'text':original_text(e),'source_metadata':getattr(e,'source_metadata',{}),
                     'source_kind':e.source_kind,'document_version_id':e.document_version_id}
                for eid,e in evidence.items()},'source_diagnostics':diagnostics}


class LocalReviewEnvelope(Strict):
    claims: list = Field(max_length=30)
    requirements: list = Field(max_length=12)
    gaps: list = Field(max_length=12)


def validate_review_v31(raw, answer, evidence):
    """Preserve item positions; damaged core coverage can never authorize answered."""
    envelope=LocalReviewEnvelope.model_validate(parse_json_object(raw),strict=True)
    errors=[];requirements=[];gaps=[]
    for i,item in enumerate(envelope.requirements):
        try:requirements.append(CoreRequirement.model_validate(item,strict=True).model_dump())
        except ValueError:
            errors.append({'requirement_index':i,'code':'invalid_requirement'})
            requirements.append({'text':f'Unknown core requirement {i}', 'status':'unknown',
                                 'claim_indexes':[],'reason':'Malformed core requirement; coverage unavailable.'})
    for i,item in enumerate(envelope.gaps):
        try:
            gap=ReviewGap.model_validate(item,strict=True)
            if any(n<0 or n>=len(requirements) for n in gap.requirement_indexes):raise ValueError('invalid_gap_mapping')
            gaps.append(gap.model_dump())
        except ValueError:
            errors.append({'gap_index':i,'code':'invalid_gap'})
            gaps.append({'text':'Unknown coverage gap','kind':'blocking','requirement_indexes':list(range(len(requirements)))})
    import json
    review,claim_errors=validate_review_v3(json.dumps({'claims':envelope.claims,'requirements':requirements,'gaps':gaps}),answer,evidence)
    return review,[*errors,*claim_errors]
