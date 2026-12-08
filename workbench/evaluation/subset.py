"""Deterministic question subsets retaining complete gold-source documents only."""

import argparse
from collections import Counter
from pathlib import Path

from workbench.evaluation.benchmark import load_dataset
from workbench.evaluation.datasets import validate
from workbench.evaluation.files import identity, read_rows, sha, write
from workbench.evaluation.pack import select_cases


def subset_dataset(source, output, size, seed):
    manifest, cases, corpus = load_dataset(source)
    if size < 1 or size > len(cases):
        raise ValueError("subset_size_out_of_range")
    validate(corpus, cases)
    candidates = [{**c, "split": c.get("upstream_split", c["split"])} for c in cases]
    selected, exclusions = select_cases(
        candidates, corpus, size, seed, manifest["dataset"]
    )
    wanted = {doc_id for c in selected for doc_id in c["gold_doc_ids"]}
    documents = sorted(
        (d for d in corpus if d["doc_id"] in wanted), key=lambda d: d["doc_id"]
    )
    validate(documents, selected)
    # Validate every file before writing anything, keeping the source pack immutable.
    copies = []
    for doc in documents:
        name = doc["upload_filename"]
        if Path(name).name != name:
            raise ValueError("unsafe_upload_filename")
        for folder, expected in [
            ("documents", doc.get("upload_body_sha256", doc["body_sha256"])),
            ("original-documents", doc["body_sha256"]),
        ]:
            path = source / folder / name
            if not path.resolve().is_relative_to(source.resolve()):
                raise ValueError("source_file_outside_dataset")
            body = path.read_bytes()
            if sha(body) != expected:
                raise ValueError("source_document_hash_mismatch")
            copies.append((folder, name, body))
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    for folder, name, body in copies:
        target = output / folder / name
        target.parent.mkdir(exist_ok=True, mode=0o700)
        with target.open("xb") as stream:
            stream.write(body)
        target.chmod(0o600)
    write(output / "corpus.jsonl", documents, lines=True)
    write(output / "cases.jsonl", selected, lines=True)
    write(
        output / "review.jsonl",
        [
            {
                k: c.get(k)
                for k in [
                    "case_id",
                    "question",
                    "reference_answer",
                    "gold_doc_ids",
                    "gold_evidence",
                    "human_reviewed",
                ]
            }
            for c in selected
        ],
        lines=True,
    )
    transforms = source / "upload-transformations.jsonl"
    write(
        output / "upload-transformations.jsonl",
        [r for r in read_rows(transforms) if r["doc_id"] in wanted]
        if transforms.exists()
        else [],
        lines=True,
    )
    artifacts = {p.name: sha(p.read_bytes()) for p in output.iterdir() if p.is_file()}
    result = {
        "schema": "local-rag-dataset-v1",
        "dataset": manifest["dataset"],
        "revision": manifest["revision"],
        "source_dataset_id": manifest["dataset_id"],
        "source_manifest_sha256": sha((source / "manifest.json").read_bytes()),
        "documents": len(documents),
        "cases": len(selected),
        "artifacts": artifacts,
        "dataset_id": identity({
            "source": manifest["dataset_id"],
            "artifacts": artifacts,
            "seed": seed,
            "policy": "complete_gold_documents_only_v1",
        }),
        "sampling": {
            "seed": seed,
            "policy": "balanced_strata_one_question_per_source_group_v1",
            "counts": dict(Counter(c["sampling_stratum"] for c in selected)),
            "exclusions": exclusions,
            "human_reviewed": False,
            "upstream_official_protocol": False,
        },
        "corpus_policy": "complete_gold_documents_only_v1",
        "added_distractors": 0,
        "limitations": [
            "Small pipeline/development evaluation, not full-corpus retrieval performance.",
            "Gold labels select corpus offline; only original document text is uploaded.",
            "All original evidence documents for multi-hop questions are retained.",
        ],
        "quality_evaluation": "not_run",
    }
    write(output / "manifest.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", default="20261111-small100")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output must be a new directory")
    datasets = []
    for kind, count in [("telequad", 34), ("multihop", 33), ("techqa", 33)]:
        result = subset_dataset(
            args.source / kind, args.output / kind, count, args.seed
        )
        datasets.append({
            k: result[k] for k in ["dataset", "dataset_id", "documents", "cases"]
        })
    result = {
        "schema": "small-eval-pack-v1",
        "datasets": datasets,
        "total_selected_questions": 100,
        "total_documents": sum(d["documents"] for d in datasets),
        "corpus_policy": "complete_gold_documents_only_v1",
        "model_calls": 0,
    }
    write(args.output / "pack-manifest.json", result)
    import json

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
