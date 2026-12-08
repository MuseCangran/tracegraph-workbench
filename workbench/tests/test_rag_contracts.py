"""Offline regressions. Synthetic transport/vectors test contracts, not RAG quality."""

import json
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from workbench.domain.contracts import RetrievalConfig, RetrievalHit
from workbench.domain.evidence import source_parts
from workbench.ingestion.content import persist_content
from workbench.ingestion.text import build_chunks, parse_text
from workbench.models.providers import ModelError, Provider, ProviderConfig
from workbench.retrieval.fusion import fuse
from workbench.storage.schema import Chunk, ContentRevision, DocumentVersion
from workbench.tests.test_enterprise import platform as enterprise_platform
from workbench.tests.test_enterprise import upload
from workbench.workers.ingest import run_ingestion


@pytest.fixture
def platform(tmp_path):
    yield from enterprise_platform.__wrapped__(tmp_path)


def test_reparse_retains_old_ids_spans_and_content(platform):
    client, database, settings, kb = platform
    item = upload(client, kb)
    run_ingestion(database, settings, item["job_id"])
    with database.transaction() as db:
        version = db.get(DocumentVersion, item["version_id"])
        first = version.content_revision_id
        old = db.scalars(select(Chunk).where(Chunk.content_revision_id == first)).all()
        before = {c.id: source_parts(db, c)[1] for c in old}
        blocks = parse_text(
            (settings.asset_root / version.asset_path).read_bytes(), True
        )
        second = persist_content(db, version, blocks, limit=1200)
        assert second.id != first
        db.flush()
        assert {
            c.id: source_parts(db, c)[1]
            for c in db.scalars(select(Chunk).where(Chunk.content_revision_id == first))
        } == before
        again = persist_content(db, version, blocks, limit=1200)
        assert again.id == second.id
        assert len(db.scalars(select(ContentRevision)).all()) == 2


def test_heading_skip_code_pipe_table_headers_and_long_line():
    source = (
        "# A\n### B\n## C\n\n```sh\n"
        + ('echo "x|y"\n' * 80)
        + "```\n\n|model|ms|\n|---|---|\n"
        + ("|ACME-7|100|\n" * 80)
    )
    blocks = parse_text(source.encode(), True)
    assert blocks[2].heading_path == ["A", "C"]
    drafts = build_chunks(blocks, 180)
    for d in drafts:
        assert d.text == "\n\n".join(blocks[i].text[a:b] for i, a, b in d.spans)
        assert len(d.text) <= 180
    table = [d for d in drafts if blocks[d.spans[0][0]].kind == "table"]
    assert len(table) > 1 and all("|model|ms|" in d.text for d in table)
    assert all(
        blocks[i].kind == "code"
        for d in drafts
        if "echo" in d.text
        for i, a, b in d.spans
    )
    long_prose = build_chunks(parse_text(("x" * 300).encode()), 100)
    assert [len(c.text) for c in long_prose] == [100, 100, 100]
    assert "".join(c.text for c in long_prose) == "x" * 300
    unfinished = parse_text(b"```\nx|y\n", True)
    assert unfinished[0].kind == "code"


def test_rrf_keeps_channels_not_raw_score_scale():
    kb, rid, cid = [uuid4().hex for _ in range(3)]
    h = RetrievalHit(
        query_id="q",
        round=1,
        channel="dense",
        kb_id=kb,
        index_revision=rid,
        chunk_id=cid,
        rank=1,
        score=999,
        elapsed_ms=1,
        config_fingerprint="cfg",
    )
    other = h.model_copy(update={"channel": "bm25", "score": 0.001})
    ranked = fuse([h, other, h])
    assert len(ranked) == 1 and ranked[0]["channels"] == ["bm25", "dense"]
    assert ranked[0]["rrf_score"] == 2 / 61
    config = RetrievalConfig(mode="hybrid")
    assert not any([
        config.graph,
        config.rerank,
        config.followup,
        config.rewrite,
        config.adjacent,
        config.verify,
    ])


