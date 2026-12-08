"""Existence checks and optional semantic checks are separate results."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from workbench.agent.model_output import parse_json_object


MODEL_OUTPUT_ERRORS = frozenset({'chat_output_truncated', 'chat_empty_output', 'chat_invalid_response', 'model_invalid_json'})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Strict):
    text: str = Field(min_length=1, max_length=4000)
    citations: list[str] = Field(min_length=1, max_length=12)


class Answer(Strict):
    status: Literal["answered", "partial", "refused"]
    claims: list[Claim] = Field(max_length=30)
    missing: list[str] = Field(default_factory=list, max_length=12)


def parse_repaired_answer(raw):
    """Some providers echo the repair input envelope; trust only its answer.

    The returned claims still require citation and fresh support verification.
    Echoed issues/context are never used as evidence or as a verdict.
    """
    value=parse_json_object(raw)
    if (isinstance(value,dict) and isinstance(value.get('answer'),dict)
            and set(value)<={'answer','issues','context','question'}):
        value=value['answer']
    return Answer.model_validate(value)


class Verification(Strict):
    supported: bool
    unsupported_claims: list[int] = Field(default_factory=list, max_length=30)
    conflicts: list[str] = Field(default_factory=list, max_length=12)
    missing: list[str] = Field(default_factory=list, max_length=12)


class ClaimVerdict(Strict):
    index: int = Field(ge=0, strict=True)
    support: Literal["supported", "unsupported", "unknown"]
    reason: str = Field(min_length=1, max_length=4000)


class VerificationV2(Strict):
    claims: list[ClaimVerdict] = Field(max_length=30)
    answerability: Literal["complete", "partial", "none"]
    blocking_gaps: list[str] = Field(default_factory=list, max_length=12)
    advisory_gaps: list[str] = Field(default_factory=list, max_length=12)


def validate_verdict_indexes(answer, verdict):
    indexes = [claim.index for claim in verdict.claims]
    if len(indexes) != len(set(indexes)) or set(indexes) != set(range(len(answer.claims))):
        raise ValueError("verification_claim_indexes_invalid")


def decide_answer(answer, verdict, evidence_ids):
    """Only V2 may authorize publication; completeness never proves a claim."""
    if not isinstance(verdict, VerificationV2):
        raise ValueError("verification_v2_required")
    validate_verdict_indexes(answer, verdict)
    valid = set(evidence_ids)
    supported = {v.index for v in verdict.claims if v.support == "supported"}
    claims = [c for i, c in enumerate(answer.claims)
              if i in supported and set(c.citations) <= valid]
    missing = list(dict.fromkeys([*answer.missing, *verdict.blocking_gaps, *verdict.advisory_gaps]))[:12]
    if not claims or verdict.answerability == "none":
        return Answer(status="refused", claims=[], missing=["原文支持核验未通过，缺少回答核心问题的证据。", *missing][:12])
    partial = (verdict.answerability == "partial" or bool(verdict.blocking_gaps)
               or len(claims) < len(answer.claims) or answer.status == "partial")
    return Answer(status="partial" if partial else "answered", claims=claims, missing=missing)


def filter_cited_claims(answer, evidence_ids):
    """Discard an entire affected claim; never invent or drop individual citations."""
    valid = set(evidence_ids)
    claims = [c for c in answer.claims if set(c.citations) <= valid]
    if len(claims) == len(answer.claims):
        validate_citations(answer, evidence_ids)
        return answer
    result = Answer(status="partial" if claims else "refused", claims=claims,
                    missing=[*answer.missing, "部分主张引用无效，已移除。"][:12])
    # Refused-with-claims is a malformed answer, not a recoverable citation error.
    if answer.status == "refused" and answer.claims:
        raise ValueError("answer_citation_contract_failed")
    return result


class VerificationFormatError(ValueError):
    def __init__(self, raw):
        super().__init__("verification_format_error")
        self.raw = raw
        self.legacy_audit = None
        try:
            old = Verification.model_validate(parse_json_object(raw))
        except ValueError:
            return
        self.legacy_audit = {"result": old.model_dump(), "unclassified_gaps": old.missing,
                             "publication_eligible": False}


class Followup(Strict):
    action: Literal["none", "hybrid", "graph", "community"]
    query: str = Field(default="", max_length=2000)
    missing_facts: list[str] = Field(default_factory=list, max_length=12)


class QueryPlan(Strict):
    kind: Literal["single", "comparison", "compound"]
    queries: list[str] = Field(min_length=1, max_length=2)


def validate_query_plan(original, plan):
    queries = [q.strip() for q in plan.queries]
    if any(not q or len(q) > 2000 for q in queries) or len(set(queries)) != len(
        queries
    ):
        return False
    if plan.kind != "single" and len(queries) != 2:
        return False
    return protected_tokens(original) <= set().union(
        *(protected_tokens(q) for q in queries)
    )


def validate_citations(answer, context_ids):
    valid = set(context_ids)
    invalid = [
        citation
        for claim in answer.claims
        for citation in claim.citations
        if citation not in valid
    ]
    if (
        invalid
        or (answer.status in {"answered", "partial"} and not answer.claims)
        or (answer.status == "refused" and answer.claims)
    ):
        raise ValueError("answer_citation_contract_failed")
    return sorted({c for claim in answer.claims for c in claim.citations})


def protected_tokens(query):
    return set(
        re.findall(
            r"[A-Za-z]+[A-Za-z0-9_.-]*|\d+(?:\.\d+)*|不得|不能|不支持|不|仅|除外|至少|至多|必须|毫秒|秒|分钟|小时|不超过",
            query,
        )
    )


def safe_rewrite(original, proposed):
    return (
        bool(proposed.strip())
        and len(proposed) <= 2000
        and protected_tokens(original) <= protected_tokens(proposed)
    )


def answer_text(answer):
    text = "\n\n".join(
        c.text + " " + " ".join("[" + x + "]" for x in c.citations)
        for c in answer.claims
    )
    if answer.missing:
        text += ("\n\n" if text else "") + "资料缺口：" + "；".join(answer.missing)
    return text or "现有证据不足，无法给出有依据的回答。"
