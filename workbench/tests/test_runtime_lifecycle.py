"""Runtime boundaries are substituted offline; no brokers, services or models start."""
from datetime import timedelta
from unittest.mock import MagicMock, Mock

import pytest

from workbench import service_control as sc
from workbench.tests.test_media_contracts import media_platform
from workbench.tests.test_enterprise import platform, upload


def test_task_routing_keeps_queries_out_of_ingestion_workers(monkeypatch):
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://localhost/test')
    from workbench.workers.celery_app import celery_app
    router = celery_app.amqp.router
    assert router.route({}, 'graphrag.ingest')['queue'].name == 'graphrag-specialized-ingestion'
    assert router.route({}, 'graphrag.query')['queue'].name == 'graphrag-specialized-query'
    assert router.route({}, 'graphrag.ragas')['queue'].name == 'graphrag-specialized-ragas'


@pytest.mark.parametrize('role,queue,capacity', [
    ('ingestion', 'graphrag-specialized-ingestion', '2'),
    ('query', 'graphrag-specialized-query', '2'),
    ('ragas', 'graphrag-specialized-ragas', '1'),
])
def test_worker_launch_consumes_only_its_bounded_role(role, queue, capacity):
    from workbench.workers.launch import command
    args = command(role)
    assert args[args.index('--queues') + 1] == queue
    assert args[args.index('--concurrency') + 1] == capacity
    assert args[args.index('--hostname') + 1] == role + '@%h'


def test_legacy_worker_cannot_be_adopted_as_a_split_worker(tmp_path, monkeypatch):
    controller = sc.ServiceController(tmp_path)
    record = dict(pid=42, starttime='1', boot_id='boot', cwd=str(tmp_path), token='old')
    controller.save({'worker': record})
    monkeypatch.setattr(controller, 'owned', lambda item: True)
    spawn = Mock()
    monkeypatch.setattr(sc.subprocess, 'Popen', spawn)
    with pytest.raises(sc.ServiceError, match='legacy|Legacy'):
        controller.start()
    spawn.assert_not_called()
    assert controller.status()['worker'] == 'running'


def test_preflight_uses_configured_dependency_endpoints(tmp_path, monkeypatch):
    controller = sc.ServiceController(tmp_path)
    frontend = tmp_path / 'web/dist/client/index.html'
    frontend.parent.mkdir(parents=True)
    frontend.write_text('built')
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://alice:secret@db.example:35432/test')
    monkeypatch.setenv('WORKBENCH_REDIS_URL', 'redis://cache.example:36379/4')
    monkeypatch.setenv('WORKBENCH_NEO4J_URI', 'neo4j://graph.example:37687')
    monkeypatch.setattr(sc, 'check_environment', lambda: None)
    monkeypatch.setattr(sc, 'open_pidfd', lambda pid: 999)
    monkeypatch.setattr(sc.os, 'close', lambda fd: None)
    monkeypatch.setattr(sc.importlib.util, 'find_spec', lambda name: True)
    connection = Mock(return_value=MagicMock())
    monkeypatch.setattr(sc.socket, 'create_connection', connection)
    controller.preflight(['worker-query'])
    assert [call.args[0] for call in connection.call_args_list] == [
        ('db.example', 35432), ('cache.example', 36379), ('graph.example', 37687)]


def test_role_heartbeats_do_not_turn_legacy_or_ingest_into_query_readiness(media_platform):
    from workbench.runtime.admission import heartbeat
    from workbench.runtime.diagnostics import snapshot
    from workbench.storage.schema import RuntimeHeartbeat, utcnow
    database, _, ids, *_ = media_platform
    heartbeat(database, 'worker:old-host')
    heartbeat(database, 'worker:ingestion:host')
    heartbeat(database, 'worker:query:host')
    with database.transaction() as db:
        db.get(RuntimeHeartbeat, 'worker:query:host').seen_at = utcnow() - timedelta(seconds=100)
    with database.transaction() as db:
        value = snapshot(db, ids['alice'])
    assert value['queues']['ingestion']['status'] == 'recorded_fresh'
    assert value['queues']['query']['status'] == 'not_observed'
    assert value['queues']['ragas']['status'] == 'not_observed'
    assert value['worker_status'] == 'not_observed'
    assert value['dependencies']['database']['status'] == 'connected'
    assert value['dependencies']['redis']['status'] == 'not_probed'
    assert value['real_model_validation'] == 'not_run_by_diagnostics'


