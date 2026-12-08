"""Launcher tests use synthetic process identities; never launch or signal services."""
from unittest.mock import Mock

import pytest

from workbench import service_control as sc


def identity(root, pid=42, token='owned'):
    return dict(pid=pid, starttime='123', boot_id='boot', cwd=str(root), token=token)


@pytest.fixture
def controller(tmp_path, monkeypatch):
    result = sc.ServiceController(tmp_path)
    monkeypatch.setattr(sc, 'process_identity', lambda pid, token: identity(tmp_path, pid, token))
    return result


def test_status_does_not_adopt_untracked_process(controller):
    assert controller.status() == {'api': 'stopped', 'worker-ingestion': 'stopped',
                                   'worker-query': 'stopped', 'worker-ragas': 'stopped', 'dispatch': 'stopped'}


@pytest.mark.parametrize('field,value', [('starttime', 'reused'), ('boot_id', 'reboot'), ('cwd', '/elsewhere'), ('token', 'other')])
def test_stop_never_signals_reused_or_foreign_pid(controller, monkeypatch, field, value):
    controller.save({'api': identity(controller.root)})
    changed = {**identity(controller.root), field: value}
    monkeypatch.setattr(sc, 'process_identity', lambda *args: changed)
    send = Mock()
    monkeypatch.setattr(sc, 'send_term', send)
    controller.stop(timeout=0)
    send.assert_not_called()
    assert controller.load() == {}


def test_signal_rechecks_identity_after_opening_pidfd(controller, monkeypatch):
    record = identity(controller.root)
    monkeypatch.setattr(sc, 'open_pidfd', lambda pid: 999)
    close = Mock()
    monkeypatch.setattr(sc.os, 'close', close)
    monkeypatch.setattr(sc, 'process_identity', lambda *args: {**record, 'starttime': 'changed'})
    send = Mock()
    monkeypatch.setattr(sc, 'send_term', send)
    assert controller.terminate(record) is False
    send.assert_not_called()
    close.assert_called_once_with(999)


def test_stop_sends_only_term_and_keeps_busy_worker(controller, monkeypatch):
    record = identity(controller.root)
    controller.save({'worker': record})
    monkeypatch.setattr(sc, 'open_pidfd', lambda pid: 999)
    monkeypatch.setattr(sc.os, 'close', Mock())
    send = Mock()
    monkeypatch.setattr(sc, 'send_term', send)
    with pytest.raises(sc.ServiceError, match='still stopping'):
        controller.stop(timeout=0)
    send.assert_called_once_with(999)
    assert controller.load() == {'worker': record}


def test_corrupt_state_is_not_overwritten(controller):
    controller.directory.mkdir(parents=True)
    controller.state_path.write_text('{broken')
    with pytest.raises(sc.ServiceError, match='state'):
        controller.load()
    assert controller.state_path.read_text() == '{broken'


def test_start_requires_built_frontend_before_any_spawn(controller, monkeypatch):
    monkeypatch.setattr(sc, 'check_environment', Mock())
    spawn = Mock()
    monkeypatch.setattr(sc.subprocess, 'Popen', spawn)
    with pytest.raises(sc.ServiceError, match='workbench.sh build'):
        controller.start()
    spawn.assert_not_called()


def test_start_idempotent_and_retains_owned_processes(controller, monkeypatch):
    records = {name: identity(controller.root, 42 + n) for n, name in enumerate(sc.SERVICES)}
    controller.save(records)
    monkeypatch.setattr(controller, 'preflight', Mock())
    monkeypatch.setattr(controller, 'wait_ready', Mock())
    spawn = Mock()
    monkeypatch.setattr(sc.subprocess, 'Popen', spawn)
    controller.start()
    spawn.assert_not_called()
    assert controller.load() == records


def test_start_rolls_back_only_new_services_on_failure(controller, monkeypatch):
    record = identity(controller.root)
    controller.save({'worker-query': record})
    monkeypatch.setattr(controller, 'preflight', Mock())
    monkeypatch.setattr(sc.subprocess, 'Popen', Mock(return_value=Mock(pid=50)))
    monkeypatch.setattr(controller, 'wait_ready', Mock(side_effect=sc.ServiceError('not ready')))
    stopped = []
    def terminate(item):
        stopped.append(item['pid'])
        return True
    monkeypatch.setattr(controller, 'terminate', terminate)
    with pytest.raises(sc.ServiceError, match='not ready'):
        controller.start()
    assert 42 not in stopped
    assert len(stopped) == 4
    assert controller.load()['worker-query'] == record


