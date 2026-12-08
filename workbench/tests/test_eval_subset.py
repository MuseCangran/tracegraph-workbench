"""Gold-only subsets retain all hops and source bytes, never reference text in uploads."""

import pytest

from workbench.evaluation.benchmark import load_dataset
from workbench.evaluation.files import identity, sha, write
from workbench.evaluation.subset import subset_dataset


def source_pack(root):
    docs = [
        {
            "doc_id": str(i),
            "title": str(i),
            "body": f"original document {i}",
            "body_sha256": sha(f"original document {i}"),
            "upload_filename": f"{i}.txt",
            "metadata": {},
        }
        for i in range(3)
    ]
    cases = [
        {
            "case_id": "multi",
            "question": "compare two sources",
            "reference_answer": "REFERENCE MUST NOT BE UPLOADED",
            "gold_doc_ids": ["0", "1"],
            "gold_evidence": [
                {"doc_id": str(i), "body_char_span": None} for i in range(2)
            ],
            "expected_status": "answered",
            "split": "evaluation",
            "upstream_split": "test",
            "question_type": "comparison_query",
            "human_reviewed": False,
        }
    ]
    write(root / "corpus.jsonl", docs, lines=True)
    write(root / "cases.jsonl", cases, lines=True)
    for folder in ["documents", "original-documents"]:
        (root / folder).mkdir()
        for doc in docs:
            (root / folder / doc["upload_filename"]).write_text(doc["body"])
    hashes = {p.name: sha(p.read_bytes()) for p in root.iterdir() if p.is_file()}
    write(
        root / "manifest.json",
        {
            "dataset": "multihop",
            "dataset_id": identity(hashes),
            "revision": "synthetic",
            "artifacts": hashes,
        },
    )


def test_subset_preserves_hops_excludes_distractor_and_is_reproducible(tmp_path):
    source = tmp_path / "source"
    source_pack(source)
    before = {str(p): sha(p.read_bytes()) for p in source.rglob("*") if p.is_file()}
    a = subset_dataset(source, tmp_path / "a", 1, "fixed")
    b = subset_dataset(source, tmp_path / "b", 1, "fixed")
    assert a["dataset_id"] == b["dataset_id"]
    _, cases, docs = load_dataset(tmp_path / "a")
    assert {d["doc_id"] for d in docs} == {"0", "1"}
    assert cases[0]["gold_doc_ids"] == ["0", "1"]
    assert all(
        p.read_text().startswith("original document")
        for p in (tmp_path / "a/documents").iterdir()
    )
    assert before == {
        str(p): sha(p.read_bytes()) for p in source.rglob("*") if p.is_file()
    }
    with pytest.raises(FileExistsError):
        subset_dataset(source, tmp_path / "a", 1, "fixed")


def test_subset_rejects_corrupt_source_before_creating_output(tmp_path):
    source = tmp_path / "source"
    source_pack(source)
    (source / "documents/0.txt").write_text("corrupted")
    with pytest.raises(ValueError, match="source_document_hash_mismatch"):
        subset_dataset(source, tmp_path / "out", 1, "fixed")
    assert not (tmp_path / "out").exists()