def test_queue_heartbeat_records_celery_role_without_probing(media_platform, monkeypatch):
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://localhost/test')
    from types import SimpleNamespace
    from workbench.workers import celery_app
    from workbench.storage.schema import RuntimeHeartbeat
    database, _, _, *_ = media_platform
    monkeypatch.setattr(celery_app, 'Database', lambda _: database)
    monkeypatch.setattr(database.engine, 'dispose', lambda: None)
    celery_app.record_worker_heartbeat(sender=SimpleNamespace(eventer=SimpleNamespace(hostname='query@host')))
    with database.transaction() as db:
        assert db.get(RuntimeHeartbeat, 'worker:query:host') is not None


def test_model_readiness_requires_siliconflow_key_without_probing(media_platform, monkeypatch):
    from workbench.runtime.diagnostics import snapshot
    from workbench.tests.test_model_setup import example
    database, _, ids, *_ = media_platform
    for key, value in example().items():
        if key.startswith(('WORKBENCH_CHAT_', 'WORKBENCH_EXTRACTION_', 'WORKBENCH_EMBEDDING_', 'WORKBENCH_RERANK_', 'WORKBENCH_VISION_')):
            monkeypatch.setenv(key, value)
    with database.transaction() as db:
        value = snapshot(db, ids['alice'])
    assert len(value['models']) == 5
    for state in value['models'].values():
        assert state['configured'] is False
        assert state['status'].endswith('_missing_credentials')
        assert state['probed'] == 'not_run'


def test_dispatch_delivery_names_a_queue_and_never_retries_a_model_call():
    from workbench.workers.routing import deliver
    task = Mock()
    deliver(task, 'durable-id', 'query')
    task.apply_async.assert_called_once_with(args=['durable-id'], queue='graphrag-specialized-query', retry=False)


def test_doctor_without_probes_is_read_only_and_never_reports_models_reachable(tmp_path, monkeypatch):
    from workbench import doctor
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://user:DO_NOT_PRINT@db.example:35432/app')
    monkeypatch.setenv('WORKBENCH_REDIS_URL', 'redis://cache.example:36379/0')
    monkeypatch.setenv('WORKBENCH_NEO4J_URI', 'bolt://graph.example:37687')
    monkeypatch.setattr(doctor, 'check_environment', lambda: None)
    monkeypatch.setattr(doctor, 'probe_dependencies', lambda *_: pytest.fail('no network allowed'))
    config = tmp_path / 'deploy/.env'
    config.parent.mkdir()
    config.write_text('existing secrets\n')
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*'))
    report = doctor.inspect(tmp_path, probe=False)
    assert report['dependencies']['PostgreSQL'] == {'endpoint': 'db.example:35432', 'status': 'not_probed'}
    assert report['models']['chat']['validation'] == 'configuration_only'
    assert 'DO_NOT_PRINT' not in str(report)
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*')) == before
    assert config.read_text() == 'existing secrets\n'


def test_doctor_blocks_dependency_connections_after_specialized_boundary_rejection(tmp_path, monkeypatch):
    import socket
    from workbench import doctor
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://user:DO_NOT_PRINT@old.example:5432/app')
    monkeypatch.setenv('WORKBENCH_REDIS_URL', 'redis://old.example:6379/0')
    monkeypatch.setenv('WORKBENCH_NEO4J_URI', 'bolt://old.example:7687')
    connect = Mock(return_value=MagicMock())
    monkeypatch.setattr(socket, 'create_connection', connect)
    def dependency_probe(settings):
        socket.create_connection(('old.example', 5432))
        return {'PostgreSQL': {'status': 'ready'}}
    probe = Mock(side_effect=dependency_probe)
    monkeypatch.setattr(doctor, 'probe_dependencies', probe)
    report = doctor.inspect(tmp_path, probe=True)
    probe.assert_not_called()
    connect.assert_not_called()
    assert report['checks']['environment']['status'] == 'blocked'
    assert report['checks']['environment']['reason'] == 'specialized_boundary_rejected'
    assert all(value['status'] == 'blocked_by_environment' for value in report['dependencies'].values())
    assert 'DO_NOT_PRINT' not in str(report)


