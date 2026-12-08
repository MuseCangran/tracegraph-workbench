"""Explicit local drain/restart. Never runs from the web request process."""
import argparse
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from .runtime import ROOT, startup_environment
from .service import ConfigError, ConfigService


@contextmanager
def _environment(environment):
    before = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(environment)
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


def _record(config, revision, status, error=None):
    with config._lock():
        config._write_json('last-apply.json', {
            'revision': revision, 'status': status, 'error': error,
            'at': datetime.now(timezone.utc).isoformat(),
        })


def activate(config, controller, revision, *, timeout=30):
    values, revision = config.startup_snapshot(revision)
    environment = startup_environment(config, values, revision)
    with controller.lock():
        _record(config, revision, 'applying')
        try:
            with _environment(environment):
                # Validate dependencies before interrupting healthy application services.
                controller.preflight([])
                controller.stop(timeout=timeout)
                # An edit during the drain requires a new explicit version selection.
                config.startup_snapshot(revision)
                controller.start()
            deadline = time.monotonic() + timeout
            while True:
                snapshot = config.snapshot()
                if snapshot['persisted_revision'] != revision:
                    raise ConfigError('conflict', '重载期间配置版本已变化，请重新核对后应用', 409)
                if snapshot['effective_revision'] == revision:
                    _record(config, revision, 'applied')
                    return config.snapshot()
                if time.monotonic() >= deadline:
                    raise ConfigError('ack_missing', '服务尚未全部确认配置版本，请检查各服务日志', 409)
                time.sleep(0.2)
        except Exception as exc:
            code = exc.code if isinstance(exc, ConfigError) else 'drain_or_start_failed'
            _record(config, revision, 'failed', code)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description='Drain owned workers, reload an exact saved configuration and verify each service.')
    parser.add_argument('--revision', required=True)
    parser.add_argument('--timeout', type=int, default=30, choices=range(0, 601), metavar='0..600')
    args = parser.parse_args(argv)
    from workbench.service_control import ServiceController, ServiceError
    try:
        result = activate(ConfigService(), ServiceController(ROOT), args.revision, timeout=args.timeout)
        print('Configuration applied to all native services: ' + result['effective_revision'])
        return 0
    except (ConfigError, ServiceError, OSError):
        # Avoid reflecting a connection URL/password from dependency exceptions.
        print('Configuration not fully applied. Check settings service status and workbench.sh status/logs. '
              'Active workers may still be draining; no task was automatically cancelled.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
