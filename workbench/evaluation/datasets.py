"""Prepare user-downloaded datasets locally. Never fetch data or generate labels."""

import argparse
import json
from pathlib import Path

from workbench.evaluation.files import identity, read_rows, sha, unique, write


def document(key, body, title, **metadata):
    if not isinstance(body, str) or not body.strip():
        raise ValueError("empty_document")
    return {
        "doc_id": sha(key)[:32],
        "title": title,
        "body": body,
        "body_sha256": sha(body),
        "metadata": metadata,
    }


def case(
    key, question, answers, evidence, *, impossible=False, split="unspecified", **meta
):
    if not isinstance(question, str) or not question.strip():
        raise ValueError("missing_question:" + key)
    if not impossible and not any(isinstance(a, str) and a.strip() for a in answers):
        raise ValueError("missing_reference:" + key)
    return {
        "case_id": key,
        "question": question,
        "reference_answer": answers[0] if answers else "",
        "reference_answers": answers,
        "gold_doc_ids": sorted({e["doc_id"] for e in evidence}),
        "gold_evidence": evidence,
        "expected_status": "refused" if impossible else "answered",
        "split": split,
        "human_reviewed": False,
        "metadata": meta,
    }


def telequad(path, rejected=None):
    data = json.loads(path.read_text(encoding="utf-8"))
    docs, cases = {}, []
    for src in data["data"]:
        for para in src["paragraphs"]:
            body = para["context"]
            doc = document(
                str(src["docid"]) + "\n" + body,
                body,
                src["title"],
                upstream_doc_id=src["docid"],
                source=src.get("source"),
                granularity="provided_context_not_full_standard",
            )
            docs[doc["doc_id"]] = doc
            for qa in para["qas"]:
                evidence, answers, issues = [], [], []
                for answer in qa.get("answers", []):
                    text = answer["text"]
                    if not text.strip():
                        if qa.get("is_impossible") is True:
                            # Upstream no-answer sentinel, not source evidence.
                            continue
                        if rejected is None:
                            raise ValueError(
                                "empty_answer_on_answerable_case:" + str(qa["id"])
                            )
                        issues.append("empty_answer_on_answerable_case")
                        continue
                    start = int(answer["answer_start"])
                    end = start + len(text)
                    # Normalize exclusive end only after matching the exact source text.
                    if start < 0 or body[start:end] != text:
                        if rejected is None:
                            raise ValueError("invalid_answer_span:" + str(qa["id"]))
                        issues.append("invalid_answer_span")
                        continue
                    if "answer_end" in answer and int(answer["answer_end"]) not in {
                        end,
                        end - 1,
                    }:
                        if rejected is None:
                            raise ValueError("invalid_answer_end:" + str(qa["id"]))
                        issues.append("invalid_answer_end")
                        continue
                    answers.append(text)
                    evidence.append(
                        {
                            "doc_id": doc["doc_id"],
                            "body_char_span": [start, end],
                            "fact": text,
                        }
                    )
                if issues:
                    rejected.append(
                        {
                            "case_id": "telequad-" + str(qa["id"]),
                            "source_doc_id": src["docid"],
                            "reasons": issues,
                            "upstream_annotation": qa,
                        }
                    )
                    continue
                impossible = qa.get("is_impossible", False)
                if not isinstance(impossible, bool):
                    raise ValueError("is_impossible_must_be_boolean")
                cases.append(
                    case(
                        "telequad-" + str(qa["id"]),
                        qa["question"],
                        answers,
                        evidence,
                        impossible=impossible,
                        upstream_type=qa.get("type"),
                        no_answer_scope="provided_context",
                        source_doc_id=src["docid"],
                        provided_doc_ids=[doc["doc_id"]],
                    )
                )
    return list(docs.values()), cases


def techqa(path, rejected=None):
    docs, names, cases = {}, {}, []
    for row in read_rows(path):
        evidence = []
        for ctx in row["contexts"]:
            name, body = ctx["filename"], ctx["text"]
            if name in names and names[name] != sha(body):
                raise ValueError("conflicting_document_filename:" + name)
            names[name] = sha(body)
            doc = document(name, body, name, upstream_filename=name)
            docs[doc["doc_id"]] = doc
            evidence.append(
                {
                    "doc_id": doc["doc_id"],
                    "body_char_span": None,
                    "binding_status": "document_only",
                }
            )
        impossible = row["is_impossible"]
        if not isinstance(impossible, bool):
            raise ValueError("is_impossible_must_be_boolean")
        if not impossible and not row["answer"].strip() and rejected is not None:
            rejected.append(
                {
                    "case_id": "techqa-" + row["id"],
                    "reasons": ["missing_reference"],
                    "upstream_annotation": row,
                }
            )
            continue
        split = (
            "dev"
            if row["id"].startswith("DEV_")
            else "train"
            if row["id"].startswith("TRAIN_")
            else "unspecified"
        )
        cases.append(
            case(
                "techqa-" + row["id"],
                row["question"],
                [] if impossible else [row["answer"]],
                evidence,
                impossible=impossible,
                split=split,
                no_answer_scope="upstream_context_requires_shared_corpus_review",
            )
        )
    return list(docs.values()), cases


def multihop(path):
    # Reuse the audited normalization; this does NOT invoke its separate fetch command.
    from scripts.prepare_rag_benchmark import normalize

    docs, cases = normalize(
        json.loads((path / "corpus.json").read_text()),
        json.loads((path / "MultiHopRAG.json").read_text()),
    )
    for row in cases:
        row["split"] = "unspecified"
        row["reference_answers"] = [row["reference_answer"]]
    return docs, cases


