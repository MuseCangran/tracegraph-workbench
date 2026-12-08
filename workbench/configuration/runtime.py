"""Native process acknowledgements for an immutable startup file revision.

No secrets are written to acknowledgements. A live PID is insufficient: boot,
start time, checkout and the launcher's random ownership token must all match.
"""
import os
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .service import ConfigService

ROOT = Path(__file__).resolve().parents[2]
SERVICE_NAMES = {
    'api': 'API', 'worker-ingestion': '入库 Worker', 'worker-query': '问答 Worker',
    'worker-ragas': '评测 Worker', 'dispatch': '调度器',
}


def current_revision():
    value = os.environ.get('WORKBENCH_CONFIG_REVISION', '')
    return value if re.fullmatch('[a-f0-9]{64}', value) else None


def startup_environment(config, values, revision):
    environment = dict(os.environ)
    # Removed fields must return to defaults instead of inheriting an older run.
    for key in config._fields:
        environment.pop(key, None)
    environment.update(values)
    environment.update(config.locked)
    # Deployment policy cannot be changed by a dotenv entry.
    environment.pop('WORKBENCH_CONFIG_LOCKED_KEYS', None)
    if 'WORKBENCH_CONFIG_LOCKED_KEYS' in os.environ:
        environment['WORKBENCH_CONFIG_LOCKED_KEYS'] = os.environ['WORKBENCH_CONFIG_LOCKED_KEYS']
    environment.update(WORKBENCH_CONFIG_LOADED='1', WORKBENCH_CONFIG_REVISION=revision,
                       CUDA_VISIBLE_DEVICES='')
    with config._lock():
        environment['WORKBENCH_CONFIG_EFFECTIVE_KEY'] = effective_key(config, revision)
    return environment


def effective_key(config, revision):
    """Caller holds config lock. Include declared overrides without exposing secrets."""
    payload = json.dumps({'file_revision': revision, 'overrides': config.locked}, sort_keys=True)
    return config._revision(payload, config._state())


def acknowledge(service=None, *, config=None):
    """Called only after service initialization; unowned/manual runs stay unknown."""
    if os.environ.get('WORKBENCH_OFFLINE') == '1':
        return False
    service = service or os.environ.get('WORKBENCH_SERVICE_NAME')
    revision = os.environ.get('WORKBENCH_CONFIG_REVISION', '')
    effective = os.environ.get('WORKBENCH_CONFIG_EFFECTIVE_KEY', '')
    token = os.environ.get('WORKBENCH_SERVICE_TOKEN', '')
    if (service not in SERVICE_NAMES or not re.fullmatch('[a-f0-9]{64}', revision)
            or not re.fullmatch('[a-f0-9]{64}', effective) or not token):
        return False
    from workbench.service_control import process_identity
    identity = process_identity(os.getpid(), token)
    if not identity or identity['cwd'] != str(ROOT):
        return False
    config = config or ConfigService()
    try:
        with config._lock():
            config._write_json(f'runtime-{service}.json', {
                'identity': identity, 'revision': revision, 'effective_key': effective,
                'loaded_at': datetime.now(timezone.utc).isoformat(),
            })
        return True
    except (OSError, ValueError):
        # A read-only/container deployment cannot acknowledge this native path.
        # Application startup remains possible but the UI never claims applied.
        return False


def service_status(config, revision):
    from workbench.service_control import process_identity
    result = []
    expected_key = effective_key(config, revision)
    for key, label in SERVICE_NAMES.items():
        item = {'name': label, 'service': key, 'status': 'unknown', 'effective_revision': None}
        try:
            record = config._json(f'runtime-{key}.json', None)
            if record:
                identity = record['identity']
                if (identity['cwd'] != str(ROOT) or
                        process_identity(identity['pid'], identity['token']) != identity):
                    item['status'] = 'offline'
                else:
                    matches = record['revision'] == revision and record.get('effective_key') == expected_key
                    item.update(status='applied' if matches else 'outdated',
                                effective_revision=record['revision'], loaded_at=record['loaded_at'])
        except (OSError, ValueError, TypeError, KeyError):
            item['status'] = 'unknown'
        result.append(item)
    return result


def application_status(config, revision):
    services = service_status(config, revision)
    applied = sum(item['status'] == 'applied' for item in services)
    status = 'applied' if services and applied == len(services) else 'partial_apply' if applied else 'pending_reload'
    try:
        last = config._json('last-apply.json', None)
    except (OSError, ValueError):
        last = None
    if status != 'applied' and last and last.get('revision') == revision and last.get('status') == 'failed':
        status = 'failed_apply'
    return {'services': services, 'apply_status': status,
            'effective_revision': revision if status == 'applied' else None,
            'last_apply': last,
            'reload_command': f'bash scripts/workbench.sh apply-config --revision {revision}'}
