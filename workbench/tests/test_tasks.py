"""Task API and fenced RAGAS lifecycle with synthetic inputs; never call models."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from workbench.tests.test_enterprise import platform, upload
from workbench.tests.test_benchmark_data import sample
from workbench.storage.schema import Membership, User, utcnow


def test_task_list_uses_existing_ingestion_and_cancel_permissions(platform):
    client, database, _, kb = platform
    item = upload(client, kb)
    response = client.get('/api/tasks')
    assert response.status_code == 200
    task = response.json()['items'][0]
    assert (task['id'], task['kind'], task['status'], task['can_cancel']) == (item['job_id'], 'ingestion', 'queued', True)
    with database.transaction() as db:
        user = db.scalar(select(User).where(User.email == 'alice@example.test'))
        db.get(Membership, (kb, user.id)).role = 'reader'
    assert client.get('/api/tasks').json()['items'][0]['can_cancel'] is False
    assert client.post(f"/api/tasks/ingestion/{item['job_id']}/cancel").status_code == 403
    with database.transaction() as db:
        db.delete(db.get(Membership, (kb, user.id)))
    assert client.get('/api/tasks').json() == {'items': []}
    assert client.get(f"/api/tasks/ingestion/{item['job_id']}").status_code == 404


@pytest.fixture
def ragas(platform, tmp_path, monkeypatch):
    client, database, settings, kb = platform
    from workbench.configuration.service import ConfigService
    import workbench.api.tasks as api
    service = ConfigService(tmp_path / '.env')
    with database.transaction() as db:
        user_id = db.scalar(select(User.id).where(User.email == 'alice@example.test'))
    service.grant_admin(user_id)
    monkeypatch.setattr(api, 'ConfigService', lambda: service)
    monkeypatch.setattr('workbench.tasks.ragas.ConfigService', lambda: service)
    root = tmp_path / 'evaluation'
    root.mkdir()
    (root / 'samples.jsonl').write_text(json.dumps(sample()) + '\n')
    monkeypatch.setenv('WORKBENCH_EVALUATION_ROOT', str(root))
    monkeypatch.delenv('RAGAS_JUDGE_BASE_URL', raising=False)
    monkeypatch.delenv('RAGAS_JUDGE_MODEL', raising=False)
    return client, database, settings, root


def submit(client, **changes):
    return client.post('/api/tasks/ragas', json={'sample_id': 'samples.jsonl', 'execute': False, 'max_calls': 0, 'request_key': 'unique-request-1', **changes})


def test_ragas_catalog_admin_only_and_no_execution_without_budget(platform, ragas):
    client, _, _, _ = ragas
    catalog = client.get('/api/tasks/ragas/catalog')
    assert catalog.status_code == 200
    assert catalog.json()['samples'] == [{'id': 'samples.jsonl', 'label': 'samples.jsonl'}]
    assert catalog.json()['can_execute'] is False
    for body in [{'execute': True}, {'max_calls': 3}, {'execute': True, 'max_calls': -1}, {'max_calls': True}]:
        assert submit(client, **body).status_code == 422
    assert submit(client, execute=True, max_calls=2).status_code == 409
    client.post('/api/session', json={'email': 'bob@example.test', 'password': 'test-password-123'})
    assert client.get('/api/tasks/ragas/catalog').status_code == 403
    assert submit(client).status_code == 403


def test_ragas_snapshot_idempotency_and_offline_subprocess(ragas):
    from workbench.tasks.ragas import run_ragas
    client, database, settings, root = ragas
    created = submit(client)
    assert created.status_code == 202, created.text
    task_id = created.json()['id']
    assert submit(client).json()['id'] == task_id
    assert submit(client, sample_id='other.jsonl').status_code == 409
    (root / 'samples.jsonl').write_text('changed after submission')
    run_ragas(database, settings, task_id)
    result = client.get(f'/api/tasks/ragas/{task_id}').json()
    assert result['status'] == 'succeeded', result
    assert result['result']['mode'] == 'preflight_only_no_model_calls'
    assert result['result']['samples'] == 1
    assert 'source text' not in json.dumps(result)
    run_ragas(database, settings, task_id)
    assert client.get(f'/api/tasks/ragas/{task_id}').json() == result


def test_ragas_catalog_rejects_paths_symlinks_and_invalid_samples(ragas, tmp_path):
    client, _, _, root = ragas
    outside = tmp_path / 'outside.jsonl'
    outside.write_text(json.dumps(sample()))
    (root / 'escape.jsonl').symlink_to(outside)
    (root / 'nested').symlink_to(tmp_path, target_is_directory=True)
    (root / 'bad.jsonl').write_text('{"secret":"not a sample"}')
    for path in ['../outside.jsonl', str(outside), 'escape.jsonl', 'nested/outside.jsonl', 'bad.jsonl']:
        assert submit(client, sample_id=path).status_code == 422
    assert 'escape.jsonl' not in json.dumps(client.get('/api/tasks/ragas/catalog').json())


def test_cancel_queued_prevents_any_worker_execution(ragas):
    from workbench.tasks.ragas import claim_task, dispatch_tasks
    client, database, _, _ = ragas
    task_id = submit(client).json()['id']
    result = client.post(f'/api/tasks/ragas/{task_id}/cancel').json()
    assert result['status'] == 'cancelled' and result['cancel_requested']
    assert result['can_cancel'] is False
    assert claim_task(database, task_id) is None
    assert dispatch_tasks(database, lambda _: pytest.fail('cancelled task sent')) == 0


def test_ragas_duplicate_claim_expired_lease_fences_completion_and_never_retries(ragas):
    from workbench.storage.schema import RagasTask
    from workbench.tasks.ragas import claim_task, complete_task, dispatch_tasks, recover_expired
    client, database, _, _ = ragas
    task_id = submit(client).json()['id']
    token = claim_task(database, task_id)
    assert token
    assert claim_task(database, task_id) is None
    with database.transaction() as db:
        task = db.get(RagasTask, task_id)
        task.max_calls = 2
        task.execute = True  # Simulate a paid worker already started; no provider runs.
        task.lease_expires_at = utcnow() - timedelta(seconds=1)
    assert recover_expired(database) == 1
    assert complete_task(database, task_id, token, 'succeeded', {'invalid': True}) is False
    result = client.get(f'/api/tasks/ragas/{task_id}').json()
    assert result['status'] == 'interrupted'
    assert result['result'] is None
    assert claim_task(database, task_id) is None
    assert dispatch_tasks(database, lambda _: pytest.fail('paid retry')) == 0


def test_running_cancel_is_pending_until_worker_acknowledges(ragas):
    from workbench.tasks.ragas import claim_task, complete_task
    client, database, _, _ = ragas
    task_id = submit(client).json()['id']
    token = claim_task(database, task_id)
    response = client.post(f'/api/tasks/ragas/{task_id}/cancel').json()
    assert response['status'] == 'running' and response['cancel_requested']
    assert not response['can_cancel']
    assert complete_task(database, task_id, token, 'cancelled')
    assert client.get(f'/api/tasks/ragas/{task_id}').json()['status'] == 'cancelled'


def test_owned_child_stops_when_its_supervisor_exits():
    import subprocess
    import sys
    # A synthetic child arms the production parent-death guard. It never imports Ragas.
    child = """import os, signal
