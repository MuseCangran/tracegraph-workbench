"""Offline long-prose provenance and prepared corpus checks."""

import json

from scripts.check_rag_dataset import audit_dataset
from workbench.evaluation.datasets import prepare
from workbench.ingestion.chunking import ChunkingConfig
from workbench.ingestion.text import build_chunks, parse_text
from workbench.models.providers import ProviderConfig


def test_long_prose_keeps_every_character_and_exact_spans():
    text = "句子含有小数 3.14，不删除证据。Next sentence! " * 170 + "x" * 2600
    blocks = parse_text(text.encode())
    chunks = build_chunks(blocks)
    assert len(chunks) > 2
    assert "".join(c.text for c in chunks) == text
    config = ChunkingConfig.from_env()
    assert all(
        c.text and config.count(c.retrieval_text) <= config.child_tokens for c in chunks
    )
    spans = [span for c in chunks for span in c.spans]
    assert spans[0][1] == 0 and spans[-1][2] == len(text)
    assert all(a[2] == b[1] for a, b in zip(spans, spans[1:]))
    assert all(c.text == blocks[i].text[a:b] for c in chunks for i, a, b in c.spans)


def test_preflight_detects_upload_corruption_and_checks_raw_long_documents(tmp_path):
    source = tmp_path / "techqa.json"
    source.write_text(
        json.dumps([
            {
                "id": "DEV_Q1",
                "question": "q",
                "answer": "a",
                "is_impossible": False,
                "contexts": [
                    {"filename": "doc.txt", "text": "long source sentence. " * 400}
                ],
            }
        ])
    )
    target = tmp_path / "prepared"
    prepare("techqa", source, target, "synthetic")
    cfg = ProviderConfig("embedding", dimensions=2)
    report = audit_dataset(target, cfg, ProviderConfig("extraction"))
    assert report["offline_preflight_passed"] and report["upload_chunks"] > 1
    assert report["model_calls"] == 0 and report["query_ready"] is False
    next((target / "documents").iterdir()).write_text("corrupted")
    report = audit_dataset(target, cfg, ProviderConfig("extraction"))
    assert not report["offline_preflight_passed"]
    assert report["failed_documents"][0]["error"] == "upload_hash_mismatch"