def test_provider_empty_dimension_order_timeout_and_usage(monkeypatch):
    cfg = ProviderConfig(
        kind="embedding",
        base_url="http://test.invalid/v1",
        model="synthetic-contract-only",
        dimensions=2,
    )
    real_client = httpx.Client

    def transport(request):
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            },
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(transport), **kw),
    )
    provider = Provider(cfg)
    with pytest.raises(ModelError, match="empty_input"):
        provider.embed([])
    assert provider.embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert provider.calls[0]["usage"] is None
    with pytest.raises(ModelError, match="invalid_vector"):
        Provider(replace(cfg, dimensions=3)).embed(["a", "b"])

    def timeout(request):
        raise httpx.ReadTimeout("contract test")

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(timeout), **kw),
    )
    provider = Provider(cfg)
    with pytest.raises(ModelError, match="response_unknown"):
        provider.embed(["a"])
    assert (
        provider.calls[0]["attempts"] == 1
        and provider.calls[0]["status"] == "response_unknown"
    )
    assert "api_key" not in cfg.public()


def test_missing_models_cannot_publish_or_submit(platform, monkeypatch):
    client, database, settings, kb = platform
    for key in [
        "WORKBENCH_CHAT_BASE_URL",
        "WORKBENCH_CHAT_MODEL",
        "WORKBENCH_EMBEDDING_BASE_URL",
    ]:
        monkeypatch.delenv(key, raising=False)
    item = upload(client, kb)
    run_ingestion(database, settings, item["job_id"])
    response = client.post(f"/api/knowledge-bases/{kb}/indexes")
    assert response.status_code == 503 and "not_configured" in response.text
    response = client.post(
        "/api/runs",
        json={"question": "事实是什么？", "kb_ids": [kb], "request_key": uuid4().hex},
    )
    assert response.status_code == 409 and "not_indexed" in response.text
    assert (
        client.get(f"/api/knowledge-bases/{kb}/indexes").json()["active_revision"]
        is None
    )


def prepared_revision(platform):
    from workbench.ingestion.publication import snapshot
    from workbench.storage.schema import Job, KnowledgeBase

    client, database, settings, kb = platform
    item = upload(client, kb)
    run_ingestion(database, settings, item["job_id"])
    with database.transaction() as db:
        knowledge = db.get(KnowledgeBase, kb)
        job = Job(
            id=uuid4().hex,
            kb_id=kb,
            document_version_id=item["version_id"],
            kind="index_contract",
            status="running",
            lease_token="lease",
        )
        db.add(job)
        db.flush()
        rev = snapshot(
            db,
            knowledge,
            knowledge.created_by,
            job.id,
            {"test": "no_real_models_or_index"},
        )
        return rev.id, job.id, item


def test_publication_requires_both_stores_cas_and_current_sources(platform):
    from workbench.domain.scope import ScopeError
    from workbench.ingestion.publication import publish
    from workbench.storage.schema import IndexRevision, KnowledgeBase

    client, dbase, settings, kb = platform
    rid, job, item = prepared_revision(platform)
    with pytest.raises(ValueError, match="incomplete_revision"):
        with dbase.transaction() as db:
            publish(db, rid, "lease")
    with dbase.transaction() as db:
        r = db.get(IndexRevision, rid)
        r.text_status = "ready"
        r.graph_status = "empty"
        publish(db, rid, "lease")
    with dbase.transaction() as db:
        assert db.get(KnowledgeBase, kb).active_index_revision_id == rid
    # Existing active pointer does not match the build's captured expected pointer.
    with pytest.raises(ScopeError, match="publication_conflict"):
        with dbase.transaction() as db:
            publish(db, rid, "lease")
    client.delete("/api/documents/" + item["document_id"]).raise_for_status()
    with dbase.transaction() as db:
        assert db.get(KnowledgeBase, kb).active_index_revision_id is None