def test_log_tail_is_bounded(controller):
    controller.directory.mkdir(parents=True)
    (controller.directory / 'api.log').write_text('one\ntwo\nthree\n')
    assert controller.log_tail('api', 2) == 'two\nthree\n'


def test_state_permissions(controller):
    controller.save({'api': identity(controller.root)})
    assert controller.state_path.stat().st_mode & 0o777 == 0o600
    assert controller.directory.stat().st_mode & 0o777 == 0o700


def test_process_identity_parses_kernel_start_and_checks_token(tmp_path, monkeypatch):
    proc = tmp_path / '77'
    proc.mkdir()
    # /proc stat's comm can itself contain closing parentheses.
    (proc / 'stat').write_text('77 (a ) command) S ' + ' '.join(['0'] * 18 + ['456']))
    (proc / 'environ').write_bytes(b'OTHER=value\0WORKBENCH_SERVICE_TOKEN=secret\0')
    (proc / 'cwd').symlink_to(tmp_path, target_is_directory=True)
    boot = tmp_path / 'sys/kernel/random'
    boot.mkdir(parents=True)
    (boot / 'boot_id').write_text('boot-1\n')
    monkeypatch.setattr(sc, 'PROC_ROOT', tmp_path)
    assert sc.process_identity(77, 'secret') == dict(pid=77, starttime='456', boot_id='boot-1', cwd=str(tmp_path), token='secret')
    assert sc.process_identity(77, 'wrong') is None
    (proc / 'stat').write_text('77 (dead) Z ' + ' '.join(['0'] * 18 + ['456']))
    assert sc.process_identity(77, 'secret') is None


def test_preflight_refuses_occupied_api_port(controller, monkeypatch):
    frontend = controller.root / 'web/dist/client'
    frontend.mkdir(parents=True)
    (frontend / 'index.html').write_text('built')
    monkeypatch.setattr(sc, 'check_environment', Mock())
    monkeypatch.setattr(sc, 'open_pidfd', lambda pid: 999)
    monkeypatch.setattr(sc.os, 'close', Mock())
    monkeypatch.setattr(sc.importlib.util, 'find_spec', Mock(return_value=True))
    monkeypatch.setenv('WORKBENCH_DATABASE_URL', 'postgresql+psycopg://localhost:25432/test')
    monkeypatch.setenv('WORKBENCH_NEO4J_URI', 'bolt://localhost:27687')
    from unittest.mock import MagicMock
    monkeypatch.setattr(sc.socket, 'create_connection', Mock(return_value=MagicMock()))
    listener = MagicMock()
    listener.__enter__.return_value.bind.side_effect = OSError('busy')
    monkeypatch.setattr(sc.socket, 'socket', Mock(return_value=listener))
    with pytest.raises(sc.ServiceError, match='untracked'):
        controller.preflight(['api'])


def test_readiness_reports_dead_service_without_http(controller, monkeypatch):
    monkeypatch.setattr(sc, 'process_identity', lambda *args: None)
    request = Mock()
    monkeypatch.setattr(sc, 'urlopen', request)
    with pytest.raises(sc.ServiceError, match='worker exited'):
        controller.wait_ready({'worker': identity(controller.root)})
    request.assert_not_called()


def test_spawn_identity_retries_transient_proc_reads(controller, monkeypatch):
    record = identity(controller.root, 99)
    read = Mock(side_effect=[None, record])
    monkeypatch.setattr(sc, 'process_identity', read)
    monkeypatch.setattr(sc.time, 'sleep', Mock())
    process = Mock(pid=99)
    process.poll.return_value = None
    assert controller.capture_identity(process, 'owned') == record
    assert read.call_count == 2


def test_spawn_identity_fails_when_child_exited(controller, monkeypatch):
    monkeypatch.setattr(sc, 'process_identity', lambda *args: None)
    process = Mock(pid=99)
    process.poll.return_value = 1
    with pytest.raises(sc.ServiceError, match='exited'):
        controller.capture_identity(process, 'owned')
