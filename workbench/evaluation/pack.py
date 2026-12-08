"""Offline corpus + fixed evaluation sample pack. No model calls or store writes."""

import argparse
import json
import stat
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from workbench.evaluation.datasets import document, multihop, techqa, telequad, validate
from workbench.evaluation.downloads import CATALOG, ROOT, inspect_file
from workbench.evaluation.files import identity, sha, write
from workbench.ingestion.text import build_chunks, parse_text


def wrap_for_upload(body, width=1800):
    """Replace only whitespace with LF; preserve character positions and all words."""
    chars, replacements = list(body), []
    base = 0
    for line in body.splitlines(keepends=True):
        end = len(line.rstrip("\r\n"))
        start = 0
        while end - start > width:
            cut = max(
                line.rfind(" ", start + 1, start + width + 1),
                line.rfind("\t", start + 1, start + width + 1),
            )
            if cut <= start:
                raise ValueError("unbreakable_long_token")
            replacements.append({
                "offset": base + cut,
                "original": chars[base + cut],
                "replacement": "\n",
            })
            chars[base + cut] = "\n"
            start = cut + 1
        base += len(line)
    result = "".join(chars)
    if len(result) != len(body) or result.split() != body.split():
        raise ValueError("upload_normalization_changed_content")
    return result, replacements


def normalize_question(text):
    return " ".join(text.casefold().split())


def select_cases(cases, docs, size, seed, kind):
    """Balanced type strata; one question per source group; no model-dependent selection."""
    by_id = {d["doc_id"]: d for d in docs}
    strata = defaultdict(list)
    excluded = Counter()
    for row in cases:
        if row["expected_status"] != "answered":
            excluded["no_answer_scope_not_manually_reviewed"] += 1
            continue
        if kind == "techqa" and row["split"] != "dev":
            excluded["not_upstream_dev"] += 1
            continue
        if len(row["question"]) > 2000:
            excluded["question_exceeds_api_limit"] += 1
            continue
        if any(
            e.get("binding_status")
            in {"ambiguous_verbatim", "not_verbatim", "empty_fact"}
            for e in row["gold_evidence"]
        ):
            excluded["ambiguous_or_missing_evidence_span"] += 1
            continue
        if kind == "telequad":
            source = str(by_id[row["gold_doc_ids"][0]]["metadata"].get("source", ""))
            stratum = "sharetechnote" if "sharetechnote.com" in source else "3gpp"
            group = source or row["gold_doc_ids"][0]
        else:
            stratum = row.get("question_type", "technical_support")
            group = identity(sorted(row["gold_doc_ids"]))
        strata[stratum].append((row, group))
    for pool in strata.values():
        pool.sort(key=lambda pair: sha(seed + ":" + pair[0]["case_id"]))
    selected, questions, groups = [], set(), set()
    while len(selected) < size:
        added = False
        for key in sorted(strata):
            pool = strata[key]
            while pool:
                row, group = pool.pop(0)
                q = normalize_question(row["question"])
                if q in questions or group in groups:
                    continue
                selected.append({
                    **row,
                    "upstream_split": row.get("split", "unspecified"),
                    "split": "evaluation",
                    "sampling_stratum": key,
                    "sampling_group": group,
                })
                questions.add(q)
                groups.add(group)
                added = True
                break
            if len(selected) == size:
                break
        if not added:
            raise ValueError(
                f"only_{len(selected)}_eligible_independent_groups_for_{kind}_requested_{size}"
            )
    return selected, dict(excluded)


