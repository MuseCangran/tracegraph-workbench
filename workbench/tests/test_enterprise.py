"""Offline contract tests; no service startup, network, or model calls."""

from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from workbench.enterprise import create_enterprise_app
from workbench.ingestion.text import chunk_blocks, parse_text
from workbench.security import password_hash
from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import (
    Base,
    Chunk,
    ContentBlock,
    Job,
    OutboxEvent,
    User,
    utcnow,
)
from workbench.workers.dispatch import dispatch_once, recover_queued
from workbench.workers.ingest import claim, recover_expired, run_ingestion


@pytest.fixture
def platform(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'contracts.sqlite'}",
        asset_root=tmp_path / "assets",
    )
    database = Database(settings.database_url)
    Base.metadata.create_all(database.engine)
    with database.transaction() as db:
        db.add_all(
            User(email=email, password_hash=password_hash("test-password-123"))
            for email in ("alice@example.test", "bob@example.test")
        )
    app = create_enterprise_app(settings, database)
    with TestClient(app) as client:
        client.headers["X-Requested-With"] = "GraphRAG"
        assert (
            client.post(
                "/api/session",
                json={"email": "alice@example.test", "password": "test-password-123"},
            ).status_code
            == 200
        )
        kb = client.post("/api/knowledge-bases", json={"name": "合成知识库"}).json()[
            "id"
        ]
        yield client, database, settings, kb
    database.engine.dispose()