from workbench.tasks.child import arm_parent_death
def stopped(*args):
    print('terminated', flush=True)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stopped)
arm_parent_death(os.getppid())
print('armed', flush=True)
signal.pause()
"""
    supervisor = "import subprocess,sys; subprocess.Popen([sys.executable,'-c',sys.argv[1]]); sys.stdin.read(1)"
    process = subprocess.Popen([sys.executable, '-c', supervisor, child], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        import select as io_select
        assert io_select.select([process.stdout], [], [], 5)[0], 'child did not arm'
        assert process.stdout.readline().strip() == 'armed'
        stdout, stderr = process.communicate('x', timeout=5)
        assert 'terminated' in stdout, stderr
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_cancel_stops_only_the_owned_evaluator_process(ragas, monkeypatch):
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from workbench.tasks.ragas import run_ragas
    client, database, settings, _ = ragas
    task_id = submit(client).json()['id']
    ready = Event()
    children = []
    original = subprocess.Popen

    def synthetic_child(*args, **kwargs):
        process = original([sys.executable, '-c', 'import time; time.sleep(30)'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        children.append(process)
        ready.set()
        return process

    monkeypatch.setattr('workbench.tasks.ragas.subprocess.Popen', synthetic_child)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_ragas, database, settings, task_id)
        assert ready.wait(5)
        response = client.post(f'/api/tasks/ragas/{task_id}/cancel').json()
        assert response['status'] == 'running'
        future.result(timeout=8)
    assert children[0].poll() is not None
    assert client.get(f'/api/tasks/ragas/{task_id}').json()['status'] == 'cancelled'


def test_query_ownership_revoked_scope_and_owner_cancel_redaction(platform):
    from workbench.storage.schema import Conversation, IndexRevision, KnowledgeBase, QueryRun, uid
    client, database, _, kb = platform
    with database.transaction() as db:
        alice = db.scalar(select(User).where(User.email == 'alice@example.test'))
        bob = db.scalar(select(User).where(User.email == 'bob@example.test'))
        revision = IndexRevision(id=uid(), kb_id=kb, source_generation=0, status='ready', manifest={}, config_fingerprint='fixture', storage_path='fixture')
        db.add(revision)
        db.flush()
        db.get(KnowledgeBase, kb).active_index_revision_id = revision.id
        ids = []
        for user in [alice, bob]:
            conversation = Conversation(id=uid(), user_id=user.id, title='private')
            db.add(conversation)
            db.flush()
            task = QueryRun(id=uid(), user_id=user.id, conversation_id=conversation.id, request_key=uid(), question='secret-question-' + user.email, scope={'user_id':user.id, 'revisions':{kb:revision.id}, 'permission_epochs':{kb:0}}, config={})
            db.add(task)
            ids.append(task.id)
    first, other = ids
    items = client.get('/api/tasks').json()['items']
    assert [item['id'] for item in items] == [first]
    assert client.get(f'/api/tasks/query/{other}').status_code == 404
    assert client.post(f'/api/tasks/query/{other}/cancel').status_code == 404
    with database.transaction() as db:
        db.delete(db.get(Membership, (kb, alice.id)))
    assert client.get('/api/tasks').json()['items'] == []
    assert client.get(f'/api/tasks/query/{first}').status_code == 410
    response = client.post(f'/api/tasks/query/{first}/cancel')
    assert response.status_code == 200
    assert response.json()['cancel_requested'] is True
    assert 'secret-question' not in response.text
    assert response.json()['links'] == {}
    client.delete('/api/session')
    assert client.get('/api/tasks').status_code == 401


def test_dispatch_retries_broker_delivery_but_not_started_execution(ragas):
    from workbench.storage.schema import RagasTask
    from workbench.tasks.ragas import dispatch_tasks, claim_task
    client, database, _, _ = ragas
    task_id = submit(client).json()['id']
    def unavailable(_):
        raise ConnectionError('synthetic offline broker')
    with pytest.raises(ConnectionError):
        dispatch_tasks(database, unavailable)
    sent = []
    assert dispatch_tasks(database, sent.append) == 1
    assert sent == [task_id]
    assert dispatch_tasks(database, sent.append) == 0
    with database.transaction() as db:
        db.get(RagasTask, task_id).next_dispatch_at = utcnow() - timedelta(minutes=3)
    assert dispatch_tasks(database, sent.append) == 1
    assert claim_task(database, task_id)
    assert dispatch_tasks(database, sent.append) == 0


def test_task_list_can_exclude_ragas_without_hiding_business_jobs(ragas):
    client, _, _, _ = ragas
    created = submit(client).json()
    assert any(item['id'] == created['id'] for item in client.get('/api/tasks').json()['items'])
    response = client.get('/api/tasks?limit=100&include_ragas=false')
    assert response.status_code == 200
    assert response.json()['items'] == []


def test_task_list_does_not_load_large_sample_snapshots(ragas):
    from sqlalchemy import event
    client, database, _, _ = ragas
    submit(client)
    statements = []
    def observe(connection, cursor, statement, parameters, context, many):
        statements.append(statement)
    event.listen(database.engine, 'before_cursor_execute', observe)
    try:
        result = client.get('/api/tasks').json()['items']
    finally:
        event.remove(database.engine, 'before_cursor_execute', observe)
    assert len(result) == 1 and result[0]['result'] is None
    task_selects = [sql for sql in statements if 'FROM ragas_tasks' in sql]
    assert task_selects
    assert all('sample_snapshot' not in sql and 'ragas_tasks.result' not in sql for sql in task_selects)


@pytest.mark.parametrize('changed', ['RAGAS_JUDGE_BASE_URL', 'RAGAS_JUDGE_MODEL'])
def test_queued_judge_configuration_change_never_sends_current_secret_to_old_endpoint(ragas, monkeypatch, changed):
    import sys
    from workbench.tasks.ragas import run_ragas
    client, database, settings, _ = ragas
    monkeypatch.setenv('RAGAS_JUDGE_BASE_URL', 'http://original.invalid/v1')
    monkeypatch.setenv('RAGAS_JUDGE_MODEL', 'original-model')
    monkeypatch.setenv('WORKBENCH_RAGAS_PYTHON', sys.executable)
    response = submit(client, execute=True, max_calls=2)
    assert response.status_code == 202
    task_id = response.json()['id']
    monkeypatch.setenv(changed, 'http://changed.invalid/v1' if changed.endswith('BASE_URL') else 'changed-model')
    monkeypatch.setenv('RAGAS_JUDGE_API_KEY', 'new-endpoint-private-key')
    def no_child(*args, **kwargs):
        raise AssertionError('changed judge must not spawn')
    monkeypatch.setattr('workbench.tasks.ragas.subprocess.Popen', no_child)
    run_ragas(database, settings, task_id)
    result = client.get(f'/api/tasks/ragas/{task_id}')
    assert result.json()['status'] == 'failed'
    assert result.json()['error'] == 'judge_configuration_changed'
    assert 'private-key' not in result.text
