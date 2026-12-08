"""Offline native lifecycle tests: synthetic tools/identities, no database servers."""
from pathlib import Path
import socket
from unittest.mock import Mock

import pytest

from workbench import native_control as nc
from workbench import service_control as sc


@pytest.fixture
def controller(tmp_path):
    env = {'POSTGRES_PASSWORD': 'pg-unit-secret', 'NEO4J_PASSWORD': 'neo-unit-secret'}
    return nc.NativeController(tmp_path, env=env, prefix=tmp_path / 'tools')


def fake_tools(controller, monkeypatch):
    for path in controller.required_tools('all'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\n')
        path.chmod(0o700)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if str(args[0]).endswith('initdb'):
            password_file = Path(next(a.split('=', 1)[1] for a in args if a.startswith('--pwfile=')))
            assert password_file.read_text().strip() == 'pg-unit-secret'
            assert password_file.stat().st_mode & 0o777 == 0o600
            (controller.data / 'postgres' / 'PG_VERSION').write_text('17\n')
        else:
            argfile = Path(args[1][1:])
            assert argfile.stat().st_mode & 0o777 == 0o600
            assert 'neo-unit-secret' in argfile.read_text()
            auth = controller.data / 'neo4j/data/dbms/auth.ini'
            auth.parent.mkdir(parents=True, exist_ok=True)
            auth.write_text('hashed-auth')
        return Mock(returncode=0)
    monkeypatch.setattr(nc.subprocess, 'run', run)
    return calls


def record(controller, name, pid=42):
    return dict(pid=pid, starttime='123', boot_id='boot', cwd=str(controller.service_cwd(name)), token=name)


def test_init_is_idempotent_and_never_exposes_password_arguments(controller, monkeypatch):
    calls = fake_tools(controller, monkeypatch)
    controller.initialize()
    assert len(calls) == 2
    assert all('unit-secret' not in arg for call in calls for arg in call)
    assert not list(controller.directory.glob('*.secret'))
    auth = controller.data / 'neo4j/data/dbms/auth.ini'
    original = auth.read_bytes()
    controller.env['NEO4J_PASSWORD'] = 'new-password-ignored'
    controller.env['POSTGRES_PASSWORD'] = 'new-password-ignored'
    controller.initialize()
    assert len(calls) == 2
    assert auth.read_bytes() == original


def test_init_rejects_partial_existing_postgres_without_overwriting(controller, monkeypatch):
    calls = fake_tools(controller, monkeypatch)
    data = controller.data / 'postgres'
    data.mkdir(parents=True)
    (data / 'precious').write_text('keep')
    with pytest.raises(sc.ServiceError, match='nonempty|partial'):
        controller.initialize('postgres')
    assert not calls
    assert (data / 'precious').read_text() == 'keep'


def test_configs_bind_loopback_and_keep_data_outside_tool_installation(controller, monkeypatch):
    fake_tools(controller, monkeypatch)
    controller.initialize()
    pg = (controller.data / 'postgres/postgresql.conf').read_text()
    assert "listen_addresses = '127.0.0.1'" in pg
    assert 'port = 25432' in pg
    redis = (controller.directory / 'redis.conf').read_text()
    assert 'bind 127.0.0.1' in redis
    assert 'appendonly yes' in redis
    neo = (controller.directory / 'neo4j-conf/neo4j.conf').read_text()
    assert 'server.default_listen_address=127.0.0.1' in neo
    assert 'server.bolt.listen_address=127.0.0.1:27687' in neo
    assert f'server.directories.data={controller.data}/neo4j/data' in neo
    assert 'dbms.security.auth_enabled=true' in neo
    assert not any('unit-secret' in p.read_text() for p in controller.directory.rglob('*.conf'))


def test_collision_refuses_to_spawn_or_initialize(controller, monkeypatch):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        monkeypatch.setitem(nc.PORTS, 'redis', (listener.getsockname()[1],))
        spawn = Mock(side_effect=AssertionError('must not spawn'))
        monkeypatch.setattr(nc.subprocess, 'Popen', spawn)
        with pytest.raises(sc.ServiceError, match='in use'):
            controller.start('redis')
    assert not controller.data.exists()


def test_native_state_is_separate_and_rejects_wrong_service_cwd(controller):
    item = record(controller, 'postgres')
    controller.save({'postgres': item})
    assert controller.load() == {'postgres': item}
    assert controller.directory.name == 'native-services'
    item['cwd'] = '/elsewhere'
    controller.save({'postgres': item})
    with pytest.raises(sc.ServiceError, match='state'):
        controller.load()


@pytest.mark.parametrize('field,value', [('starttime', 'reused'), ('boot_id', 'other'), ('token', 'other'), ('cwd', '/foreign')])
def test_stop_does_not_signal_foreign_or_reused_pid(controller, monkeypatch, field, value):
    item = record(controller, 'redis')
    controller.save({'redis': item})
    monkeypatch.setattr(sc, 'process_identity', lambda *args: {**item, field: value})
    monkeypatch.setattr(sc, 'send_term', Mock(side_effect=AssertionError('foreign signal')))
    controller.stop(timeout=0)
    assert controller.load() == {}


def test_start_is_idempotent_for_owned_service(controller, monkeypatch):
    item = record(controller, 'postgres')
    controller.save({'postgres': item})
    monkeypatch.setattr(sc, 'process_identity', lambda *args: item)
    monkeypatch.setattr(nc.subprocess, 'Popen', Mock(side_effect=AssertionError('duplicate spawn')))
    controller.start('postgres')
    assert controller.load() == {'postgres': item}


def test_partial_start_rolls_back_only_newly_owned_processes(controller, monkeypatch):
    existing = record(controller, 'redis')
    new = record(controller, 'postgres', 50)
    controller.save({'redis': existing})
    monkeypatch.setattr(sc, 'process_identity', lambda pid, token: existing if pid == 42 else new)
    monkeypatch.setattr(controller, 'preflight', lambda needed: None)
    monkeypatch.setattr(controller, 'initialize', lambda service='all': None)
    monkeypatch.setattr(nc.subprocess, 'Popen', lambda *a, **k: Mock(pid=50))
    monkeypatch.setattr(controller, 'capture_identity', lambda process, token: new)
    monkeypatch.setattr(controller, 'wait_ready', Mock(side_effect=sc.ServiceError('not ready')))
    stopped = []
    monkeypatch.setattr(controller, 'terminate', lambda item: stopped.append(item['pid']))
    with pytest.raises(sc.ServiceError, match='not ready'):
        controller.start()
    assert stopped == [50]
    assert controller.load()['redis'] == existing


def test_configuration_failure_cleans_secret_file_without_printing_tool_output(controller, monkeypatch):
    fake_tools(controller, monkeypatch)
    monkeypatch.setattr(nc.subprocess, 'run', lambda *a, **kw: Mock(returncode=1, stdout='pg-unit-secret'))
    with pytest.raises(sc.ServiceError) as error:
        controller.initialize('postgres')
    assert 'unit-secret' not in str(error.value)
    assert not list(controller.directory.glob('*.secret'))


def test_init_refuses_nonempty_neo4j_data_without_initialization_marker(controller, monkeypatch):
    calls = fake_tools(controller, monkeypatch)
    partial = controller.data / 'neo4j/data'
    partial.mkdir(parents=True)
    (partial / 'precious').write_text('keep')
    with pytest.raises(sc.ServiceError, match='nonempty|partial'):
        controller.initialize('neo4j')
    assert not calls
    assert (partial / 'precious').read_text() == 'keep'


def test_readonly_cli_does_not_parse_broken_credentials(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(nc, '__file__', str(tmp_path / 'workbench/native_control.py'))
    monkeypatch.setattr(nc, 'effective_environment', Mock(side_effect=AssertionError('status must not parse credentials')))
    monkeypatch.setattr(nc.NativeController, 'load', lambda self: {})
    assert nc.main(['status', 'redis']) == 0
    assert 'redis: stopped' in capsys.readouterr().out


def test_child_daemons_do_not_receive_database_or_model_credentials(controller):
    controller.env.update(WORKBENCH_CHAT_API_KEY='model-secret', WORKBENCH_DATABASE_URL='postgres-secret',
                          JAVACMD='/foreign/java')
    child = controller.child_environment()
    assert 'NEO4J_PASSWORD' not in child
    assert 'POSTGRES_PASSWORD' not in child
    assert 'WORKBENCH_CHAT_API_KEY' not in child
    assert 'WORKBENCH_DATABASE_URL' not in child
    assert 'JAVACMD' not in child
    assert child['CUDA_VISIBLE_DEVICES'] == ''


def test_child_java_home_uses_conda_jvm_layout_when_installed(controller):
    java = controller.prefix / 'lib/jvm/bin/java'
    java.parent.mkdir(parents=True)
    java.write_text('#!/bin/sh\n')
    java.chmod(0o700)
    child = controller.child_environment()
    assert child['JAVA_HOME'] == str(controller.prefix / 'lib/jvm')


def test_child_java_home_supports_flat_prefix_layout(controller):
    assert controller.child_environment()['JAVA_HOME'] == str(controller.prefix)


def test_native_neo4j_does_not_require_shared_host_inotify_capacity(controller, monkeypatch):
    fake_tools(controller, monkeypatch)
    controller.initialize('neo4j')
    config = (controller.directory / 'neo4j-conf/neo4j.conf').read_text()
    settings = dict(line.split('=', 1) for line in config.splitlines()
                    if line.strip() and not line.startswith('#'))
    assert settings['db.filewatcher.enabled'] == 'false'


def test_neo4j_restart_preserves_existing_system_database(controller, monkeypatch):
    calls = fake_tools(controller, monkeypatch)
    system = controller.data / 'neo4j/data/databases/system'
    system.mkdir(parents=True)
    (system / 'precious').write_text('keep')
    controller.initialize('neo4j')
    assert not calls
    assert (system / 'precious').read_text() == 'keep'


def test_redis_keeps_original_process_title_for_ownership_token(controller, monkeypatch):
    fake_tools(controller, monkeypatch)
    controller.initialize('redis')
    config = (controller.directory / 'redis.conf').read_text()
    settings = dict(line.split(None, 1) for line in config.splitlines()
                    if line.strip() and not line.startswith('#'))
    assert settings['set-proc-title'] == 'no'
