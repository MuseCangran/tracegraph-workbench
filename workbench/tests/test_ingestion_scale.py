"""Offline scale/routing contracts. Synthetic model HTTP and graph storage only."""

import json
import os

import httpx
import pytest
from sqlalchemy import select

from workbench.ingestion.documents import parse_csv, parse_pdf
from workbench.ingestion.publication import build_config
from workbench.models.providers import ProviderConfig
from workbench.storage.schema import IndexRevision, Job, ModelCall
from workbench.tests.test_enterprise import platform as enterprise_platform, upload
from workbench.workers.ingest import run_ingestion


@pytest.fixture(autouse=True)
def isolated_models(monkeypatch):
    for key in list(os.environ):
        if key.startswith(
            tuple(f"WORKBENCH_{role}_" for role in ["CHAT", "EXTRACTION", "EMBEDDING"])
        ):
            monkeypatch.delenv(key)
    for role in ["CHAT", "EXTRACTION", "EMBEDDING"]:
        monkeypatch.setenv(f"WORKBENCH_{role}_BASE_URL", "http://contract.invalid/v1")
        monkeypatch.setenv(f"WORKBENCH_{role}_MODEL", role.lower() + "-synthetic")
    monkeypatch.setenv("WORKBENCH_EMBEDDING_DIMENSIONS", "2")
    monkeypatch.setenv("WORKBENCH_EXTRACTION_ENABLE_THINKING", "true")
    monkeypatch.setenv("WORKBENCH_EXTRACTION_MAX_INPUT_BYTES", "100000")
    monkeypatch.setenv("WORKBENCH_BUILD_MAX_MODEL_CALLS", "0")


@pytest.fixture
def platform(tmp_path):
    yield from enterprise_platform.__wrapped__(tmp_path)


def test_extraction_config_is_independent_and_explicit_errors_do_not_fallback(
    monkeypatch,
):
    before = build_config()
    monkeypatch.setenv("WORKBENCH_CHAT_MODEL", "another-answer-model")
    assert build_config() == before
    assert ProviderConfig.from_env("extraction").model == "extraction-synthetic"
    monkeypatch.setenv("WORKBENCH_EXTRACTION_MODEL", "another-extractor")
    assert build_config() != before
    monkeypatch.setenv("WORKBENCH_EXTRACTION_MODEL", "")
    with pytest.raises(Exception, match="extraction_not_configured"):
        build_config()
    for key in list(os.environ):
        if key.startswith("WORKBENCH_EXTRACTION_"):
            monkeypatch.delenv(key)
    assert ProviderConfig.from_env("extraction") == ProviderConfig.from_env("chat")


@pytest.mark.parametrize("budget", [0, 2])
def test_build_over_200_chunks_20_communities_and_256_calls(
    platform, monkeypatch, tmp_path, budget
):
    """Exercise real publication/HTTP accounting/chunking and local LanceDB."""
    client, database, settings, kb = platform
    monkeypatch.setenv("WORKBENCH_INDEX_ROOT", str(tmp_path / "indexes"))
    monkeypatch.setenv("WORKBENCH_BUILD_MAX_MODEL_CALLS", str(budget))
    graph_writes = []

    class GraphSink:
        def build(self, kb_id, revision, graph):
            graph_writes.append(graph)

        def close(self):
            pass

    monkeypatch.setattr("workbench.graph.store.GraphStore", GraphSink)
    monkeypatch.setattr(
        "workbench.ingestion.graph_adapter.cluster_graph",
        lambda *a, **k: [(0, i, -1, ["A", "B"]) for i in range(21)],
    )
    client_class = httpx.Client

    def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            assert body["model"] == "embedding-synthetic"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": [1.0, 0.0]}
                        for i in range(len(body["input"]))
                    ]
                },
            )
        assert body["model"] == "extraction-synthetic", (
            "Builds must never call the answering model"
        )
        assert body["enable_thinking"] is True
        if "response_format" in body:
            content = json.dumps({
                "title": "Synthetic community",
                "summary": "A uses B",
                "findings": [{"summary": "Link", "explanation": "A uses B"}],
                "rating": 1,
                "rating_explanation": "Synthetic fixture",
            })
        else:
            content = '("entity"<|>A<|>SERVICE<|>A)##("entity"<|>B<|>SERVICE<|>B)##("relationship"<|>A<|>B<|>uses<|>1)##<|COMPLETE|>'
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}}]}
        )

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client_class(transport=httpx.MockTransport(respond), **kw),
    )
    item = upload(
        client, kb, "\n\n".join(f"# Part {i}\n\nA uses B." for i in range(260))
    )
    run_ingestion(database, settings, item["job_id"])
    queued = client.post(f"/api/knowledge-bases/{kb}/indexes")
    assert queued.status_code == 202, queued.text
    ids = queued.json()
    run_ingestion(database, settings, ids["job_id"])
    with database.transaction() as db:
        revision = db.get(IndexRevision, ids["revision_id"])
        job = db.get(Job, ids["job_id"])
        calls = db.scalars(
            select(ModelCall).where(ModelCall.revision_id == revision.id)
        ).all()
        if budget:
            assert (
                job.status == "failed"
                and revision.error_code == "build_model_budget_exceeded"
            )
            assert len(calls) == budget and not graph_writes
        else:
            assert job.status == "succeeded", (job.error_code, job.error_message)
            assert revision.status == "ready"
            assert len(revision.manifest["chunk_ids"]) == 260
            assert len(calls) > 256
            assert len(graph_writes[0]["communities"]) == 21
            assert len(graph_writes[0]["relations"][0]["sources"]) == 260


def test_upload_over_10_mib(platform):
    client, _, settings, kb = platform
    assert settings.max_upload_bytes == 0
    result = client.post(
        f"/api/knowledge-bases/{kb}/documents",
        files={"file": ("large.txt", b"Synthetic text.\n" * 700000)},
    )
    assert result.status_code == 202, result.text


def test_csv_over_previous_row_column_and_field_caps():
    blocks = parse_csv(b"name\n" + b"record\n" * 10001)
    assert len(blocks) == 10001 and blocks[-1].source_locator["row_end"] == 10002
    wide = parse_csv(
        (",".join(["h"] * 201) + "\n" + ",".join(["v"] * 201) + "\n").encode()
    )
    assert wide[0].source_locator["column_end"] == 201
    long_field = "x" * 140000
    assert parse_csv(("header\n" + long_field + "\n").encode())[0].source_locator[
        "cells"
    ] == [long_field]


def test_pdf_over_100_pages():
    stream = b"BT /F1 12 Tf 72 720 Td (Synthetic page) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        (
            "<< /Type /Pages /Kids ["
            + " ".join(f"{i} 0 R" for i in range(5, 106))
            + "] /Count 101 >>"
        ).encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    objects.extend(
        [
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents 4 0 R >>"
        ]
        * 101
    )
    data = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(data)
    data += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{n:010} 00000 n \n".encode() for n in offsets)
    data += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    blocks = parse_pdf(data)
    assert len(blocks) == 101 and blocks[-1].source_locator["page"] == 101


def test_ingestion_tasks_have_no_runtime_cap_but_queries_keep_their_budget(monkeypatch):
    # No broker connection: only inspect registered task options.
    monkeypatch.setenv(
        "WORKBENCH_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1:1/offline"
    )
    from workbench.workers.celery_app import ingest, query

    assert ingest.time_limit is None and ingest.soft_time_limit is None
    assert query.time_limit == 1080 and query.soft_time_limit == 1020
