"""Offline structure, coverage, publication routing and parent citation regressions."""

import importlib
import json
import os
import re
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from workbench.domain.evidence import source_parts
from workbench.ingestion.chunking import ChunkingConfig, build_chunk_families
from workbench.ingestion.text import parse_text
from workbench.tests.test_enterprise import platform as enterprise_platform
from workbench.tests.test_enterprise import upload
from workbench.workers.ingest import run_ingestion


@pytest.fixture
def platform(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("WORKBENCH_CHUNK_"):
            monkeypatch.delenv(name)
    yield from enterprise_platform.__wrapped__(tmp_path)


def check_coverage(blocks, drafts):
    intervals = {i: [] for i in range(len(blocks))}
    for draft in drafts:
        assert draft.text == "\n\n".join(blocks[i].text[a:b] for i, a, b in draft.spans)
        for i, a, b in draft.spans:
            assert 0 <= a < b <= len(blocks[i].text)
            intervals[i].append((a, b))
    for i, ranges in intervals.items():
        end = 0
        for a, b in sorted(ranges):
            assert a <= end, (i, a, end)
            end = max(end, b)
        assert end == len(blocks[i].text)


@pytest.mark.parametrize(
    "body",
    [
        "中英文混排😀。Next sentence includes 3.14 and an identifier. " * 800,
        "x" * 30000,
        "```python\n" + "print('hello 世界')\n" * 900 + "```",
        "```json\n" + '{"long": "' + "x" * 30000 + '"}\n```',
        "| name | value |\n|---|---|\n" + "| row | 数据字段 |\n" * 800,
        "|" + "wideheader" * 2000 + "|\n|---|\n|" + "largevalue" * 2000 + "|",
    ],
)
def test_lossless_token_and_byte_budgets_for_pathological_documents(body):
    blocks = parse_text(body.encode(), True)
    config = ChunkingConfig(
        child_tokens=128, parent_tokens=512, child_bytes=1200, parent_bytes=4000
    )
    families = build_chunk_families(blocks, config)
    parents = [f.parent for f in families]
    children = [c for f in families for c in f.children]
    check_coverage(blocks, parents)
    check_coverage(blocks, children)
    for drafts, tokens, byte_limit in [
        (parents, config.parent_tokens, config.parent_bytes),
        (children, config.child_tokens, config.child_bytes),
    ]:
        assert all(
            config.count(c.retrieval_text) <= tokens
            and len(c.retrieval_text.encode()) <= byte_limit
            for c in drafts
        )
    for family in families:
        assert all(
            any(i == j and a <= start < end <= b for j, a, b in family.parent.spans)
            for child in family.children
            for i, start, end in child.spans
        )
    if body.startswith("| name"):
        assert all(c.text.startswith("| name | value |") for c in children)


def test_headings_are_bounded_and_sections_do_not_mix():
    blocks = parse_text(
        (
            "# " + "标题" * 600 + "\n\nfirst section.\n\n# Other\n\nsecond section."
        ).encode(),
        True,
    )
    config = ChunkingConfig(child_tokens=64, parent_tokens=256)
    families = build_chunk_families(blocks, config)
    check_coverage(blocks, [f.parent for f in families])
    for family in families:
        assert (
            len({tuple(blocks[i].heading_path) for i, _, _ in family.parent.spans}) == 1
        )
        assert all(config.count(c.retrieval_text) <= 64 for c in family.children)
    assert config.public()["tokenizer_sha256"]


def test_chunk_configuration_changes_fingerprint_and_rejects_invalid_sizes():
    from workbench.domain.contracts import fingerprint

    assert fingerprint(ChunkingConfig().public()) != fingerprint(
        ChunkingConfig(child_tokens=768).public()
    )
    with pytest.raises(ValueError):
        ChunkingConfig(child_tokens=4000, parent_tokens=3000)


@pytest.mark.parametrize(
    "parent_context,context_budget", [(True, 6000), (False, 6000), (True, 512)]
)
def test_real_hierarchy_build_and_query_source_binding(
    platform, monkeypatch, tmp_path, parent_context, context_budget
):
    """Real SQL/LanceDB/LangGraph, synthetic HTTP and graph sink; no model calls."""
    from workbench.agent.workflow import run_query
    from workbench.storage.schema import Chunk, IndexRevision

    client, database, settings, kb = platform
    monkeypatch.setenv("WORKBENCH_CHUNK_CHILD_TOKENS", "64")
    monkeypatch.setenv("WORKBENCH_CHUNK_PARENT_TOKENS", "256")
    monkeypatch.setenv("WORKBENCH_INDEX_ROOT", str(tmp_path / "indexes"))
    for role in ["CHAT", "EXTRACTION", "EMBEDDING"]:
        monkeypatch.setenv(f"WORKBENCH_{role}_BASE_URL", "http://contract.invalid/v1")
        monkeypatch.setenv(f"WORKBENCH_{role}_MODEL", role.lower() + "-synthetic")
    monkeypatch.setenv("WORKBENCH_EMBEDDING_DIMENSIONS", "2")
    requests, graphs = [], []

    class GraphSink:
        def build(self, *args):
            graphs.append(args[-1])

        def close(self):
            pass

    monkeypatch.setattr("workbench.graph.store.GraphStore", GraphSink)
    # Load the upstream adapter before replacing its HTTP transport factory.
    importlib.import_module("workbench.ingestion.graph_adapter")
    original = httpx.Client

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": [1.0, 0.0]}
                        for i in range(len(body["input"]))
                    ]
                },
            )
        if body["model"] == "extraction-synthetic":
            content = "<|COMPLETE|>"
        else:
            user = json.loads(body["messages"][-1]["content"])
            ids = re.findall(r"\[(E[a-f0-9]{32})\]", user["context"])
            content = json.dumps({
                "status": "answered",
                "claims": [
                    {"text": "Synthetic source assertion.", "citations": [ids[0]]}
                ],
                "missing": [],
            })
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
            },
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(respond), **kw),
    )
    item = upload(
        client, kb, "# ACME\n\n" + "ACME error E100 has a documented procedure. " * 60
    )
    run_ingestion(database, settings, item["job_id"])
    queued = client.post(f"/api/knowledge-bases/{kb}/indexes")
    assert queued.status_code == 202, queued.text
    build = queued.json()
    run_ingestion(database, settings, build["job_id"])
    with database.transaction() as db:
        revision = db.get(IndexRevision, build["revision_id"])
        assert revision.status == "ready", revision.error_code
        rows = db.scalars(
            select(Chunk).where(Chunk.id.in_(revision.manifest["chunk_ids"]))
        ).all()
        parents = {r.id: r for r in rows if r.role == "parent"}
        leaves = {r.id: r for r in rows if r.role == "leaf"}
        assert parents and all(
            r.parent_id in parents or r.parent_id is None for r in leaves.values()
        )
        assert set(revision.manifest["retrieval_chunk_ids"]) == set(leaves)
        assert set(revision.manifest["extraction_chunk_ids"]) == {
            r.id for r in rows if r.parent_id is None
        }
        assert sum(len(r["input"]) for r in requests if "input" in r) == len(leaves)
        extraction_requests = [
            r for r in requests if r["model"] == "extraction-synthetic"
        ]
        assert len(extraction_requests) == len(
            revision.manifest["extraction_chunk_ids"]
        )
        for row in rows:
            assert source_parts(db, row)[1] == row.text
        for parent in parents.values():
            assert any(
                parent.text in r["messages"][-1]["content"] for r in extraction_requests
            )
    response = client.post(
        "/api/runs",
        json={
            "question": "ACME E100",
            "kb_ids": [kb],
            "request_key": uuid4().hex,
            "config": {
                "mode": "bm25",
                "top_k": 6,
                "parent_context": parent_context,
                "context_tokens": context_budget,
            },
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    run_query(database, settings, run_id)
    result = client.get(f"/api/runs/{run_id}").json()
    assert result["status"] == "answered", result
    diagnostics = client.get(f"/api/runs/{run_id}/retrieval").json()
    selected = [e for e in diagnostics["evidence"] if e["in_context"]]
    if parent_context and context_budget == 6000:
        assert any(e["origin"] == "parent" for e in selected)
        assert all(
            not (
                e["chunk_id"] in leaves
                and leaves[e["chunk_id"]].parent_id in {s["chunk_id"] for s in selected}
            )
            for e in selected
        )
    else:
        assert all(e["origin"] != "parent" for e in selected)
        assert any(
            e["chunk_id"] in leaves and leaves[e["chunk_id"]].parent_id
            for e in selected
        )
    cited = next(e for e in selected if e["cited"])
    source = client.get(f"/api/runs/{run_id}/sources/{cited['evidence_id']}")
    assert source.status_code == 200 and source.json()["excerpt"] == cited["excerpt"]


def test_rechunk_appends_and_is_idempotent_without_rebuilding_models(
    platform, monkeypatch
):
    from workbench.ingestion.content import rechunk_knowledge_base
    from workbench.storage.schema import Chunk, DocumentVersion, KnowledgeBase

    client, database, settings, kb = platform
    item = upload(client, kb, "Long source paragraph. " * 500)
    run_ingestion(database, settings, item["job_id"])
    with database.transaction() as db:
        original = db.get(DocumentVersion, item["version_id"]).content_revision_id
        generation = db.get(KnowledgeBase, kb).generation
        rows = db.scalars(
            select(Chunk).where(Chunk.content_revision_id == original)
        ).all()
        old_sources = {r.id: source_parts(db, r)[1] for r in rows}
    monkeypatch.setenv("WORKBENCH_CHUNK_CHILD_TOKENS", "768")
    result = rechunk_knowledge_base(database, settings, kb)
    assert result["rechunked"] == 1 and result["model_calls"] == 0
    assert rechunk_knowledge_base(database, settings, kb)["rechunked"] == 0
    with database.transaction() as db:
        assert (
            db.get(DocumentVersion, item["version_id"]).content_revision_id != original
        )
        assert db.get(KnowledgeBase, kb).generation == generation + 1
        assert all(
            source_parts(db, db.get(Chunk, cid))[1] == text
            for cid, text in old_sources.items()
        )