def test_doctor_dependency_failure_is_specific_without_credentials(monkeypatch):
    from workbench import doctor
    from workbench.settings import Settings
    monkeypatch.setenv('WORKBENCH_NEO4J_URI', 'bolt://graph.example:37687')
    monkeypatch.setattr(doctor, 'inspect_database', lambda _: {'status': 'migration_required', 'next_step': 'migrate'})
    monkeypatch.setattr(doctor, 'probe_redis', lambda _: (_ for _ in ()).throw(ValueError('sensitive-secret')))
    monkeypatch.setattr(doctor, 'probe_graph', lambda: None)
    result = doctor.probe_dependencies(Settings(database_url='postgresql+psycopg://u:p@db.example/app'))
    assert result['PostgreSQL']['status'] == 'migration_required'
    assert result['Redis']['status'] == 'unavailable'
    assert result['Neo4j']['status'] == 'ready'
    assert 'sensitive-secret' not in str(result)


def native_settings(monkeypatch):
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://graphrag:pw@127.0.0.1:25432/graphrag')
    monkeypatch.setenv('WORKBENCH_REDIS_URL', 'redis://127.0.0.1:26379/0')
    monkeypatch.setenv('WORKBENCH_NEO4J_URI', 'bolt://127.0.0.1:27687')


def test_bootstrap_is_ordered_and_keeps_accounts_explicit(tmp_path, monkeypatch):
    from workbench import bootstrap
    native_settings(monkeypatch)
    config = tmp_path / 'deploy/.env'
    config.parent.mkdir()
    config.write_text('do-not-overwrite')
    calls = []
    bootstrap.run(tmp_path, execute=lambda command, **kw: calls.append(command))
    assert [command[2:] for command in calls] == [['native', 'start'], ['migrate'], ['checkpoints']]
    assert config.read_text() == 'do-not-overwrite'


def test_bootstrap_failure_never_advances_to_checkpoint_or_account_creation(tmp_path, monkeypatch):
    from workbench import bootstrap
    import subprocess
    native_settings(monkeypatch)
    calls = []
    def fail(command, **kwargs):
        calls.append(command[2:])
        if command[2:] == ['migrate']:
            raise subprocess.CalledProcessError(1, command)
    with pytest.raises(sc.ServiceError, match='migrate'):
        bootstrap.run(tmp_path, execute=fail)
    assert calls == [['native', 'start'], ['migrate']]


def test_bootstrap_rejects_remote_dependencies_before_starting_local_daemons(tmp_path, monkeypatch):
    from workbench import bootstrap
    native_settings(monkeypatch)
    monkeypatch.setenv('WORKBENCH_REDIS_URL', 'redis://elsewhere.example:6379/0')
    calls = []
    with pytest.raises(sc.ServiceError, match='native|Native'):
        bootstrap.run(tmp_path, execute=lambda *args, **kwargs: calls.append(args))
    assert calls == []


def test_ingestion_claim_records_only_the_startup_revision(platform, monkeypatch):
    from sqlalchemy import select
    from workbench.storage.schema import BuildStageRun
    from workbench.workers.ingest import claim
    client, database, settings, kb = platform
    item = upload(client, kb)
    monkeypatch.setenv('WORKBENCH_CONFIG_REVISION', 'a' * 64)
    assert claim(database, item['job_id'], settings)
    with database.transaction() as db:
        event = db.scalar(select(BuildStageRun).where(BuildStageRun.job_id == item['job_id'], BuildStageRun.stage == 'worker_start'))
        assert event is not None
        assert event.details == {'execution_config_revision': 'a' * 64}
        assert event.status == 'succeeded'