def add_techqa_corpus(docs, archive, limit=1000, seed="20261109"):
    """Read safe plain-text members in-place; never execute or extract archive paths."""
    by_name = {d["metadata"]["upstream_filename"]: d for d in docs}
    if limit < len(by_name):
        raise ValueError("techqa_pool_must_include_all_upstream_reference_documents")
    with zipfile.ZipFile(archive) as z:
        if sum(i.file_size for i in z.infolist()) > 1024**3:
            raise ValueError("archive_expansion_exceeds_1GiB")
        members = {}
        for info in z.infolist():
            path = PurePosixPath(info.filename)
            if (
                path.is_absolute()
                or ".." in path.parts
                or stat.S_ISLNK(info.external_attr >> 16)
            ):
                raise ValueError("unsafe_archive_member")
            if info.is_dir() or path.name.startswith(".") or "__MACOSX" in path.parts:
                continue
            if path.suffix != ".txt":
                raise ValueError("unsupported_corpus_archive_member:" + info.filename)
            if path.name in members:
                raise ValueError("duplicate_archive_basename")
            members[path.name] = info
        if not set(by_name) <= members.keys():
            raise ValueError("reference_document_missing_from_archive")
        extras = sorted(
            set(members) - set(by_name), key=lambda n: sha(seed + ":corpus:" + n)
        )
        wanted = sorted(by_name) + extras[: max(0, limit - len(by_name))]
        for name in wanted:
            info = members[name]
            body = z.read(info).decode("utf-8-sig")
            if name in by_name and by_name[name]["body"] != body:
                raise ValueError("archive_context_conflict:" + name)
            by_name[name] = document(
                name,
                body,
                name,
                upstream_filename=name,
                archive_member=info.filename,
            )
    return list(by_name.values()), {
        "archive_documents": len(members),
        "reference_documents": len(docs),
        "selected_distractors": len(wanted) - len(docs),
        "seed": seed,
    }


