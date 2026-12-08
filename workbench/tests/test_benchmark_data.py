"""Synthetic protocol tests only; no downloaded datasets, services or judge calls."""

import json

import pytest

from workbench.evaluation.benchmark import config_for, sample_from_run
from workbench.evaluation.datasets import prepare
from workbench.evaluation.files import sha, write
from workbench.evaluation.ragas_runner import (
    METRICS,
    skip_reason,
    summarize,
    validate_samples,
)


def test_telequad_preserves_offsets_and_never_exports_gold(tmp_path):
    source = tmp_path / "raw.json"
    source.write_text(
        json.dumps({
            "data": [
                {
                    "docid": "S1",
                    "title": "spec",
                    "source": "synthetic",
                    "paragraphs": [
                        {
                            "context": "Version Z permits 12 items.",
                            "qas": [
                                {
                                    "id": "q1",
                                    "question": "SECRET_QUESTION",
                                    "answers": [
                                        {
                                            "text": "12",
                                            "answer_start": 18,
                                            "answer_end": 20,
                                        }
                                    ],
                                    "is_impossible": False,
                                }
                            ],
                        }
                    ],
                }
            ]
        })
    )
    out = tmp_path / "out"
    manifest = prepare("telequad", source, out, "fixture")
    assert manifest["cases"] == 1
    exported = next((out / "documents").iterdir())
    assert exported.read_text() == "Version Z permits 12 items."
    assert "SECRET_QUESTION" not in exported.read_text()
    assert exported.stat().st_mode & 0o777 == 0o600
    case = json.loads((out / "cases.jsonl").read_text())
    assert case["gold_evidence"][0]["body_char_span"] == [18, 20]
    with pytest.raises(FileExistsError):
        prepare("telequad", source, out, "fixture")


def test_techqa_deduplicates_preserves_split_and_rejects_conflicts(tmp_path):
    src = tmp_path / "input.json"
    rows = [
        {
            "id": k,
            "question": "q",
            "answer": "a",
            "is_impossible": False,
            "contexts": [{"filename": "d.txt", "text": "body"}],
        }
        for k in ["TRAIN_Q1", "DEV_Q2"]
    ]
    src.write_text(json.dumps(rows))
    out = tmp_path / "out"
    manifest = prepare("techqa", src, out, "fixture")
    assert manifest["documents"] == 1
    assert [
        json.loads(x)["split"] for x in (out / "cases.jsonl").read_text().splitlines()
    ] == ["train", "dev"]
    rows[1]["contexts"][0]["text"] = "different revision"
    src.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="conflicting_document"):
        prepare("techqa", src, tmp_path / "conflict", "fixture")


def test_standard_corpus_does_not_invent_questions(tmp_path):
    src = tmp_path / "md"
    src.mkdir()
    (src / "raw.md").write_text("# version 18\nActual standard text")
    (src / "README.md").write_text("not a standard")
    manifest = prepare("standards", src, tmp_path / "out", "fixture")
    assert manifest["documents"] == 1 and manifest["cases"] == 0
    with pytest.raises(ValueError, match="outside_source"):
        prepare("standards", src, src / "out", "fixture")


def sample():
    case = {
        "case_id": "q1",
        "question": "q",
        "reference_answer": "a",
        "expected_status": "answered",
        "gold_doc_ids": ["doc"],
        "gold_evidence": [],
    }
    unit = "[E1] doc.txt\nsource text\n"
    bundle = {"evidence_ids": ["E1"], "sent_text": unit, "sent_text_hash": sha(unit)}
    run = {
        "id": "r1",
        "question": "q",
        "answer": "a",
        "status": "answered",
        "context_bundle": bundle,
        "scope": {"revisions": {"kb": "r"}},
        "config": {"retrieval": config_for("H"), "providers": {"chat": "fixed"}},
    }
    diagnostic = {
        "context_bundle": bundle,
        "evidence": [
            {
                "evidence_id": "E1",
                "document_name": "doc.txt",
                "excerpt": "source text",
                "in_context": True,
            },
            {
                "evidence_id": "E2",
                "document_name": "doc.txt",
                "excerpt": "OMITTED",
                "in_context": False,
            },
        ],
        "raw_events": [{"hits": ["raw"]}],
    }
    corpus = [
        {
            "doc_id": "doc",
            "upload_filename": "doc.txt",
            "body": "source text and omitted",
        }
    ]
    return sample_from_run(case, run, diagnostic, corpus, "dataset", "H")


def test_sample_uses_exact_model_context_and_keeps_raw_separate():
    row = sample()
    validate_samples([row])
    assert row["retrieved_contexts"] == ["[E1] doc.txt\nsource text\n"]
    assert row["context_document_recall"] == 1
    assert row["raw_retrieval"]["raw_events"]
    row["retrieved_contexts"].append("gold leaked")
    with pytest.raises(ValueError, match="context_hash"):
        validate_samples([row])
    altered = sample()
    altered["response"] = "replacement answer"
    with pytest.raises(ValueError, match="original_run"):
        validate_samples([altered])


