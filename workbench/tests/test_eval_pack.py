"""Synthetic data checks for the offline fixed evaluation pack."""

import json
import zipfile

import pytest

from workbench.evaluation.datasets import document, techqa, telequad
from workbench.evaluation.pack import (
    add_techqa_corpus,
    export_dataset,
    select_cases,
    wrap_for_upload,
)


def test_wrap_preserves_words_offsets_and_is_reversible():
    body = "word " * 1000
    wrapped, changes = wrap_for_upload(body)
    assert len(wrapped) == len(body) and wrapped.split() == body.split()
    assert max(map(len, wrapped.splitlines())) <= 1800
    restored = list(wrapped)
    for change in changes:
        restored[change["offset"]] = change["original"]
    assert "".join(restored) == body
    with pytest.raises(ValueError, match="unbreakable"):
        wrap_for_upload("x" * 3000)


def test_bad_annotations_quarantined_not_silently_repaired(tmp_path):
    path = tmp_path / "telequad.json"
    qa = {
        "id": "bad",
        "question": "q",
        "answers": [{"text": "wrong", "answer_start": 0, "answer_end": 5}],
        "is_impossible": False,
    }
    negative = {
        "id": "negative",
        "question": "unknown?",
        "answers": [{"text": "", "answer_start": 0, "answer_end": 0}],
        "is_impossible": True,
    }
    path.write_text(
        json.dumps(
            {
                "data": [
                    {
                        "docid": "d",
                        "title": "title",
                        "paragraphs": [
                            {"context": "original content", "qas": [qa, negative]}
                        ],
                    }
                ]
            }
        )
    )
    with pytest.raises(ValueError, match="span"):
        telequad(path)
    rejected = []
    docs, rows = telequad(path, rejected)
    assert len(docs) == 1 and len(rejected) == 1
    assert rejected[0]["upstream_annotation"] == qa
    assert len(rows) == 1 and rows[0]["gold_evidence"] == []
    assert rows[0]["expected_status"] == "refused"


def test_techqa_empty_answer_keeps_document_but_not_eval_case(tmp_path):
    path = tmp_path / "train.json"
    path.write_text(
        json.dumps(
            [
                {
                    "id": "DEV_Q1",
                    "question": "q",
                    "answer": "",
                    "is_impossible": False,
                    "contexts": [{"filename": "d.txt", "text": "actual source"}],
                }
            ]
        )
    )
    rejected = []
    docs, rows = techqa(path, rejected)
    assert len(docs) == 1 and not rows and len(rejected) == 1


def test_sampling_deterministic_balanced_and_no_duplicate_groups():
    cases = []
    for i in range(30):
        cases.append(
            {
                "case_id": str(i),
                "question": "question " + str(i),
                "question_type": "a" if i % 2 else "b",
                "gold_doc_ids": ["doc" + str(i // 2)],
                "gold_evidence": [],
                "expected_status": "answered",
                "split": "unspecified",
            }
        )
    one, _ = select_cases(cases, [], 10, "fixed", "multihop")
    two, _ = select_cases(list(reversed(cases)), [], 10, "fixed", "multihop")
    assert [r["case_id"] for r in one] == [r["case_id"] for r in two]
    assert len({r["sampling_group"] for r in one}) == 10
    assert sum(r["question_type"] == "a" for r in one) == 5
    assert all(r["split"] == "evaluation" for r in one)


def test_archive_pool_includes_non_gold_docs_and_rejects_zip_slip(tmp_path):
    archive = tmp_path / "corpus.zip"
    docs = [document("gold.txt", "original", "gold.txt", upstream_filename="gold.txt")]
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("corpus/gold.txt", "original")
        z.writestr("corpus/negative.txt", "distractor")
        z.writestr("corpus/another.txt", "another distractor")
    pool, audit = add_techqa_corpus(docs, archive, limit=2)
    assert len(pool) == 2 and audit["selected_distractors"] == 1
    assert docs[0]["doc_id"] in {d["doc_id"] for d in pool}
    with zipfile.ZipFile(archive, "a") as z:
        z.writestr("../unsafe.txt", "unsafe")
    with pytest.raises(ValueError, match="unsafe_archive"):
        add_techqa_corpus(docs, archive, limit=2)


def test_export_separates_source_and_gold_and_rejects_overwrite(tmp_path):
    source = tmp_path / "raw"
    source.mkdir()
    q = {
        "id": "q",
        "question": "EVAL_QUESTION",
        "answers": [{"text": "42", "answer_start": 6, "answer_end": 8}],
        "is_impossible": False,
    }
    (source / "TeleQuAD-v4-full.json").write_text(
        json.dumps(
            {
                "data": [
                    {
                        "docid": "d",
                        "title": "title",
                        "source": "3gpp-doc",
                        "paragraphs": [{"context": "value 42", "qas": [q]}],
                    }
                ]
            }
        )
    )
    output = tmp_path / "prepared"
    manifest = export_dataset("telequad", source, output, "fixture", 1, "fixed")
    assert manifest["cases"] == 1 and manifest["documents"] == 1
    assert next((output / "documents").iterdir()).read_text() == "value 42"
    assert "EVAL_QUESTION" in (output / "cases.jsonl").read_text()
    assert (
        json.loads((output / "parser-audit.json").read_text())["query_ready"] is False
    )
    with pytest.raises(FileExistsError):
        export_dataset("telequad", source, output, "fixture", 1, "fixed")
