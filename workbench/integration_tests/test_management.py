"""Explicit real-service tests. Requires this project's PostgreSQL and Redis."""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from celery import Celery
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url

from workbench.enterprise import create_enterprise_app
from workbench.security import password_hash
from workbench.settings import Settings
from workbench.storage.database import Database
from workbench.storage.schema import Chunk, Job, JobAttempt, User, utcnow
from workbench.workers.dispatch import dispatch_once
from workbench.workers.ingest import claim, recover_expired, run_ingestion


@pytest.fixture
def platform(tmp_path):
    settings = Settings.from_env()
    schema = "integration_" + uuid4().hex
    admin = create_engine(settings.database_url)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = (
        make_url(settings.database_url)
        .update_query_dict({"options": f"-csearch_path={schema}"})
        .render_as_string(hide_password=False)
    )
    settings = replace(settings, database_url=url, asset_root=tmp_path / "assets")
    database = Database(url)
    # Apply the actual migration to the isolated test schema.
    env = {
        **os.environ,
        "WORKBENCH_DATABASE_URL": url,
        "WORKBENCH_ASSET_ROOT": str(settings.asset_root),
    }
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=env,
        check=True,
        capture_output=True,
    )
    with database.transaction() as db:
        db.add(
            User(
                email="integration@example.test",
                password_hash=password_hash("integration-password-123"),
            )
        )
    client = TestClient(create_enterprise_app(settings, database))
    client.headers["X-Requested-With"] = "GraphRAG"
    client.post(
        "/api/session",
        json={
            "email": "integration@example.test",
            "password": "integration-password-123",
        },
    ).raise_for_status()
    kb = client.post(
        "/api/knowledge-bases", json={"name": "真实服务 · 合成验证"}
    ).json()["id"]
    try:
        yield client, database, settings, kb, env
    finally:
        client.close()
        database.engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def upload(
    client, kb, content=b"# Synthetic manual\n\nACME-7 E100: restart the service.\n"
):
    response = client.post(
        f"/api/knowledge-bases/{kb}/documents",
        files={"file": ("synthetic.md", content)},
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_postgres_concurrent_duplicate_claim_and_recovery(platform):
    client, database, settings, kb, _ = platform
    item = upload(client, kb)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(lambda _: claim(database, item["job_id"], settings), range(6))
        )
    assert sum(result is not None for result in results) == 1
    with database.transaction() as db:
        db.get(Job, item["job_id"]).lease_expires_at = utcnow() - timedelta(seconds=1)
    assert recover_expired(database, settings) == 1
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(
            pool.map(
                lambda _: run_ingestion(database, settings, item["job_id"]), range(6)
            )
        )
    with database.transaction() as db:
        assert db.get(Job, item["job_id"]).status == "succeeded"
        assert db.scalar(select(func.count()).select_from(Chunk)) == 1
        assert db.scalar(select(func.count()).select_from(JobAttempt)) == 2


def test_real_celery_delivery_restart_and_asset_cleanup(platform, tmp_path):
    client, database, settings, kb, env = platform
    queue = "graphrag-integration-" + uuid4().hex
    sender = Celery("integration", broker=settings.redis_url)
    log = (tmp_path / "worker.log").open("w")
    worker = None

    def start():
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "workbench.workers.celery_app:celery_app",
                "worker",
                "--pool=solo",
                "--loglevel=WARNING",
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
                "--queues",
                queue,
                "--hostname",
                queue,
            ],
            env=env,
            stdout=log,
            stderr=log,
        )

    def send(job_id):
        sender.send_task("graphrag.ingest", args=[job_id], queue=queue, retry=False)

    def wait_done(job_id):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            status = client.get(f"/api/jobs/{job_id}").json()
            if status["status"] in {"succeeded", "failed", "cancelled"}:
                assert status["status"] == "succeeded", status
                return status
            time.sleep(0.2)
        raise AssertionError("Worker did not complete; inspect worker log")

    try:
        # Persist and dispatch while worker is stopped; no synchronous parsing.
        first = upload(client, kb)
        assert dispatch_once(database, send) == 1
        assert client.get(f"/api/jobs/{first['job_id']}").json()["status"] == "queued"
        worker = start()
        assert wait_done(first["job_id"])["attempt_count"] == 1
        worker.terminate()
        worker.wait(timeout=15)
        worker = None
        # API restart reads the same durable content while the worker is offline.
        with TestClient(
            create_enterprise_app(settings, Database(settings.database_url))
        ) as restarted:
            restarted.cookies.update(client.cookies)
            assert (
                restarted.get(
                    f"/api/document-versions/{first['version_id']}/blocks"
                ).json()["chunk_count"]
                == 1
            )
        second = upload(client, kb, b"# Version two\n\nAnother synthetic document.")
        assert dispatch_once(database, send) == 1
        worker = start()
        wait_done(second["job_id"])
        # Duplicate broker delivery does not create another attempt.
        send(second["job_id"])
        deletion = client.delete(f"/api/documents/{first['document_id']}").json()
        assert (
            client.get(
                f"/api/document-versions/{first['version_id']}/original"
            ).status_code
            == 404
        )
        dispatch_once(database, send)
        for job_id in deletion["cleanup_job_ids"]:
            wait_done(job_id)
        assert len(list(settings.asset_root.rglob("*.md"))) == 1
        assert client.get(f"/api/jobs/{second['job_id']}").json()["attempt_count"] == 1
    finally:
        if worker:
            worker.terminate()
            try:
                worker.wait(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        sender.close()
        from redis import Redis

        redis = Redis.from_url(settings.redis_url)
        redis.delete(queue, f"_kombu.binding.{queue}")
        redis.close()
        log.close()
