"""Read-only installation and runtime checks. Never call a model or initialize data."""
import argparse
import importlib.util
import json
import os
from pathlib import Path

from workbench.service_control import ServiceController, ServiceError, check_environment
from workbench.runtime.dependencies import endpoints
from workbench.settings import Settings


def inspect_database(settings):
    import psycopg
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from workbench.agent.checkpoints import schema_name

    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / 'alembic.ini'))
    config.set_main_option('script_location', str(root / 'migrations'))
    head = ScriptDirectory.from_config(config).get_current_head()
    url = settings.database_url.replace('postgresql+psycopg://', 'postgresql://', 1)
    # Even accidental future write statements fail inside this diagnostic connection.
    with psycopg.connect(url, connect_timeout=2,
                        options='-cdefault_transaction_read_only=on -cstatement_timeout=2000') as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT to_regclass('alembic_version')")
            if cursor.fetchone()[0] is None:
                return {'status': 'migration_required', 'next_step': 'bash scripts/workbench.sh migrate'}
            cursor.execute('SELECT version_num FROM alembic_version')
            versions = {row[0] for row in cursor.fetchall()}
            if versions != {head}:
                return {'status': 'migration_required', 'next_step': 'bash scripts/workbench.sh migrate'}
            cursor.execute('SELECT to_regclass(%s), to_regclass(%s), to_regclass(%s), to_regclass(%s)',
                           tuple(f'{schema_name()}.{table}' for table in
                                 ('checkpoint_migrations', 'checkpoints', 'checkpoint_blobs', 'checkpoint_writes')))
            if not all(cursor.fetchone()):
                return {'status': 'checkpoint_setup_required', 'next_step': 'bash scripts/workbench.sh checkpoints'}
    return {'status': 'ready'}


def probe_redis(settings):
    from redis import Redis
    with Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2) as client:
        if not client.ping():
            raise ValueError('redis_ping_failed')


def probe_graph():
    from neo4j import GraphDatabase
    with GraphDatabase.driver(os.environ['WORKBENCH_NEO4J_URI'],
            auth=(os.getenv('WORKBENCH_NEO4J_USER', 'neo4j'), os.getenv('NEO4J_PASSWORD', '')),
            connection_timeout=2, connection_acquisition_timeout=2) as driver:
        driver.verify_connectivity()


def probe_dependencies(settings):
    result = {}
    for name, operation in [('PostgreSQL', lambda: inspect_database(settings)),
                            ('Redis', lambda: probe_redis(settings)), ('Neo4j', probe_graph)]:
        try:
            value = operation()
            result[name] = value or {'status': 'ready'}
        except Exception:
            # Driver exceptions may include complete URLs or passwords.
            result[name] = {'status': 'unavailable',
                'next_step': 'Check the configured endpoint, credentials and dependency logs; then rerun doctor.'}
    return result


def inspect(root, probe=True):
    root = Path(root)
    checks = {}
    environment_allowed = True
    try:
        check_environment()
        checks['environment'] = {'status': 'ready'}
    except (ServiceError, ValueError):
        environment_allowed = False
        checks['environment'] = {'status': 'blocked', 'reason': 'specialized_boundary_rejected',
            'next_step': 'Use this specialized checkout\'s isolated localhost endpoints and project data paths; check docs/project/development-setup.md. No dependency probes were attempted.'}
    missing = [name for name in ('uvicorn', 'celery', 'sqlalchemy', 'psycopg', 'redis', 'neo4j', 'langgraph')
               if importlib.util.find_spec(name) is None]
    checks['python_dependencies'] = {'status': 'missing' if missing else 'ready', 'missing': missing}
    checks['frontend'] = {'status': 'ready' if (root / 'web/dist/client/index.html').is_file() else 'missing',
                          'next_step': 'bash scripts/workbench.sh build'}
    try:
        checks['processes'] = ServiceController(root).status()
    except ServiceError:
        checks['processes'] = {'status': 'invalid_state', 'next_step': 'Inspect .local-tmp/workbench-services/state.json; do not delete ownership records for live processes.'}
    from workbench.native_control import NativeController
    native = NativeController(root, env=dict(os.environ))
    missing_tools = [str(path) for path in native.required_tools() if not os.access(path, os.X_OK)]
    checks['native_tools'] = {'status': 'missing' if missing_tools else 'ready', 'missing': missing_tools,
                              'next_step': 'Follow WORKBENCH.md native tool installation; doctor does not install software.'}
    dependencies = {}
    try:
        settings = Settings.from_env()
        addresses = endpoints(settings)
        checks['settings'] = {'status': 'ready'}
        dependencies = {name: {'endpoint': f'{host}:{port}', 'status': 'not_probed'}
                        for name, (host, port) in addresses.items()}
        if not environment_allowed:
            for value in dependencies.values():
                value.update(status='blocked_by_environment', reason='specialized_boundary_rejected')
        elif probe:
            for name, value in probe_dependencies(settings).items():
                dependencies[name].update(value)
    except ValueError:
        checks['settings'] = {'status': 'invalid', 'next_step': 'Set WORKBENCH_DATABASE_URL, WORKBENCH_REDIS_URL and WORKBENCH_NEO4J_URI in deploy/.env; validate format and credentials.'}
    from workbench.models.providers import ModelError, ProviderConfig
    models = {}
    for kind in ('chat', 'extraction', 'embedding', 'rerank', 'vision'):
        status = 'configured_unverified'
        try:
            ProviderConfig.from_env(kind).validate_ready()
            configured = True
        except ModelError as exc:
            configured = False
            status = exc.code
        models[kind] = {'configured': configured, 'status': status, 'validation': 'configuration_only', 'probe': 'not_run'}
    return {'checks': checks, 'dependencies': dependencies, 'models': models,
            'real_model_validation': 'not_run_by_doctor',
            'account_creation': 'Explicit separate command: bash scripts/workbench.sh manage create-user --email <email>'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-probes', action='store_true', help='Inspect configuration/files only; do not connect to dependencies.')
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        from workbench.native_control import effective_environment
        os.environ.update(effective_environment(root))
        result = inspect(root, probe=not args.no_probes)
    except ServiceError:
        result = {'checks': {'settings': {'status': 'invalid', 'next_step': 'Repair deploy/.env data-only syntax. No files were changed.'}}}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    checks = result['checks']
    failed = any(value.get('status') in {'missing', 'invalid', 'invalid_state', 'blocked'} for value in checks.values())
    failed |= any(value['status'] not in {'ready', 'not_probed'} for value in result.get('dependencies', {}).values())
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