def upload(
    client, kb, content="# 产品说明\n\n型号 ACME-7 支持错误码 E100。\n", name="guide.md"
):
    response = client.post(
        f"/api/knowledge-bases/{kb}/documents",
        files={"file": (name, content.encode(), "text/plain")},
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_parse_preserves_code_table_and_exact_lines():
    text = "# 参数\n\n产品说明\n\n```python\nprint('a')\n\nprint('b')\n```\n\n|型号|单位|\n|---|---|\n|ACME-7|ms|\n"
    blocks = parse_text(text.encode(), True)
    assert [b.kind for b in blocks] == ["heading", "paragraph", "code", "table"]
    code = blocks[2]
    assert (code.line_start, code.line_end) == (5, 9)
    assert code.text == "\n".join(text.splitlines()[4:9])
    assert code.heading_path == ["参数"]
    chunks = chunk_blocks(blocks, limit=20)
    assert any(body == code.text for body, _ in chunks)
    assert any("|型号|单位|" in body and "|ACME-7|ms|" in body for body, _ in chunks)


def test_upload_duplicate_worker_idempotency_and_restart(platform):
    client, database, settings, kb = platform
    item = upload(client, kb)
    duplicate = upload(client, kb)
    assert duplicate["duplicate"] and duplicate["job_id"] == item["job_id"]
    run_ingestion(database, settings, item["job_id"])
    run_ingestion(database, settings, item["job_id"])
    status = client.get(f"/api/jobs/{item['job_id']}").json()
    assert status["status"] == "succeeded" and status["attempt_count"] == 1
    preview = client.get(f"/api/document-versions/{item['version_id']}/blocks").json()
    assert preview["version"]["status"] == "parsed" and not preview["query_ready"]
    assert preview["items"][1]["locator"] == {"line_start": 3, "line_end": 3}
    with TestClient(
        create_enterprise_app(settings, Database(settings.database_url))
    ) as restarted:
        restarted.cookies.update(client.cookies)
        assert (
            restarted.get(f"/api/knowledge-bases/{kb}/documents").json()["total"] == 1
        )


def test_reader_cannot_write_and_revocation_blocks_saved_urls(platform):
    client, database, settings, kb = platform
    item = upload(client, kb)
    run_ingestion(database, settings, item["job_id"])
    assert (
        client.put(
            f"/api/knowledge-bases/{kb}/members",
            json={"email": "bob@example.test", "role": "reader"},
        ).status_code
        == 200
    )
    with TestClient(client.app) as bob:
        bob.headers["X-Requested-With"] = "GraphRAG"
        bob.post(
            "/api/session",
            json={"email": "bob@example.test", "password": "test-password-123"},
        )
        assert (
            bob.get(f"/api/document-versions/{item['version_id']}/original").status_code
            == 200
        )
        assert (
            bob.post(
                f"/api/knowledge-bases/{kb}/documents", files={"file": ("b.txt", b"b")}
            ).status_code
            == 403
        )
        members = client.get(f"/api/knowledge-bases/{kb}/members").json()
        bob_id = next(m["user_id"] for m in members if m["email"] == "bob@example.test")
        assert (
            client.delete(f"/api/knowledge-bases/{kb}/members/{bob_id}").status_code
            == 204
        )
        for path in [
            f"/api/document-versions/{item['version_id']}/original",
            f"/api/document-versions/{item['version_id']}/blocks",
            f"/api/jobs/{item['job_id']}",
        ]:
            assert bob.get(path).status_code == 404


def test_cancel_retry_lease_recovery_and_attempts(platform):
    client, database, settings, kb = platform
    item = upload(client, kb)
    assert (
        client.post(f"/api/jobs/{item['job_id']}/cancel").json()["status"]
        == "cancelled"
    )
    run_ingestion(database, settings, item["job_id"])
    assert client.post(f"/api/jobs/{item['job_id']}/retry").status_code == 200
    claimed = claim(database, item["job_id"], settings)
    assert claimed
    assert claim(database, item["job_id"], settings) is None
    with database.transaction() as db:
        db.get(Job, item["job_id"]).lease_expires_at = utcnow() - timedelta(seconds=5)
    assert recover_expired(database, settings) == 1
    run_ingestion(database, settings, item["job_id"])
    status = client.get(f"/api/jobs/{item['job_id']}").json()
    assert status["status"] == "succeeded"
    assert [(a["status"], a["error_code"]) for a in status["attempts"]] == [
        ("failed", "lease_expired"),
        ("succeeded", None),
    ]


def test_outbox_broker_failure_retains_pending_event(platform):
    client, database, _, kb = platform
    item = upload(client, kb)

    def unavailable(job_id):
        raise ConnectionError("offline")

    assert dispatch_once(database, unavailable) == 0
    status = client.get(f"/api/jobs/{item['job_id']}").json()
    assert status["pending_delivery"] and status["status"] == "queued"
    with database.transaction() as db:
        event = db.scalar(
            select(OutboxEvent).where(OutboxEvent.job_id == item["job_id"])
        )
        assert event.delivery_attempts == 1 and event.sent_at is None
        event.available_at = utcnow() - timedelta(seconds=1)
    sent = []
    assert dispatch_once(database, sent.append) == 1
    assert sent == [item["job_id"]]


def test_delete_hides_immediately_then_cleans_content_and_asset(platform):
    client, database, settings, kb = platform
    item = upload(client, kb)
    run_ingestion(database, settings, item["job_id"])
    result = client.delete(f"/api/documents/{item['document_id']}")
    assert result.status_code == 202
    assert (
        client.get(f"/api/document-versions/{item['version_id']}/blocks").status_code
        == 404
    )
    assert (
        client.get(f"/api/document-versions/{item['version_id']}/original").status_code
        == 404
    )
    for job_id in result.json()["cleanup_job_ids"]:
        run_ingestion(database, settings, job_id)
    with database.transaction() as db:
        assert db.scalar(select(func.count()).select_from(ContentBlock)) == 0
        assert db.scalar(select(func.count()).select_from(Chunk)) == 0
    assert not list(settings.asset_root.rglob("*.md"))


def test_invalid_format_and_cross_origin_do_not_create_jobs(platform):
    client, database, settings, kb = platform
    assert (
        client.post(
            f"/api/knowledge-bases/{kb}/documents",
            files={"file": ("fake.md", b"PK\x00\x01")},
        ).status_code
        == 415
    )
    assert (
        client.post(
            f"/api/knowledge-bases/{kb}/documents",
            files={"file": ("scan.pdf", b"%PDF")},
        ).status_code
        == 415
    )
    assert client.post("/api/knowledge-bases", json={"name": " "}).status_code == 422
    assert (
        client.post(
            "/api/knowledge-bases",
            headers={"Origin": "https://untrusted.example"},
            json={"name": "x"},
        ).status_code
        == 403
    )
    with database.transaction() as db:
        assert db.scalar(select(func.count()).select_from(Job)) == 0
    small = replace(settings, max_upload_bytes=10)
    with TestClient(create_enterprise_app(small, database)) as limited:
        limited.headers["X-Requested-With"] = "GraphRAG"
        limited.cookies.update(client.cookies)
        assert (
            limited.post(
                f"/api/knowledge-bases/{kb}/documents",
                files={"file": ("large.txt", b"x" * 100)},
            ).status_code
            == 413
        )


def test_version_history_and_last_admin_guard(platform):
    client, database, settings, kb = platform
    first = upload(client, kb)
    run_ingestion(database, settings, first["job_id"])
    second = client.post(
        f"/api/documents/{first['document_id']}/versions",
        files={"file": ("guide.md", "# 新版\n\n参数更新。".encode())},
    )
    assert second.status_code == 202
    run_ingestion(database, settings, second.json()["job_id"])
    versions = client.get(f"/api/documents/{first['document_id']}/versions").json()
    assert [v["number"] for v in versions] == [2, 1]
    assert (
        client.get(f"/api/document-versions/{first['version_id']}/original").status_code
        == 200
    )
    assert (
        client.put(
            f"/api/knowledge-bases/{kb}/members",
            json={"email": "alice@example.test", "role": "reader"},
        ).status_code
        == 409
    )


def test_parser_failure_is_not_reported_as_success(platform):
    client, database, settings, kb = platform
    item = upload(client, kb, content=" \n\n")
    run_ingestion(database, settings, item["job_id"])
    status = client.get(f"/api/jobs/{item['job_id']}").json()
    assert status["status"] == "failed" and status["error_code"] == "invalid_text"
    assert (
        client.get(f"/api/document-versions/{item['version_id']}/blocks").json()[
            "total"
        ]
        == 0
    )


def test_lost_broker_message_is_redelivered_from_sql(platform):
    client, database, _, kb = platform
    item = upload(client, kb)
    dispatch_once(database, lambda job_id: None)
    with database.transaction() as db:
        db.get(Job, item["job_id"]).created_at = utcnow() - timedelta(minutes=5)
        event = db.scalar(
            select(OutboxEvent).where(OutboxEvent.job_id == item["job_id"])
        )
        event.sent_at = utcnow() - timedelta(minutes=5)
    assert recover_queued(database) == 1
    assert recover_queued(database) == 0
    assert client.get(f"/api/jobs/{item['job_id']}").json()["pending_delivery"]


def test_superseded_worker_cannot_publish_after_lease_recovery(platform, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from workbench.workers import ingest

    client, database, settings, kb = platform
    item = upload(client, kb)
    entered, release = Event(), Event()
    from workbench.ingestion import parse_cache
    original_parse = parse_cache.parse_text
    first = [True]

    def delayed(data, markdown=False):
        if first[0]:
            first[0] = False
            entered.set()
            assert release.wait(10)
            return original_parse(b"STALE WORKER OUTPUT", markdown)
        return original_parse(data, markdown)

    monkeypatch.setattr(parse_cache, "parse_text", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        stale = pool.submit(run_ingestion, database, settings, item["job_id"])
        try:
            assert entered.wait(5)
            with database.transaction() as db:
                db.get(Job, item["job_id"]).lease_expires_at = utcnow() - timedelta(
                    seconds=1
                )
            assert recover_expired(database, settings) == 1
            run_ingestion(database, settings, item["job_id"])
        finally:
            release.set()
        stale.result(timeout=5)
    preview = client.get(f"/api/document-versions/{item['version_id']}/blocks").json()
    assert all("STALE" not in row["text"] for row in preview["items"])
    assert preview["version"]["status"] == "parsed"


def test_readonly_legacy_import_preserves_payload_and_is_idempotent(platform, tmp_path):
    import hashlib

    from workbench.conversations import ConversationStore
    from workbench.manage import import_conversations

    client, database, _, _ = platform
    old = ConversationStore(tmp_path / "legacy")
    conversation = old.create("historical-index")
    old.append(
        conversation["id"],
        "历史问题",
        "local",
        {"answer": "历史回答", "sources": [{"id": "unmapped"}]},
    )
    before = hashlib.sha256(old.path.read_bytes()).hexdigest()
    result = import_conversations(database, old.path, "alice@example.test")
    assert (
        result["conversations"] == 1
        and result["turns"] == 1
        and result["newly_imported"] == 1
    )
    assert (
        import_conversations(database, old.path, "alice@example.test")["newly_imported"]
        == 0
    )
    assert hashlib.sha256(old.path.read_bytes()).hexdigest() == before
    archive = client.get("/api/legacy/conversations").json()[0]
    assert archive["reference_status"] == "historical_unavailable"
    assert archive["payload"]["turns"][0]["question"] == "历史问题"
    assert "unmapped" in archive["payload"]["turns"][0]["response_json"]