@pytest.mark.parametrize('task_name,worker_role,queue', [
    ('query', 'ingestion', 'graphrag-specialized-query'),
    ('ragas', 'ingestion', 'graphrag-specialized-ragas'),
    ('ingest', 'ragas', 'graphrag-specialized-ingestion'),
])
def test_old_misrouted_message_moves_to_its_queue_before_execution(monkeypatch, task_name, worker_role, queue):
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://localhost/test')
    monkeypatch.setenv('WORKBENCH_WORKER_ROLE', worker_role)
    from workbench.workers import celery_app
    task = getattr(celery_app, task_name)
    delivery = Mock()
    monkeypatch.setattr(task, 'apply_async', delivery)
    monkeypatch.setattr(celery_app, 'Database', lambda *_: pytest.fail('wrong-role worker must never claim SQL work'))
    task.run('durable-id')
    delivery.assert_called_once_with(args=['durable-id'], queue=queue, retry=False)


def test_worker_cli_disallows_overriding_queue_or_concurrency(monkeypatch):
    from workbench.workers import launch
    execute = Mock()
    monkeypatch.setattr(launch.os, 'execv', execute)
    with pytest.raises(SystemExit):
        launch.main(['ingestion', '--queues', 'graphrag-specialized-query'])
    with pytest.raises(SystemExit):
        launch.main(['ragas', '--concurrency', '50'])
    execute.assert_not_called()


def test_compose_workers_launch_separate_queues_with_bounded_capacity(monkeypatch):
    from pathlib import Path
    import yaml
    from workbench.workers import launch
    compose = yaml.safe_load((Path(__file__).resolve().parents[2] / 'deploy/compose.app.yaml').read_text())
    captured = []
    monkeypatch.setattr(launch.os, 'execv', lambda exe, command: captured.append((command, launch.os.environ['WORKBENCH_WORKER_ROLE'])))
    monkeypatch.delenv('WORKBENCH_WORKER_ROLE', raising=False)
    for service in ('worker-ingestion', 'worker-query', 'worker-ragas'):
        invocation = compose['services'][service]['command']
        assert invocation[:3] == ['python', '-m', 'workbench.workers.launch']
        launch.main(invocation[3:])
    assert [(args[args.index('--queues') + 1], args[args.index('--concurrency') + 1], role)
            for args, role in captured] == [
        ('graphrag-specialized-ingestion', '2', 'ingestion'),
        ('graphrag-specialized-query', '2', 'query'),
        ('graphrag-specialized-ragas', '1', 'ragas')]


def test_bootstrap_start_app_builds_only_after_checkpoint_setup(tmp_path, monkeypatch):
    from workbench import bootstrap
    native_settings(monkeypatch)
    calls = []
    bootstrap.run(tmp_path, start_app=True, execute=lambda command, **kw: calls.append(command[2:]))
    assert calls == [['native', 'start'], ['migrate'], ['checkpoints'], ['build'], ['start']]


@pytest.mark.parametrize('rows,expected', [
    ([None], 'migration_required'),
    ([True, [None, True, True, True]], 'checkpoint_setup_required'),
    ([True, [True, True, True, True]], 'ready'),
])
def test_doctor_database_inspection_uses_a_read_only_connection(rows, expected, monkeypatch):
    from workbench import doctor
    from workbench.settings import Settings
    import psycopg
    cursor = MagicMock()
    cursor.fetchone.side_effect = [(row,) if not isinstance(row, list) else tuple(row) for row in rows]
    cursor.fetchall.return_value = [('0b72c83d91a4',)]
    connection = MagicMock()
    connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
    connect = Mock(return_value=connection)
    monkeypatch.setattr(psycopg, 'connect', connect)
    result = doctor.inspect_database(Settings(database_url='postgresql+psycopg://u:p@fixture.invalid/app'))
    assert result['status'] == expected
    assert 'default_transaction_read_only=on' in connect.call_args.kwargs['options']
    assert all(call.args[0].startswith('SELECT ') for call in cursor.execute.call_args_list)
