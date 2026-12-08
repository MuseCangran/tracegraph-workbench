"""Synthetic process acknowledgements; never start or signal real services."""
import json
from unittest.mock import Mock

import pytest

from workbench.configuration.service import ConfigError, ConfigService


@pytest.fixture
def config(tmp_path):
    path = tmp_path / '.env'
    path.write_text('WORKBENCH_CHAT_TIMEOUT=40\nWORKBENCH_CHAT_API_KEY=private-test\n')
    return ConfigService(path, locked={})


def test_startup_snapshot_and_environment_are_exact(config, monkeypatch):
    from workbench.configuration.runtime import startup_environment
    values, revision = config.startup_snapshot()
    assert revision == config.snapshot()['base_revision']
    monkeypatch.setenv('WORKBENCH_EMBEDDING_MODEL', 'stale-inherited')
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '0')
    environment = startup_environment(config, values, revision)
    assert environment['WORKBENCH_CHAT_TIMEOUT'] == '40'
    assert 'WORKBENCH_EMBEDDING_MODEL' not in environment
    assert environment['CUDA_VISIBLE_DEVICES'] == ''
    assert environment['WORKBENCH_CONFIG_REVISION'] == revision
    with pytest.raises(ConfigError, match='版本'):
        config.startup_snapshot('0' * 64)


def test_ack_is_bound_to_live_owned_process_and_exact_revision(config, monkeypatch):
    from workbench.configuration import runtime
    from workbench import service_control
    monkeypatch.delenv('WORKBENCH_OFFLINE', raising=False)
    revision = config.snapshot()['base_revision']
    monkeypatch.setenv('WORKBENCH_CONFIG_REVISION', revision)
    environment = runtime.startup_environment(config, {}, revision)
    monkeypatch.setenv('WORKBENCH_CONFIG_EFFECTIVE_KEY', environment.get('WORKBENCH_CONFIG_EFFECTIVE_KEY', ''))
    monkeypatch.setenv('WORKBENCH_SERVICE_TOKEN', 'owned')
    record = dict(pid=42, starttime='start', boot_id='boot', cwd=str(runtime.ROOT), token='owned')
    monkeypatch.setattr(runtime.os, 'getpid', lambda: 42)
    monkeypatch.setattr(service_control, 'process_identity', lambda *args: record)
    for name in runtime.SERVICE_NAMES:
        runtime.acknowledge(name, config=config)
    snap = config.snapshot()
    assert snap['apply_status'] == 'applied'
    assert snap['effective_revision'] == revision
    assert all(s['status'] == 'applied' for s in snap['services'])
    assert 'private-test' not in json.dumps(snap)
    assert 'owned' not in json.dumps(snap)
    config.path.write_text('WORKBENCH_CHAT_TIMEOUT=41\n')
    assert config.snapshot()['apply_status'] == 'pending_reload'
    assert all(s['status'] == 'outdated' for s in config.snapshot()['services'])
    monkeypatch.setattr(service_control, 'process_identity', lambda *args: None)
    assert all(s['status'] == 'offline' for s in config.snapshot()['services'])
    assert config.snapshot()['effective_revision'] is None


def test_same_file_with_changed_deployment_override_is_not_applied(config, monkeypatch):
    from workbench.configuration import runtime
    from workbench import service_control
    monkeypatch.delenv('WORKBENCH_OFFLINE', raising=False)
    config.locked = {'WORKBENCH_CHAT_TIMEOUT': '50'}
    values, revision = config.startup_snapshot()
    environment = runtime.startup_environment(config, values, revision)
    for key in ('WORKBENCH_CONFIG_REVISION', 'WORKBENCH_CONFIG_EFFECTIVE_KEY'):
        monkeypatch.setenv(key, environment.get(key, ''))
    monkeypatch.setenv('WORKBENCH_SERVICE_TOKEN', 'owned')
    record = dict(pid=42, starttime='start', boot_id='boot', cwd=str(runtime.ROOT), token='owned')
    monkeypatch.setattr(runtime.os, 'getpid', lambda: 42)
    monkeypatch.setattr(service_control, 'process_identity', lambda *args: record)
    for name in runtime.SERVICE_NAMES:
        runtime.acknowledge(name, config=config)
    assert config.snapshot()['apply_status'] == 'applied'
    config.locked = {'WORKBENCH_CHAT_TIMEOUT': '60'}
    snapshot = config.snapshot()
    assert snapshot['persisted_revision'] == revision
    assert snapshot['apply_status'] == 'pending_reload'
    assert all(service['status'] == 'outdated' for service in snapshot['services'])


def test_partial_ack_cannot_report_effective_revision(config, monkeypatch):
    from workbench.configuration import runtime
    monkeypatch.setattr(runtime, 'service_status', lambda service, revision: [
        {'name':'API', 'status':'applied', 'effective_revision':revision},
        {'name':'Worker', 'status':'unknown', 'effective_revision':None}])
    snap = config.snapshot()
    assert snap['apply_status'] == 'partial_apply'
    assert snap['effective_revision'] is None


def test_apply_plan_is_versioned_and_never_signals(config):
    revision = config.snapshot()['base_revision']
    result = config.apply_plan(revision)
    assert result['mode'] == 'controlled_cli'
    assert result['applied'] is False
    assert revision in result['command']
    assert 'apply-config --revision' in result['command']
    with pytest.raises(ConfigError):
        config.apply_plan('0' * 64)


def test_activation_does_not_restart_if_workers_still_draining(config, monkeypatch):
    from workbench.configuration.activation import activate
    from workbench.service_control import ServiceError
    controller = Mock()
    controller.lock.return_value.__enter__ = Mock()
    controller.lock.return_value.__exit__ = Mock(return_value=False)
    controller.stop.side_effect = ServiceError('still stopping')
    revision = config.snapshot()['base_revision']
    with pytest.raises(ServiceError):
        activate(config, controller, revision, timeout=0)
    controller.start.assert_not_called()
    assert config.snapshot()['apply_status'] == 'failed_apply'
    assert config.snapshot()['last_apply']['error'] == 'drain_or_start_failed'


def test_activation_refuses_config_edit_during_drain(config):
    from contextlib import nullcontext
    from workbench.configuration.activation import activate
    controller = Mock()
    controller.lock.side_effect = nullcontext
    controller.stop.side_effect = lambda **kw: config.path.write_text('WORKBENCH_CHAT_TIMEOUT=50\n')
    revision = config.snapshot()['base_revision']
    with pytest.raises(ConfigError):
        activate(config, controller, revision, timeout=0)
    controller.start.assert_not_called()


def test_activation_checks_all_service_acks_before_success(config, monkeypatch):
    from contextlib import nullcontext
    from workbench.configuration.activation import activate
    from workbench.configuration import runtime
    controller = Mock()
    controller.lock.side_effect = nullcontext
    revision = config.snapshot()['base_revision']
    with pytest.raises(ConfigError, match='确认'):
        activate(config, controller, revision, timeout=0)
    monkeypatch.setattr(runtime, 'service_status', lambda service, rev: [
        {'name':name, 'status':'applied', 'effective_revision':rev} for name in runtime.SERVICE_NAMES])
    result = activate(config, controller, revision, timeout=0)
    assert result['effective_revision'] == revision
    assert result['apply_status'] == 'applied'