def test_real_embedded_bm25_prefilter_restart_with_synthetic_vectors(tmp_path):
    import subprocess
    import sys

    from workbench.domain.contracts import QueryScope
    from workbench.retrieval.lance import LanceStore

    kb, other, rid, cid, cid2 = [uuid4().hex for _ in range(5)]
    store = LanceStore(tmp_path / "indexes")
    # Synthetic vectors validate storage isolation only. No semantic quality claim.
    store.build(
        rid,
        [
            {
                "id": cid,
                "kb_id": kb,
                "revision": rid,
                "text": "设备维护 ACME-7 E100 v2.3",
                "vector": [1.0, 0.0],
            },
            {
                "id": cid2,
                "kb_id": other,
                "revision": rid,
                "text": "设备维护 ACME-7 E100 E100 v2.3",
                "vector": [1.0, 0.0],
            },
        ],
    )
    store.validate(rid, [cid, cid2])
    scope = QueryScope(user_id="test", revisions={kb: rid}, permission_epochs={kb: 0})
    for q in ["设备维护", "ACME-7", "E100", "v2.3"]:
        hits = store.search(scope, q, RetrievalConfig(mode="bm25"))
        assert [h.chunk_id for h in hits] == [cid]
    hits = store.search(scope, "E100", RetrievalConfig(mode="dense"), [1.0, 0.0])
    assert [h.chunk_id for h in hits] == [cid]
    code = 'import lancedb,sys,json; t=lancedb.connect(sys.argv[1]).open_table("chunks"); print(t.count_rows())'
    assert (
        subprocess.check_output(
            [sys.executable, "-c", code, str(store.path(rid))], text=True
        ).strip()
        == "2"
    )
    with pytest.raises(FileExistsError):
        store.build(
            rid, [{"id": "x", "vector": [1.0, 0.0], "text": "overwrite denied"}]
        )


def test_context_and_citation_are_separate_from_retrieval():
    from workbench.agent.verification import Answer, safe_rewrite, validate_citations
    from workbench.domain.contracts import Evidence
    from workbench.retrieval.context import build_context

    def evidence(name, text):
        return Evidence(
            evidence_id=name,
            kb_id="k",
            index_revision="r",
            document_id="d",
            document_version_id="v",
            content_revision_id="c",
            document_name="manual",
            chunk_id=name,
            excerpt=text,
            spans=[],
            retrieval_text=text,
            retrieved_by=["bm25"],
        )

    a, b = evidence("Ea", "short fact"), evidence("Eb", "large " + ("x" * 200))
    context = build_context([a, b], 100)
    assert context.evidence_ids == ["Ea"] and context.omitted[0]["evidence_id"] == "Eb"
    answer = Answer(status="answered", claims=[{"text": "claim", "citations": ["Eb"]}])
    with pytest.raises(ValueError):
        validate_citations(answer, context.evidence_ids)
    assert not safe_rewrite("ACME-7 不支持 v2.3", "ACME-7 支持 v2.3")


