"""Bounded envelope validation followed by claim-local recovery; never invent citations."""
from dataclasses import dataclass
from pydantic import Field, StrictStr
from typing import Literal
from workbench.agent.model_output import parse_json_object
from workbench.agent.verification import Answer, Claim, Strict


class Envelope(Strict):
    status: Literal['answered','partial','refused']
    claims: list = Field(max_length=30)
    missing: list[StrictStr] = Field(default_factory=list,max_length=12)


@dataclass
class ParsedAnswer:
    answer: Answer
    source_indexes: list[int]
    item_errors: list[dict]


def parse_answer_items(raw: str, evidence_ids: set[str], *, repair_envelope=False) -> ParsedAnswer:
    value=parse_json_object(raw)
    if (repair_envelope and isinstance(value,dict) and isinstance(value.get('answer'),dict)
            and set(value)<={'answer','issues','context','question'}):
        value=value['answer']
    envelope=Envelope.model_validate(value,strict=True)
    if envelope.status=='refused' and envelope.claims:
        raise ValueError('refused_with_claims')
    claims=[];indexes=[];errors=[]
    for index,item in enumerate(envelope.claims):
        try:
            claim=Claim.model_validate(item,strict=True)
        except ValueError:
            errors.append({'index':index,'code':'invalid_claim'});continue
        if not set(claim.citations)<=evidence_ids:
            errors.append({'index':index,'code':'invalid_citation'});continue
        claims.append(claim);indexes.append(index)
    answer=Answer(status=('partial' if errors else envelope.status) if claims else 'refused',claims=claims,missing=envelope.missing)
    return ParsedAnswer(answer,indexes,errors)