def test_failures_and_no_answer_are_not_zero_scores():
    row = sample()
    row["status"] = "tool_error"
    assert skip_reason(row, "faithfulness") == "application_failure"
    row["status"] = "refused"
    row["expected_status"] = "refused"
    assert skip_reason(row, "faithfulness").startswith("no_answer_case")
    results = [
        {
            "status": "tool_error",
            "expected_status": "answered",
            "metrics": {
                m: {"value": None, "state": "failed", "reason": "timeout"}
                for m in METRICS
            },
        }
    ]
    summary = summarize(results)
    assert summary["metrics"]["faithfulness"]["mean"] is None
    assert summary["metrics"]["faithfulness"]["valid"] == 0
    assert summary["metrics"]["faithfulness"]["total"] == 1


def test_config_controls_and_exclusive_outputs(tmp_path):
    d, h, hg = config_for("D"), config_for("H"), config_for("HG")
    assert {k for k in d if d[k] != h[k]} == {"mode"}
    assert {k for k in h if h[k] != hg[k]} == {"graph"}
    assert not h["cache"] and not h["verify"] and not h["rewrite"]
    out = tmp_path / "result.json"
    write(out, {"a": 1})
    with pytest.raises(FileExistsError):
        write(out, {"a": 2})
    assert json.loads(out.read_text()) == {"a": 1}


def test_batch_sends_only_question_and_resumes_existing_runs(tmp_path, monkeypatch):
    import sys

    import httpx

    from workbench.evaluation.benchmark import main

    source = tmp_path / "techqa.json"
    source.write_text(
        json.dumps([
            {
                "id": "DEV_Q1",
                "question": "q",
                "answer": "a",
                "is_impossible": False,
                "contexts": [{"filename": "doc.txt", "text": "source text"}],
            }
        ])
    )
    data = tmp_path / "data"
    prepare("techqa", source, data, "fixture")
    doc = json.loads((data / "corpus.jsonl").read_text())
    row = sample()
    run, diag = row["source_run"], row["raw_retrieval"]
    diag["evidence"][0]["document_name"] = doc["upload_filename"]
    text = f"[E1] {doc['upload_filename']}\nsource text\n"
    run["context_bundle"]["sent_text"] = text
    run["context_bundle"]["sent_text_hash"] = sha(text)
    posts = []

    def handler(req):
        if req.method == "POST":
            assert req.headers["X-Requested-With"] == "GraphRAG"
            body = json.loads(req.content)
            assert set(body) == {"question", "kb_ids", "config", "request_key", "engine", "agent_config"}
            assert body["engine"] == "legacy" and body["agent_config"] is None
            posts.append(body)
            return httpx.Response(202, json={"run_id": "r1"})
        if req.url.path.endswith("/indexes"):
            return httpx.Response(200, json={"active_revision": "r"})
        return httpx.Response(
            200, json=diag if req.url.path.endswith("/retrieval") else run
        )

    original = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setenv("RAG_BENCH_SESSION", "fixture")
    out = tmp_path / "batch"
    args = [
        "run",
        "--dataset",
        str(data),
        "--output",
        str(out),
        "--strategy",
        "H",
        "--kb-id",
        "kb",
        "--execute",
        "--limit",
        "0",
    ]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        main()
    assert not posts  # Explicit batch budget is required before any request.
    args += ["--batch-model-budget", "6"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    monkeypatch.setattr(sys, "argv", args + ["--resume"])
    main()
    assert len(posts) == 1
    saved = json.loads((out / "samples.jsonl").read_text())
    assert saved["context_document_recall"] == 1


def test_comparison_refuses_different_judge_and_excludes_missing_pairs(tmp_path):
    from scripts.compare_ragas import compare

    for name in ["left", "right"]:
        p = tmp_path / name
        write(
            p / "manifest.json",
            {
                "dataset_id": "d",
                "protocol_hash": "judge1",
                "reference_fingerprint": "same-gold",
                "scope": {},
                "case_ids": ["q"],
                "strategy": name,
                "rag_config": {"providers": {}, "retrieval": config_for("H")},
            },
        )
        write(
            p / "scores.jsonl",
            [
                {
                    "case_id": "q",
                    "metrics": {
                        m: {
                            "value": 0.8 if name == "left" else None,
                            "state": "scored" if name == "left" else "failed",
                        }
                        for m in METRICS
                    },
                }
            ],
            lines=True,
        )
    result = compare(tmp_path / "left", tmp_path / "right")
    assert result["metrics"]["faithfulness"]["paired_valid"] == 0
    assert result["metrics"]["faithfulness"]["mean_right_minus_left"] is None
    path = tmp_path / "right" / "manifest.json"
    data = json.loads(path.read_text())
    data["protocol_hash"] = "changed"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="protocol_hash"):
        compare(tmp_path / "left", tmp_path / "right")


def test_benchmark_plan_matches_api_defaults_after_parent_context_upgrade():
    from workbench.domain.contracts import RetrievalConfig
    from workbench.evaluation.benchmark import STRATEGIES, config_for

    for strategy in STRATEGIES:
        config = config_for(strategy)
        assert config == RetrievalConfig.model_validate(config).model_dump()
        assert config["parent_context"] is True