def test_query_idempotency_branch_lock_cancel_events_and_revoked_history(
    platform, monkeypatch
):
    from workbench.agent.runs import claim_run
    from workbench.ingestion.publication import publish
    from workbench.storage.schema import IndexRevision, Turn

    client, database, settings, kb = platform
    rid, job, item = prepared_revision(platform)
    with database.transaction() as db:
        r = db.get(IndexRevision, rid)
        r.text_status = "ready"
        r.graph_status = "empty"
        publish(db, rid, "lease")
    for kind in ["CHAT", "EMBEDDING"]:
        monkeypatch.setenv(f"WORKBENCH_{kind}_BASE_URL", "http://contract.invalid/v1")
        monkeypatch.setenv(f"WORKBENCH_{kind}_MODEL", "contract-only-no-calls")
    monkeypatch.setenv("WORKBENCH_EMBEDDING_DIMENSIONS", "2")
    body = {"question": "contract question", "kb_ids": [kb], "request_key": uuid4().hex}
    first = client.post("/api/runs", json=body)
    assert first.status_code == 202, first.text
    result = first.json()
    second = client.post("/api/runs", json=body)
    assert second.json()["run_id"] == result["run_id"] and second.json()["duplicate"]
    assert (
        client.post("/api/runs", json={**body, "question": "different"}).status_code
        == 409
    )
    assert (
        client.post(
            "/api/runs",
            json={
                **body,
                "request_key": uuid4().hex,
                "conversation_id": result["conversation_id"],
            },
        ).status_code
        == 409
    )
    client.post(f"/api/runs/{result['run_id']}/cancel").raise_for_status()
    assert claim_run(database, result["run_id"]) is None
    assert client.get(f"/api/runs/{result['run_id']}").json()["status"] == "cancelled"
    streamed = client.get(f"/api/runs/{result['run_id']}/events?after=1")
    assert "event: cancelled" in streamed.text and "event: queued" not in streamed.text
    assert claim_run(database, result["run_id"]) is None
    with database.transaction() as db:
        assert len(db.scalars(select(Turn)).all()) == 1
    client.delete("/api/documents/" + item["document_id"]).raise_for_status()
    assert client.get(f"/api/runs/{result['run_id']}").status_code == 410
    assert client.get("/api/rag/conversations").json() == []


