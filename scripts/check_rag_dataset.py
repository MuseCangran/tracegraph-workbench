"""Offline dataset preflight: hashes, real chunking and model input byte limits."""

import argparse
import json
import math
from pathlib import Path

from graphrag.prompts.index.extract_graph import GRAPH_EXTRACTION_PROMPT

from workbench.evaluation.benchmark import load_dataset
from workbench.evaluation.files import sha, write
from workbench.ingestion.chunking import ChunkingConfig, build_chunk_families
from workbench.ingestion.text import parse_text
from workbench.models.providers import ProviderConfig


def audit_dataset(path, embedding, extraction):
    manifest, cases, corpus = load_dataset(path)
    failures = []
    chunk_count = original_chunk_count = parent_count = 0
    chunking = ChunkingConfig.from_env()
    max_child_tokens = max_parent_tokens = 0
    max_embedding_bytes = max_extraction_bytes = 0
    entity_types = "PRODUCT,SERVICE,COMPONENT,PROCEDURE,ERROR,VERSION,ORGANIZATION"
    for doc in corpus:
        try:
            name = doc["upload_filename"]
            if Path(name).name != name:
                raise ValueError("unsafe_upload_filename")
            uploaded = (path / "documents" / name).read_bytes()
            if sha(uploaded) != doc.get("upload_body_sha256", doc["body_sha256"]):
                raise ValueError("upload_hash_mismatch")
            for label, body in [
                ("original", doc["body"].encode()),
                ("upload", uploaded),
            ]:
                blocks = parse_text(
                    body, markdown=Path(name).suffix.lower() in {".md", ".markdown"}
                )
                families = build_chunk_families(blocks, chunking)
                chunks = [c for f in families for c in f.children]
                if label == "original":
                    original_chunk_count += len(chunks)
                    continue
                chunk_count += len(chunks)
                parent_count += len(families)
                for chunk in chunks:
                    assert chunk.text == "\n\n".join(
                        blocks[i].text[a:b] for i, a, b in chunk.spans
                    )
                    tokens = chunking.count(chunk.retrieval_text)
                    assert tokens <= chunking.child_tokens
                    max_child_tokens = max(max_child_tokens, tokens)
                    embedding_bytes = len(chunk.retrieval_text.encode())
                    max_embedding_bytes = max(max_embedding_bytes, embedding_bytes)
                    if embedding_bytes > embedding.max_input_bytes:
                        raise ValueError("embedding_input_bytes_exceeded")
                for family in families:
                    chunk = family.parent
                    assert chunk.text == "\n\n".join(
                        blocks[i].text[a:b] for i, a, b in chunk.spans
                    )
                    tokens = chunking.count(chunk.retrieval_text)
                    assert tokens <= chunking.parent_tokens
                    max_parent_tokens = max(max_parent_tokens, tokens)
                    extraction_bytes = len(
                        GRAPH_EXTRACTION_PROMPT.format(
                            input_text=chunk.text, entity_types=entity_types
                        ).encode()
                    )
                    max_extraction_bytes = max(max_extraction_bytes, extraction_bytes)
                    if extraction_bytes > extraction.max_input_bytes:
                        raise ValueError("model_input_bytes_exceeded")
        except (ValueError, OSError, AssertionError) as exc:
            failures.append({
                "doc_id": doc["doc_id"],
                "error": str(exc)
                if isinstance(exc, ValueError)
                else type(exc).__name__,
            })
    invalid_cases = [
        c["case_id"]
        for c in cases
        if not c["question"].strip() or len(c["question"]) > 2000
    ]
    return {
        "dataset": manifest["dataset"],
        "dataset_id": manifest["dataset_id"],
        "documents": len(corpus),
        "cases": len(cases),
        "chunking": chunking.public(),
        "upload_chunks": chunk_count,
        "extraction_chunks": parent_count,
        "max_child_tokens": max_child_tokens,
        "max_parent_tokens": max_parent_tokens,
        "original_chunks": original_chunk_count,
        "max_embedding_input_bytes": max_embedding_bytes,
        "max_extraction_prompt_bytes": max_extraction_bytes,
        "minimum_build_requests_before_communities": parent_count
        + math.ceil(chunk_count / embedding.batch_size),
        "failed_documents": failures,
        "invalid_question_ids": invalid_cases,
        "offline_preflight_passed": not failures and not invalid_cases,
        "community_prompt_size": "requires_extracted_graph",
        "model_calls": 0,
        "query_ready": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, action="append", required=True)
    parser.add_argument(
        "--output", type=Path, help="New private JSON report; never overwrite"
    )
    args = parser.parse_args()
    embedding, extraction = (
        ProviderConfig.from_env("embedding"),
        ProviderConfig.from_env("extraction"),
    )
    reports = [audit_dataset(path, embedding, extraction) for path in args.dataset]
    report = {"mode": "offline_no_network", "datasets": reports, "model_calls": 0}
    if args.output:
        write(args.output, report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not all(r["offline_preflight_passed"] for r in reports):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