def standards(path):
    # Use only the explicitly supplied Markdown tree. Do not convert images or DOCX.
    docs, inputs = [], []
    for p in sorted(path.rglob("*.md")):
        if p.is_symlink() or not p.resolve().is_relative_to(path.resolve()):
            raise ValueError("symlink_source_not_allowed")
        if p.name.lower() in {"readme.md", "manifest.md", "license.md"}:
            continue
        rel = p.relative_to(path).as_posix()
        docs.append(
            document(
                rel,
                p.read_text(encoding="utf-8"),
                rel,
                source_path=rel,
                version_binding="path_preserved_unreviewed",
                modality="text_only",
            )
        )
        inputs.append(p)
    return docs, [], inputs


def validate(docs, cases):
    by_id = unique(docs, "doc_id")
    unique(cases, "case_id")
    for doc in docs:
        if sha(doc["body"]) != doc["body_sha256"]:
            raise ValueError("document_hash_mismatch")
    for row in cases:
        if row["expected_status"] not in {
            "answered",
            "partial",
            "refused",
            "no_evidence",
        }:
            raise ValueError("invalid_expected_status")
        if not isinstance(row.get("question"), str) or not row["question"].strip():
            raise ValueError("missing_question")
        if not isinstance(row.get("reference_answer"), str):
            raise ValueError("missing_reference_answer")
        if not isinstance(row.get("human_reviewed"), bool):
            raise ValueError("human_reviewed_must_be_boolean")
        if not set(row["gold_doc_ids"]) <= by_id.keys():
            raise ValueError("gold_document_missing")
        if row["expected_status"] == "answered" and not row["gold_doc_ids"]:
            raise ValueError("answerable_case_without_gold_documents")
        for e in row["gold_evidence"]:
            if e["doc_id"] not in row["gold_doc_ids"]:
                raise ValueError("gold_evidence_not_in_document_set")
            span = e.get("body_char_span")
            if span is not None:
                body = by_id[e["doc_id"]]["body"]
                if (
                    not isinstance(span, list)
                    or len(span) != 2
                    or any(type(v) is not int for v in span)
                    or not 0 <= span[0] < span[1] <= len(body)
                ):
                    raise ValueError("invalid_gold_span")
                if e.get("fact") and " ".join(
                    body[span[0] : span[1]].split()
                ) != " ".join(e["fact"].split()):
                    raise ValueError("gold_fact_span_mismatch")


def prepare(kind, source, output, revision, questions=None):
    source, output = Path(source), Path(output)
    if source.is_symlink():
        raise ValueError("symlink_source_not_allowed")
    if kind == "standards":
        if output.resolve().is_relative_to(source.resolve()):
            raise ValueError("output_must_be_outside_source_tree")
        docs, cases, inputs = standards(source)
    elif kind == "multihop":
        docs, cases = multihop(source)
        inputs = [source / "corpus.json", source / "MultiHopRAG.json"]
    else:
        docs, cases = {"telequad": telequad, "techqa": techqa}[kind](source)
        inputs = [source]
    if questions:
        if kind != "standards":
            raise ValueError("custom_questions_only_for_standards")
        cases = read_rows(questions)
        inputs.append(Path(questions))
    if not docs:
        raise ValueError("empty_corpus")
    validate(docs, cases)
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    for doc in docs:
        # Only source text is exported for upload, never question/reference/gold fields.
        name = doc["doc_id"] + (".md" if kind == "standards" else ".txt")
        doc["upload_filename"] = name
        p = output / "documents" / name
        p.parent.mkdir(exist_ok=True, mode=0o700)
        with p.open("x", encoding="utf-8") as f:
            f.write(doc["body"])
        p.chmod(0o600)
    write(output / "corpus.jsonl", docs, lines=True)
    write(output / "cases.jsonl", cases, lines=True)
    hashes = {
        p.name: sha(p.read_bytes())
        for p in [output / "corpus.jsonl", output / "cases.jsonl"]
    }
    manifest = {
        "schema": "local-rag-dataset-v1",
        "dataset": kind,
        "revision": revision,
        "inputs": [{"path": str(p), "sha256": sha(p.read_bytes())} for p in inputs],
        "documents": len(docs),
        "cases": len(cases),
        "artifacts": hashes,
        "dataset_id": identity({"kind": kind, "revision": revision, "hashes": hashes}),
        "downloaded_by_script": False,
        "quality_evaluation": "not_run",
        "split_policy": "preserve_upstream_ids_or_unspecified_no_automatic_holdout",
        "no_answer_labels": "require_review_after_corpus_pooling",
        "license": "consult_dataset_catalog_and_upstream_terms",
    }
    write(output / "manifest.json", manifest)
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--dataset",
        choices=["telequad", "techqa", "multihop", "standards"],
        required=True,
    )
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--revision",
        required=True,
        help="Your downloaded commit/version; use unknown if unverified",
    )
    p.add_argument(
        "--questions",
        type=Path,
        help="Optional manually annotated normalized JSONL for standards",
    )
    a = p.parse_args()
    result = prepare(a.dataset, a.source, a.output, a.revision, a.questions)
    print(json.dumps({k: result[k] for k in ["dataset_id", "documents", "cases"]}))


if __name__ == "__main__":
    main()