def export_dataset(kind, source, output, revision, size, seed):
    rejected = []
    corpus_sampling = None
    if kind == "telequad":
        inputs = [source / "TeleQuAD-v4-full.json"]
        docs, cases = telequad(inputs[0], rejected=rejected)
    elif kind == "multihop":
        inputs = [source / "corpus.json", source / "MultiHopRAG.json"]
        docs, cases = multihop(source)
    else:
        inputs = [source / "train.json", source / "corpus.zip"]
        docs, cases = techqa(inputs[0], rejected=rejected)
        docs, corpus_sampling = add_techqa_corpus(docs, inputs[1], seed=seed)
    validate(docs, cases)
    selected, exclusions = select_cases(cases, docs, size, seed, kind)
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    transforms, parsing = [], []
    for doc in sorted(docs, key=lambda d: d["doc_id"]):
        name = doc["doc_id"] + ".txt"
        original = doc["body"]
        # Normalize only documents that fail the existing parser's long-line boundary.
        replacement = []
        try:
            chunks = build_chunks(parse_text(original.encode()))
            upload = original
        except ValueError as exc:
            if str(exc) != "single_line_exceeds_chunk_limit":
                raise
            upload, replacement = wrap_for_upload(original)
            chunks = build_chunks(parse_text(upload.encode()))
        for folder, body in [("documents", upload), ("original-documents", original)]:
            p = output / folder / name
            p.parent.mkdir(mode=0o700, exist_ok=True)
            with p.open("x", encoding="utf-8") as f:
                f.write(body)
            p.chmod(0o600)
        from workbench.domain.source_identity import source_identity
        doc.update({
            "source_identity": source_identity(doc),
            "upload_filename": name,
            "upload_body_sha256": sha(upload),
            "upload_transform": "whitespace_line_wrap" if replacement else "none",
        })
        if replacement:
            transforms.append({
                "doc_id": doc["doc_id"],
                "original_sha256": sha(original),
                "upload_sha256": sha(upload),
                "replacements": replacement,
                "character_offsets_preserved": True,
            })
        parsing.append({
            "doc_id": doc["doc_id"],
            "chunks": len(chunks),
            "status": "passed",
        })
    write(output / "corpus.jsonl", docs, lines=True)
    write(output / "cases.jsonl", selected, lines=True)
    write(output / "all-cases.jsonl", cases, lines=True)
    write(output / "quarantined-cases.jsonl", rejected, lines=True)
    write(output / "upload-transformations.jsonl", transforms, lines=True)
    # Human-review view; these labels are NEVER exported into documents/.
    write(
        output / "review.jsonl",
        [
            {
                "case_id": r["case_id"],
                "question": r["question"],
                "reference_answers": r.get(
                    "reference_answers", [r["reference_answer"]]
                ),
                "gold_evidence": r["gold_evidence"],
                "human_reviewed": False,
            }
            for r in selected
        ],
        lines=True,
    )
    write(
        output / "parser-audit.json",
        {
            "documents": len(docs),
            "failed": 0,
            "chunks": sum(p["chunks"] for p in parsing),
            "normalized_documents": len(transforms),
            "items": parsing,
            "query_ready": False,
            "note": "Offline parsing only; actual embedding/graph/publication not run. No total chunk cap; single-request limits still apply.",
        },
    )
    artifacts = {p.name: sha(p.read_bytes()) for p in output.iterdir() if p.is_file()}
    manifest = {
        "schema": "local-rag-dataset-v1",
        "dataset": kind,
        "revision": revision,
        "documents": len(docs),
        "cases": len(selected),
        "all_valid_cases": len(cases),
        "quarantined_cases": len(rejected),
        "inputs": [{"path": str(p), "sha256": sha(p.read_bytes())} for p in inputs],
        "artifacts": artifacts,
        "dataset_id": identity({
            "kind": kind,
            "revision": revision,
            "hashes": artifacts,
        }),
        "sampling": {
            "seed": seed,
            "policy": "balanced_strata_one_question_per_source_group_v1",
            "counts": dict(Counter(r["sampling_stratum"] for r in selected)),
            "exclusions": exclusions,
            "upstream_official_protocol": False,
            "human_reviewed": False,
            "semantic_deduplication": "not_performed",
        },
        "corpus_policy": "all_annotated_sources_plus_fixed_distractors"
        if kind == "techqa"
        else "full_available_corpus_not_gold_only",
        "corpus_sampling": corpus_sampling,
        "quality_evaluation": "not_run",
    }
    write(output / "manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Upload ONLY each dataset's documents/. cases/review/gold files are evaluation-only. "
        "Use run_rag_benchmark --split evaluation --limit 100 for each prepared dataset. "
        "No downloads, models, database writes or index publication occur here.",
    )
    parser.add_argument("--source", type=Path, default=ROOT / ".local-tmp/datasets")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--dataset",
        nargs="+",
        choices=["telequad", "multihop", "techqa"],
        default=["telequad", "multihop", "techqa"],
    )
    parser.add_argument("--per-dataset", type=int, default=100)
    parser.add_argument("--seed", default="20261109")
    args = parser.parse_args()
    if not 1 <= args.per_dataset <= 300:
        parser.error("per-dataset must be between 1 and 300")
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    catalog = json.loads(CATALOG.read_text())["datasets"]
    result = {
        "seed": args.seed,
        "datasets": {},
        "total_selected_questions": 0,
        "model_calls": 0,
        "downloads": 0,
        "index_publication": "not_run",
    }
    for kind in dict.fromkeys(args.dataset):
        cfg = catalog[kind]
        try:
            for spec in cfg["files"]:
                if inspect_file(args.source / kind, spec)["action"] != "skip_verified":
                    raise ValueError("raw_download_incomplete:" + spec["name"])
            manifest = export_dataset(
                kind,
                args.source / kind,
                args.output / kind,
                cfg["revision"],
                args.per_dataset,
                args.seed,
            )
            result["datasets"][kind] = {
                "status": "prepared",
                "documents": manifest["documents"],
                "cases": manifest["cases"],
                "dataset_id": manifest["dataset_id"],
            }
            result["total_selected_questions"] += manifest["cases"]
        except (ValueError, KeyError, OSError, zipfile.BadZipFile) as exc:
            result["datasets"][kind] = {"status": "blocked", "reason": str(exc)}
        print(
            json.dumps({kind: result["datasets"][kind]}, ensure_ascii=False), flush=True
        )
    write(args.output / "pack-manifest.json", result)
    if any(r["status"] != "prepared" for r in result["datasets"].values()):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