@pytest.mark.parametrize("decompose", [False, True])
def test_langgraph_records_actual_context_and_historical_metrics_without_retrieval(
    platform, monkeypatch, tmp_path, decompose
):
    """Synthetic HTTP contract run, explicitly NOT a real-model quality test."""
    import re

    from workbench.agent.workflow import run_query
    from workbench.evaluation.replay import Annotation, historical_metrics
    from workbench.ingestion.publication import publish
    from workbench.retrieval.lance import LanceStore
    from workbench.storage.schema import IndexRevision, ModelCall, QueryRun

    client, database, settings, kb = platform
    rid, job, item = prepared_revision(platform)
    for kind in ["CHAT", "EMBEDDING"]:
        monkeypatch.setenv(f"WORKBENCH_{kind}_BASE_URL", "http://contract.invalid/v1")
        monkeypatch.setenv(f"WORKBENCH_{kind}_MODEL", "contract-no-real-model")
    monkeypatch.setenv("WORKBENCH_EMBEDDING_DIMENSIONS", "2")
    monkeypatch.setenv("WORKBENCH_INDEX_ROOT", str(tmp_path / "indexes"))
    with database.transaction() as db:
        rev = db.get(IndexRevision, rid)
        rev.manifest = {
            **rev.manifest,
            "config": {"embedding": ProviderConfig.from_env("embedding").public()},
        }
        chunks = db.scalars(
            select(Chunk).where(Chunk.id.in_(rev.manifest["chunk_ids"]))
        ).all()
        cid = chunks[0].id
        LanceStore(tmp_path / "indexes").build(
            rid,
            [
                {
                    "id": c.id,
                    "kb_id": kb,
                    "revision": rid,
                    "text": c.retrieval_text,
                    "vector": [1.0, 0.0],
                }
                for c in chunks
            ],
        )
        rev.text_status = "ready"
        rev.graph_status = "empty"
        publish(db, rid, "lease")
    response = client.post(
        "/api/runs",
        json={
            "question": "ACME-7 E100",
            "kb_ids": [kb],
            "request_key": uuid4().hex,
            "config": {"mode": "bm25", "decompose": decompose},
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    real_client = httpx.Client
    requests = []

    def transport(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if "最多两个" in payload["messages"][0]["content"]:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps({
                                    "kind": "compound",
                                    "queries": ["ACME-7", "E100"],
                                })
                            },
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        ids = re.findall(r"\[E([a-f0-9]{32})\]", payload["messages"][-1]["content"])
        answer = {
            "status": "answered",
            "claims": [
                {"text": "SYNTHETIC CONTRACT ANSWER", "citations": ["E" + ids[0]]}
            ],
            "missing": [],
        }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": json.dumps(answer)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            },
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real_client(transport=httpx.MockTransport(transport), **kw),
    )
    run_query(database, settings, run_id)
    result = client.get("/api/runs/" + run_id).json()
    assert result["status"] == "answered", result
    assert result["verification"]["status"] == "not_run"
    diagnostics = client.get(f"/api/runs/{run_id}/retrieval").json()
    assert (
        diagnostics["evidence"][0]["in_context"] and diagnostics["evidence"][0]["cited"]
    )
    assert (
        result["context_bundle"]["sent_text"]
        in json.loads(requests[-1]["messages"][-1]["content"])["context"]
    )
    assert len(diagnostics["raw_events"]) == (2 if decompose else 1)
    assert len(result["usage"]["calls"]) == (2 if decompose else 1)
    assert (
        result["usage"]["calls"][-1]["request"]["messages"] == requests[-1]["messages"]
    )
    source = client.get(f"/api/runs/{run_id}/sources/E{cid}")
    assert source.status_code == 200 and source.json()["excerpt"]
    with database.transaction() as db:
        run = db.get(QueryRun, run_id)
        before = len(db.scalars(select(ModelCall)).all())
        annotation = Annotation(
            evidence_groups=[[[cid]]],
            reference_facts=["contract annotation"],
            expected_status="answered",
            human_reviewed=True,
        )
        scores = historical_metrics(db, run.user_id, run_id, annotation)
        assert (
            scores["answer"] == run.answer
            and scores["context_group_recall"] == 1
            and scores["answer_correctness"] is None
        )
        assert scores["answer_generation_calls"] == scores["retrieval_calls"] == 0
        assert len(db.scalars(select(ModelCall)).all()) == before
        changed = historical_metrics(
            db,
            run.user_id,
            run_id,
            annotation.model_copy(update={"notes": "annotation revision"}),
        )
        assert changed["score_identity"] != scores["score_identity"]

    failed = client.post(
        "/api/runs",
        json={
            "question": "ACME-7 E100",
            "kb_ids": [kb],
            "request_key": uuid4().hex,
            "config": {"mode": "bm25"},
        },
    ).json()["run_id"]
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real_client(
            transport=httpx.MockTransport(lambda request: httpx.Response(503)), **kw
        ),
    )
    run_query(database, settings, failed)
    failure = client.get("/api/runs/" + failed).json()
    assert (
        failure["status"] == "tool_error"
        and failure["stop_reason"] == "model_http_error"
    )
    assert (
        len(failure["usage"]["calls"]) == 1
        and failure["usage"]["unknown_usage_calls"] == 1
    )


def test_csv_and_native_pdf_locations_and_scan_failure():
    import io

    from PIL import Image

    from workbench.ingestion.documents import DocumentParseError, parse_document

    csv_blocks = parse_document("型号,间隔（秒）\nACME-7,30\n".encode(), "text/csv")
    assert csv_blocks[0].source_locator["row_start"] == 2
    assert csv_blocks[0].source_locator["headers"] == ["型号", "间隔（秒）"]
    assert csv_blocks[0].extraction_method == "table_serialization"
    stream = b"BT /F1 12 Tf 72 720 Td (ACME-7 E100 checks service A.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    data = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += (
        b"xref\n0 6\n0000000000 65535 f \n"
        + b"".join(f"{n:010} 00000 n \n".encode() for n in offsets[1:])
        + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    blocks = parse_document(data, "application/pdf")
    assert (
        blocks[0].source_locator["page"] == 1
        and len(blocks[0].source_locator["bbox"]) == 4
    )
    assert "ACME-7" in blocks[0].text and blocks[0].line_start is None
    output = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(output, format="PDF")
    with pytest.raises(DocumentParseError, match="ocr_required"):
        parse_document(output.getvalue(), "application/pdf")


