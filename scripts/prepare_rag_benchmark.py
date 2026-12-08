"""Fetch pinned public MultiHop-RAG data and prepare an audited local experiment.

Never loads model credentials, executes dataset scripts, writes business stores,
or inserts gold answers/evidence into the retrieval corpus.
"""

import argparse
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

REPO = "yixuantt/MultiHopRAG"
REVISION = "71ac0d0bd1f951d2d6b70311f7d2ae404e1ffa82"
FILES = {
    "README.md": "f671db44cf1802f359451e466d82c68c5059d58451b8976ce8329b74d8b89001",
    "MultiHopRAG.json": "03cfb4926461f868684903aadc8024447bdda5bb3f6804741424cce338515bff",
    "corpus.json": "20b61b5ab84de84a927420c5d265b7ec8d859ae49980699958a787ade9e4d28f",
}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def dump(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def jsonl(path, rows):
    with path.open("x", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def fetch(target):
    import httpx

    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    with httpx.Client(timeout=45, follow_redirects=True) as client:
        for name, expected in FILES.items():
            path = target / name
            if path.exists():
                if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                    raise ValueError("existing_source_hash_mismatch:" + name)
                continue
            url = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/{name}"
            temporary = path.with_suffix(path.suffix + ".part")
            try:
                with client.stream("GET", url) as response:
                    response.raise_for_status()
                    size = 0
                    checksum = hashlib.sha256()
                    with temporary.open("xb") as stream:
                        for block in response.iter_bytes():
                            size += len(block)
                            if size > 64 * 1024 * 1024:
                                raise ValueError("download_size_limit")
                            checksum.update(block)
                            stream.write(block)
                    if checksum.hexdigest() != expected:
                        raise ValueError("download_hash_mismatch:" + name)
                temporary.rename(path)
            finally:
                if temporary.exists():
                    temporary.unlink()
    return {"repo": REPO, "revision": REVISION, "verified_sha256": FILES}


def source_span(body, fact):
    """Whitespace-tolerant verbatim match; preserve actual original offsets."""
    words = fact.split()
    if not words:
        return None, "empty_fact"
    matches = re.finditer(r"\s+".join(map(re.escape, words)), body)
    first = next(matches, None)
    if first is None:
        return None, "not_verbatim"
    if next(matches, None) is not None:
        return None, "ambiguous_verbatim"
    return [first.start(), first.end()], "unique_verbatim"


def normalize(corpus, questions):
    documents, urls = [], {}
    for source in corpus:
        if source["url"] in urls:
            raise ValueError("ambiguous_source_url")
        body = source["body"]
        if not body.strip():
            raise ValueError("empty_source_document")
        doc_id = digest(source["url"] + "\n" + body)[:32]
        urls[source["url"]] = doc_id
        documents.append({
            "doc_id": doc_id,
            "title": source["title"],
            "body": body,
            "body_sha256": digest(body),
            "url": source["url"],
            "metadata": {
                key: source[key]
                for key in ["author", "source", "published_at", "category"]
            },
        })
    by_id = {doc["doc_id"]: doc for doc in documents}
    cases, seen = [], set()
    for row in questions:
        question = row["query"].strip()
        key = " ".join(question.casefold().split())
        if key in seen:
            raise ValueError("duplicate_question_requires_review")
        seen.add(key)
        evidence = []
        for item in row["evidence_list"]:
            if item["url"] not in urls:
                raise ValueError("gold_document_missing")
            doc_id = urls[item["url"]]
            span, status = source_span(by_id[doc_id]["body"], item["fact"])
            evidence.append({
                "doc_id": doc_id,
                "fact": item["fact"],
                "body_char_span": span,
                "binding_status": status,
            })
        gold_docs = sorted({item["doc_id"] for item in evidence})
        is_null = row["question_type"] == "null_query"
        if is_null != (not evidence):
            raise ValueError("unexpected_null_evidence_contract")
        # Same supporting document set stays in one split. Nulls use query identity.
        group = digest(json.dumps(gold_docs) if gold_docs else key)
        cases.append({
            "case_id": "mhr-" + digest(key)[:24],
            "question": question,
            "reference_answer": row["answer"],
            "question_type": row["question_type"],
            "expected_status": "refused" if is_null else "answered",
            "gold_doc_ids": gold_docs,
            "gold_evidence": evidence,
            "group_id": group,
            "human_reviewed": False,
            "annotation_origin": "upstream_dataset_not_project_human_review",
        })
    return documents, cases


def select_cases(cases, per_type, seed):
    if per_type < 1:
        raise ValueError("per_type_must_be_positive")
    pools = defaultdict(list)
    for case in cases:
        pools[case["question_type"]].append(case)
    selected = []
    for kind, pool in sorted(pools.items()):
        ordered = sorted(
            pool, key=lambda case: digest(seed + ":sample:" + case["case_id"])
        )
        chosen, groups = [], set()
        for case in ordered:
            if case["group_id"] not in groups:
                chosen.append(case)
                groups.add(case["group_id"])
            if len(chosen) == per_type:
                break
        if len(chosen) < per_type:
            raise ValueError("insufficient_unique_groups:" + kind)
        for case in chosen:
            bucket = int(digest(seed + ":split:" + case["group_id"]), 16) % 5
            selected.append({**case, "split": "dev" if bucket == 0 else "holdout"})
    return selected


def parser_audit(documents):
    from workbench.ingestion.text import build_chunks, parse_text

    failed, chunks = [], 0
    for doc in documents:
        try:
            chunks += len(
                build_chunks(parse_text(doc["body"].encode(), markdown=False))
            )
        except ValueError as exc:
            failed.append({"doc_id": doc["doc_id"], "error": str(exc)})
    return {
        "failed_documents": failed,
        "chunk_count_successful_documents_only": chunks,
        "raw_body_parser_test": True,
        "graph_extractor_current_max_chunks": None,
        "parser_ready": not failed,
        "complete_product_ingestion_ready": False,
        "note": "Parsing only; model and publication readiness require separate validation.",
    }


def prepare(raw, target, per_type, seed):
    for name, expected in FILES.items():
        if hashlib.sha256((raw / name).read_bytes()).hexdigest() != expected:
            raise ValueError("source_hash_mismatch:" + name)
    documents, cases = normalize(
        json.loads((raw / "corpus.json").read_text()),
        json.loads((raw / "MultiHopRAG.json").read_text()),
    )
    selected = select_cases(cases, per_type, seed)
    audit = parser_audit(documents)
    target.mkdir(parents=True, exist_ok=False, mode=0o700)
    jsonl(target / "corpus.jsonl", documents)
    jsonl(target / "all-cases.jsonl", cases)
    for split in ["dev", "holdout"]:
        jsonl(
            target / (split + ".jsonl"),
            [case for case in selected if case["split"] == split],
        )
    dump(target / "ingestion-audit.json", audit)
    strategies = {
        "B": {"mode": "bm25"},
        "D": {"mode": "dense"},
        "H": {"mode": "hybrid"},
        "HR": {"mode": "hybrid", "rerank": True},
        "HG": {"mode": "hybrid", "graph": True},
        "HRG": {"mode": "hybrid", "rerank": True, "graph": True},
        "HRG-Q": {"mode": "hybrid", "rerank": True, "graph": True, "followup": True},
    }
    from workbench.domain.contracts import RetrievalConfig

    dump(
        target / "experiment-matrix.json",
        {
            "strategies": {
                name: RetrievalConfig(**config).model_dump()
                for name, config in strategies.items()
            },
            "diagnostic_controls": [
                "closed_book_same_generator",
                "oracle_gold_evidence_same_generator",
            ],
            "fixed": [
                "full_corpus_609",
                "content_and_index_revision",
                "chunking",
                "embedding",
                "generator",
                "prompt",
                "context_budget",
                "generation_parameters",
                "candidate_top_k",
            ],
            "status": "prepared_not_executed",
            "model_calls": 0,
        },
    )
    manifest = {
        "dataset": REPO,
        "revision": REVISION,
        "license_metadata": "odc-by",
        "raw_sha256": FILES,
        "seed": seed,
        "per_type": per_type,
        "corpus_documents": len(documents),
        "upstream_questions": len(cases),
        "upstream_types": dict(Counter(case["question_type"] for case in cases)),
        "selected_questions": len(selected),
        "selected_types": dict(Counter(case["question_type"] for case in selected)),
        "splits": dict(Counter(case["split"] for case in selected)),
        "binding_status": dict(
            Counter(
                e["binding_status"] for case in cases for e in case["gold_evidence"]
            )
        ),
        "selection": "balanced_internal_subset_not_official_leaderboard_protocol",
        "grouping": "exact_gold_document_sets_or_null_question_identity; semantic_review_pending; corpus_shared_between_splits",
        "human_reviewed": False,
        "quality_scores": None,
        "model_calls": 0,
        "ingestion_ready": audit["complete_product_ingestion_ready"],
        "artifacts": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(target.iterdir())
            if path.is_file()
        },
    }
    dump(target / "dataset-manifest.json", manifest)
    return manifest


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    download = actions.add_parser("fetch")
    download.add_argument("--output", type=Path, required=True)
    build = actions.add_parser("prepare")
    build.add_argument("--raw", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--per-type", type=int, default=50)
    build.add_argument("--seed", default="20261109")
    args = parser.parse_args()
    result = (
        fetch(args.output)
        if args.action == "fetch"
        else prepare(args.raw, args.output, args.per_type, args.seed)
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
