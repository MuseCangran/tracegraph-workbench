"""Evaluate saved artifacts only. No retrieval/model dependency in this module."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from workbench.domain.contracts import QueryScope, RetrievalHit, fingerprint
from workbench.domain.scope import check_scope
from workbench.retrieval.fusion import fuse
from workbench.storage.schema import QueryRun, RetrievalEvent, RunEvidence


class Annotation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Each required fact has one or more alternative complete source sets.
    evidence_groups: list[list[list[str]]] = Field(max_length=40)
    reference_facts: list[str] = Field(max_length=40)
    expected_status: Literal["answered", "partial", "refused", "no_evidence"]
    source_bindings: dict[str, dict] = Field(default_factory=dict)
    notes: str = ""
    human_reviewed: bool = False


def group_coverage(groups, ids):
    found = set(ids)
    return [
        any(bool(alternative) and set(alternative) <= found for alternative in fact)
        for fact in groups
    ]


def historical_metrics(db, user_id, run_id, annotation, k=5):
    run = db.get(QueryRun, run_id)
    if not run or run.user_id != user_id:
        raise ValueError("run_not_found")
    check_scope(db, QueryScope.model_validate(run.scope))
    if run.status not in {"answered", "partial", "refused", "no_evidence"}:
        raise ValueError("run_not_scorable")
    if (
        annotation.expected_status in {"answered", "partial"}
        and not annotation.evidence_groups
    ):
        raise ValueError("answerable_case_requires_evidence")
    if any(not fact.strip() for fact in annotation.reference_facts):
        raise ValueError("empty_reference_fact")
    if not annotation.human_reviewed:
        raise ValueError("annotation_not_reviewed")
    if len(annotation.evidence_groups) != len(annotation.reference_facts) or any(
        not group or any(not alt for alt in group)
        for group in annotation.evidence_groups
    ):
        raise ValueError("annotation_groups_invalid")
    # Reference IDs refer to immutable chunks already bound by this run's scope.
    from workbench.storage.schema import RevisionChunk

    allowed = set(
        db.scalars(
            select(RevisionChunk.chunk_id).where(
                RevisionChunk.revision_id.in_(run.scope["revisions"].values())
            )
        )
    )
    marked = {cid for fact in annotation.evidence_groups for alt in fact for cid in alt}
    if not marked <= allowed:
        raise ValueError("annotation_source_outside_run_scope")
    from workbench.domain.evidence import source_parts
    from workbench.storage.schema import Chunk

    bindings = {}
    for cid in sorted(marked):
        chunk = db.get(Chunk, cid)
        spans, _ = source_parts(db, chunk)
        bindings[cid] = {
            "document_version_id": chunk.document_version_id,
            "content_revision_id": chunk.content_revision_id,
            "spans": [s.model_dump() for s in spans],
        }
    if annotation.source_bindings and annotation.source_bindings != bindings:
        raise ValueError("annotation_source_binding_mismatch")
    events = db.scalars(
        select(RetrievalEvent)
        .where(RetrievalEvent.run_id == run_id)
        .order_by(RetrievalEvent.created_at)
    ).all()
    hits = [RetrievalHit.model_validate(h) for e in events for h in e.payload["hits"]]
    ranked = fuse(hits, run.config["retrieval"].get("rrf_k", 60))
    saved_order = run.context_bundle.get("candidate_order")
    top = saved_order[:k] if saved_order else [r["chunk_id"] for r in ranked[:k]]
    rows = db.scalars(select(RunEvidence).where(RunEvidence.run_id == run_id)).all()
    context = [r.payload["chunk_id"] for r in rows if r.in_context]
    covered = group_coverage(annotation.evidence_groups, top)
    in_context = group_coverage(annotation.evidence_groups, context)
    first = next((i for i, cid in enumerate(top, 1) if cid in marked), None)
    # No semantic answer scores without human/judge labels; absent is null, never zero.
    return {
        "mode": "historical",
        "source_bindings": bindings,
        "candidate_rank_basis": "saved_specialized_order" if saved_order else "saved_raw_hits_rrf_before_rerank_and_context_expansion",
        "run_id": run.id,
        "k": k,
        "required_fact_groups": len(covered),
        "retrieval_group_recall": (sum(covered) / len(covered) if covered else None),
        "all_required_groups_at_k": (all(covered) if covered else None),
        "mrr_at_k": (1 / first if first else 0) if covered else None,
        "context_group_recall": (
            sum(in_context) / len(in_context) if in_context else None
        ),
        "status_matches": run.status == annotation.expected_status,
        "answer_correctness": None,
        "citation_semantic_support": None,
        "answer": run.answer,
        "context_hash": run.context_bundle.get("sent_text_hash"),
        "reference_annotation_hash": fingerprint(annotation.model_dump()),
        "saved_candidates": top,
        "saved_context_chunks": context,
        "retrieval_calls": 0,
        "answer_generation_calls": 0,
        "protocol": "required-fact-alternative-source-sets-v1",
        "score_identity": fingerprint(
            {
                "run_id": run.id,
                "answer": run.answer,
                "context": run.context_bundle,
                "annotation": annotation.model_dump(),
                "protocol": 1,
            }
        ),
    }