def test_upstream_adapter_distinguishes_empty_graph_and_model_failure():
    from workbench.ingestion.graph_adapter import extract_graph

    class Empty:
        def chat(self, *args, **kwargs):
            return "<|COMPLETE|>"

    assert (
        extract_graph([{"id": "source", "text": "synthetic"}], Empty())["status"]
        == "empty"
    )

    class Failure:
        def chat(self, *args, **kwargs):
            raise ModelError("contract_model_failure")

    with pytest.raises(ModelError, match="contract_model_failure"):
        extract_graph([{"id": "source", "text": "synthetic"}], Failure())

    class Malformed:
        def chat(self, *args, **kwargs):
            return "unparseable <|COMPLETE|>"

    with pytest.raises(ModelError, match="unparseable"):
        extract_graph([{"id": "source", "text": "synthetic"}], Malformed())


def test_graph_context_admits_complete_support_group_or_records_loss():
    from workbench.domain.contracts import Evidence
    from workbench.retrieval.context import build_context

    path = {"sources": ["a", "b"], "edges": []}

    def item(cid, text):
        return Evidence(
            evidence_id="E" + cid,
            kb_id="k",
            index_revision="r",
            document_id="d",
            document_version_id="v",
            content_revision_id="c",
            document_name="doc",
            chunk_id=cid,
            excerpt=text,
            spans=[],
            retrieval_text=text,
            retrieved_by=["graph"],
            graph_paths=[path],
        )

    values = [item("a", "x" * 100), item("b", "y" * 100)]
    assert not build_context(values, 150).evidence_ids
    accepted = build_context(values, 400)
    assert (
        accepted.evidence_ids == ["Ea", "Eb"]
        and accepted.graph_path_status[0]["complete_in_context"]
    )


def test_query_decomposition_preserves_identifiers_and_rejects_missing_side():
    from workbench.agent.verification import QueryPlan, validate_query_plan

    assert validate_query_plan(
        "比较 ACME-7 v1 和 v2 不支持的功能",
        QueryPlan(
            kind="comparison",
            queries=["ACME-7 v1 不支持的功能", "ACME-7 v2 不支持的功能"],
        ),
    )
    assert not validate_query_plan(
        "ACME-7 v1 与 v2", QueryPlan(kind="comparison", queries=["ACME-7 v1"])
    )
    assert not validate_query_plan(
        "ACME-7 v1 不支持", QueryPlan(kind="single", queries=["ACME-7 v1 支持"])
    )


def test_upstream_nonempty_extraction_and_community_report_keep_sources():
    """Real upstream algorithms with synthetic completions; NOT model acceptance."""
    from workbench.ingestion.graph_adapter import extract_graph

    class Completion:
        def chat(self, messages, purpose, json_mode=False):
            if purpose == "community_report":
                return json.dumps({
                    "title": "Synthetic dependency",
                    "summary": "A connects B.",
                    "findings": [
                        {
                            "summary": "Dependency",
                            "explanation": "Synthetic contract source.",
                        }
                    ],
                    "rating": 1,
                    "rating_explanation": "Contract fixture, not a quality score",
                })
            return '("entity"<|>A<|>SERVICE<|>Synthetic A)##("entity"<|>B<|>SERVICE<|>Synthetic B)##("relationship"<|>A<|>B<|>Synthetic dependency<|>1)##<|COMPLETE|>'

    result = extract_graph(
        [
            {"id": "first", "text": "Synthetic A connects B."},
            {"id": "second", "text": "Synthetic A connects B."},
        ],
        Completion(),
    )
    assert result["status"] == "ready" and len(result["entities"]) == 2
    assert result["relations"][0]["sources"] == ["first", "second"]
    assert result["communities"] and result["communities"][0]["sources"] == [
        "first",
        "second",
    ]
