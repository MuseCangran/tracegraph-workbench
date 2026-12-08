"""Manage only this checkout's native PostgreSQL, Redis and Neo4j processes.

No installation, Docker commands, global service control, or unverified signals.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import uuid

from workbench import service_control as sc

SERVICES = ('postgres', 'redis', 'neo4j')
PORTS = {'postgres': (25432,), 'redis': (26379,), 'neo4j': (27687, 27474)}
DEFAULT_PREFIX = Path.home() / 'anaconda3/envs/graphrag-ragas'


def effective_environment(root):
    from workbench.configuration.service import ConfigError, parse_env
    env = dict(os.environ)
    path = Path(root) / 'deploy/.env'
    if path.is_file():
        try:
            values = parse_env(path.read_text())
        except (ConfigError, OSError):
            raise sc.ServiceError('Cannot read deploy/.env as data-only configuration.') from None
        env.update(values)
        for key in os.environ.get('WORKBENCH_CONFIG_LOCKED_KEYS', '').split(','):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


class NativeController(sc.ServiceController):
    def __init__(self, root, env=None, prefix=None):
        super().__init__(root)
        self.directory = self.root / '.local-tmp/native-services'
        self.state_path = self.directory / 'state.json'
        self.data = self.root / 'workbench-data/native'
        self.env = effective_environment(self.root) if env is None else dict(env)
        self.prefix = Path(prefix or self.env.get('WORKBENCH_NATIVE_PREFIX') or DEFAULT_PREFIX).resolve()
        self.neo4j_home = self.root / '.local-tmp/native-tools/neo4j'

    def names(self, service):
        if service == 'all':
            return list(SERVICES)
        if service not in SERVICES:
            raise sc.ServiceError('Unknown native service.')
        return [service]

    def service_cwd(self, name):
        return self.data / name if name in ('postgres', 'redis') else self.root

    def load(self):
        if not self.state_path.exists():
            return {}
        try:
            records = json.loads(self.state_path.read_text())
            if not isinstance(records, dict) or set(records) - set(SERVICES):
                raise ValueError
            for name, item in records.items():
                if (not isinstance(item, dict)
                    or set(item) != {'pid', 'starttime', 'boot_id', 'cwd', 'token'}
                    or type(item['pid']) is not int or item['pid'] <= 1
                    or item['cwd'] != str(self.service_cwd(name))
                    or any(not isinstance(item[k], str) or not item[k]
                           for k in ('starttime', 'boot_id', 'cwd', 'token'))):
                    raise ValueError
            return records
        except (ValueError, TypeError, OSError):
            raise sc.ServiceError(f'Invalid native service state: {self.state_path}; inspect before retrying.') from None

    def status(self, service='all'):
        records = self.load()
        return {name: ('running' if self.owned(records[name]) else 'stale')
                if name in records else 'stopped' for name in self.names(service)}

    def required_tools(self, service='all'):
        tools = {'postgres': [self.prefix / 'bin/initdb', self.prefix / 'bin/postgres'],
                 'redis': [self.prefix / 'bin/redis-server'],
                 'neo4j': [self.prefix / 'bin/java', self.neo4j_home / 'bin/neo4j']}
        return [path for name in self.names(service) for path in tools[name]]

    def check_tools(self, names):
        for name in names:
            for path in self.required_tools(name):
                if not path.is_file() or not os.access(path, os.X_OK):
                    raise sc.ServiceError(f'Native tool missing: {path}; see WORKBENCH.md.')

    def child_environment(self):
        # Database credentials and model keys are not needed by daemon processes.
        env = {k: v for k, v in self.env.items()
               if not any(s in k.upper() for s in ('PASSWORD', 'SECRET', 'API_KEY', 'DATABASE_URL', 'TOKEN'))}
        java_home = self.prefix / 'lib/jvm'
        if not os.access(java_home / 'bin/java', os.X_OK):
            java_home = self.prefix
        env.update(PATH=str(self.prefix / 'bin') + os.pathsep + os.environ.get('PATH', ''),
                   JAVA_HOME=str(java_home), NEO4J_HOME=str(self.neo4j_home),
                   NEO4J_CONF=str(self.directory / 'neo4j-conf'),
                   CUDA_VISIBLE_DEVICES='', OMP_NUM_THREADS='2', OPENBLAS_NUM_THREADS='2',
                   MKL_NUM_THREADS='2', JAVA_TOOL_OPTIONS='-XX:ActiveProcessorCount=2')
        for key in ('JAVA_OPTS', 'JDK_JAVA_OPTIONS', '_JAVA_OPTIONS', 'NEO4J_AUTH', 'NEO4J_DEBUG',
                    'JAVACMD', 'CLASSPATH_PREFIX'):
            env.pop(key, None)
        return env

    def write_config(self, path, contents):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not path.exists() or path.read_text() != contents:
            temporary = path.with_suffix(path.suffix + '.tmp')
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as handle:
                handle.write(contents)
            temporary.replace(path)
        path.chmod(0o600)

    def secret_command(self, content, command):
        # Tool stderr can quote arguments; discard it rather than risk disclosure.
        descriptor, raw_path = tempfile.mkstemp(suffix='.secret', dir=self.directory)
        path = Path(raw_path)
        try:
            with os.fdopen(descriptor, 'w') as handle:
                handle.write(content)
            result = subprocess.run(command(path), cwd=self.root,
                                    env=self.child_environment(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, timeout=120)
            if result.returncode:
                raise sc.ServiceError('Native initialization failed; check tool versions and configuration. Tool output withheld to protect credentials.')
        except subprocess.TimeoutExpired:
            raise sc.ServiceError('Native initialization timed out.') from None
        finally:
            path.unlink(missing_ok=True)

    def password(self, name):
        key = 'POSTGRES_PASSWORD' if name == 'postgres' else 'NEO4J_PASSWORD'
        password = self.env.get(key, '')
        if (not password or any(c in password for c in '\r\n\x00')
            or (name == 'neo4j' and len(password) < 8)):
            raise sc.ServiceError(f'Set a valid {key} in deploy/.env before native initialization.')
        return password

    def initialize(self, service='all'):
        names = self.names(service)
        self.check_tools(names)
        self.prepare()
        for name in names:
            base = self.data / name
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
            base.chmod(0o700)
            if name == 'postgres':
                if not (base / 'PG_VERSION').is_file():
                    if any(base.iterdir()):
                        raise sc.ServiceError('Refusing to initialize nonempty/partial PostgreSQL data; inspect it manually.')
                    password = self.password(name)
                    self.secret_command(password + '\n', lambda path: [
                        str(self.prefix / 'bin/initdb'), '-D', str(base), '--username=graphrag',
                        '--encoding=UTF8', '--locale=C', '--auth-local=scram-sha-256',
                        '--auth-host=scram-sha-256', f'--pwfile={path}'])
                self.write_config(base / 'postgresql.conf',
                    "listen_addresses = '127.0.0.1'\nport = 25432\n"
                    "unix_socket_directories = ''\nmax_connections = 40\nshared_buffers = '128MB'\n"
                    "max_worker_processes = 2\nmax_parallel_workers = 2\n"
                    "max_parallel_workers_per_gather = 1\ntimezone = 'UTC'\n")
            elif name == 'redis':
                # Redis accepts quoted paths with JSON-compatible escaping.
                self.write_config(self.directory / 'redis.conf',
                    'bind 127.0.0.1\nprotected-mode yes\nport 26379\ndaemonize no\n'
                    '# Preserve the environment token used by /proc ownership checks.\n'
                    'set-proc-title no\n'
                    f'dir {json.dumps(str(base))}\n'
                    'appendonly yes\nappendfsync everysec\nmaxclients 128\n'
                    'maxmemory 256mb\nmaxmemory-policy noeviction\nlogfile ""\n')
            else:
                conf = self.directory / 'neo4j-conf'
                for subdir in ('data', 'logs', 'run', 'import', 'plugins'):
                    (base / subdir).mkdir(exist_ok=True, mode=0o700)
                self.write_config(conf / 'neo4j.conf',
                    'server.default_listen_address=127.0.0.1\n'
                    'server.default_advertised_address=127.0.0.1\n'
                    'server.bolt.enabled=true\nserver.bolt.listen_address=127.0.0.1:27687\n'
                    'server.bolt.advertised_address=127.0.0.1:27687\n'
                    'server.http.enabled=true\nserver.http.listen_address=127.0.0.1:27474\n'
                    'server.http.advertised_address=127.0.0.1:27474\nserver.https.enabled=false\n'
                    'dbms.security.auth_enabled=true\n'
                    '# Shared development hosts may exhaust the per-user inotify quota.\n'
                    '# Disable auxiliary external database-file monitoring for this instance.\n'
                    'db.filewatcher.enabled=false\n'
                    'server.memory.heap.initial_size=256m\nserver.memory.heap.max_size=512m\n'
                    'server.memory.pagecache.size=256m\nserver.jvm.additional=-XX:ActiveProcessorCount=2\n'
                    + ''.join(f'server.directories.{key}={base / value}\n'
                              for key, value in [('data', 'data'), ('logs', 'logs'), ('run', 'run'),
                                                 ('import', 'import'), ('plugins', 'plugins')]))
                for filename in ('user-logs.xml', 'server-logs.xml'):
                    original = self.neo4j_home / 'conf' / filename
                    if original.is_file() and not (conf / filename).exists():
                        self.write_config(conf / filename, original.read_text())
                # Never reset credentials once an initial auth file/system DB exists.
                if not (base / 'data/dbms/auth.ini').exists() and not (base / 'data/databases/system').exists():
                    if any((base / 'data').iterdir()):
                        raise sc.ServiceError('Refusing to initialize nonempty/partial Neo4j data; inspect it manually.')
                    password = self.password(name)
                    # Java's @file expansion happens inside the JVM launcher, so neither
                    # shell nor /proc/<pid>/cmdline receives the plaintext password.
                    args = ['-Xms64m', '-Xmx256m', '-XX:ActiveProcessorCount=2',
                            '-cp', str(self.neo4j_home / 'lib/*'), 'org.neo4j.cli.AdminTool',
                            'dbms', 'set-initial-password', '--require-password-change=false', '--', password]
                    quoted = '\n'.join('"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"' for value in args)
                    self.secret_command(quoted + '\n', lambda path: [str(self.prefix / 'bin/java'), '@' + str(path)])

    def preflight(self, needed):
        # A listener, even a healthy database, is not evidence that we own it.
        for name in needed:
            for port in PORTS[name]:
                try:
                    with socket.socket() as listener:
                        listener.bind(('127.0.0.1', port))
                except OSError:
                    raise sc.ServiceError(f'Port {port} is in use by an untracked service; no process was stopped.') from None
        self.check_tools(needed)
        try:
            descriptor = sc.open_pidfd(os.getpid())
            os.close(descriptor)
        except OSError:
            raise sc.ServiceError('Native service control requires Linux pidfd support.') from None

    def command(self, name):
        if name == 'postgres':
            return [str(self.prefix / 'bin/postgres'), '-D', str(self.data / name)]
        if name == 'redis':
            return [str(self.prefix / 'bin/redis-server'), str(self.directory / 'redis.conf')]
        return [str(self.neo4j_home / 'bin/neo4j'), 'console']

    def probe_ready(self, name):
        if name == 'postgres':
            import psycopg
            from psycopg import sql
            with psycopg.connect(host='127.0.0.1', port=25432, user='graphrag',
                                 password=self.password(name), dbname='postgres',
                                 connect_timeout=2, autocommit=True) as connection:
                if connection.execute('SELECT 1 FROM pg_database WHERE datname = %s', ('graphrag',)).fetchone() is None:
                    connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier('graphrag')))
        elif name == 'redis':
            from redis import Redis
            with Redis(host='127.0.0.1', port=26379, socket_connect_timeout=2, socket_timeout=2) as client:
                if not client.ping():
                    raise sc.ServiceError('Redis did not answer PING.')
        else:
            from neo4j import GraphDatabase
            with GraphDatabase.driver('bolt://127.0.0.1:27687', auth=('neo4j', self.password(name)),
                                      connection_timeout=2, connection_acquisition_timeout=2) as driver:
                driver.verify_connectivity()

    def wait_ready(self, name, record, timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.owned(record):
                raise sc.ServiceError(f'{name} exited during startup; inspect native logs {name}.')
            try:
                self.probe_ready(name)
                return
            except sc.ServiceError:
                raise
            except Exception:
                # Driver error strings may contain connection credentials.
                time.sleep(0.25)
        raise sc.ServiceError(f'{name} readiness timed out; check credentials and native logs {name}.')

    def start(self, service='all'):
        records = {name: item for name, item in self.load().items() if self.owned(item)}
        needed = [name for name in self.names(service) if name not in records]
        if not needed:
            return
        self.preflight(needed)
        for name in needed:
            self.initialize(name)
        created = []
        try:
            for name in needed:
                token = uuid.uuid4().hex
                env = {**self.child_environment(), sc.TOKEN_KEY: token}
                with (self.directory / f'{name}.log').open('ab') as log:
                    os.chmod(log.name, 0o600)
                    process = subprocess.Popen(self.command(name), cwd=self.service_cwd(name),
                                               env=env, stdin=subprocess.DEVNULL, stdout=log,
                                               stderr=subprocess.STDOUT, start_new_session=True)
                item = self.capture_identity(process, token)
                records[name] = item
                created.append(name)
                self.save(records)
                self.wait_ready(name, item)
        except BaseException:
            for name in reversed(created):
                self.terminate(records[name])
            self.save({name: item for name, item in records.items() if self.owned(item)})
            raise

    def stop(self, service='all', timeout=30):
        records = self.load()
        names = self.names(service)
        for name in reversed(names):
            if name in records and self.owned(records[name]):
                self.terminate(records[name])
        deadline = time.monotonic() + timeout
        while True:
            records = {name: item for name, item in records.items() if self.owned(item)}
            self.save(records)
            remaining = [name for name in names if name in records]
            if not remaining:
                return
            if time.monotonic() >= deadline:
                raise sc.ServiceError('Native services still stopping: ' + ', '.join(remaining)
                                      + '; check status/logs. No forced termination was used.')
            time.sleep(0.2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'start', 'status', 'stop', 'logs'])
    parser.add_argument('service', nargs='?', choices=[*SERVICES, 'all'], default='all')
    parser.add_argument('--lines', type=int, default=80)
    parser.add_argument('--follow', action='store_true')
    args = parser.parse_args(argv)
    if args.lines < 1:
        parser.error('--lines must be positive')
    if args.action != 'logs' and (args.follow or args.lines != 80):
        parser.error('--lines/--follow are only supported for logs')
    try:
        controller = NativeController(Path(__file__).resolve().parents[1],
                                      env={} if args.action in {'status', 'stop', 'logs'} else None)
        if args.action == 'logs':
            names = controller.names(args.service)
            if args.follow:
                return subprocess.call(['tail', '-n', str(args.lines), '-F',
                                        *(str(controller.directory / f'{name}.log') for name in names)])
            for name in names:
                print(f'[{name}]\n{controller.log_tail(name, args.lines)}', end='')
            return 0
        with controller.lock():
            if args.action == 'init':
                controller.initialize(args.service)
            elif args.action == 'start':
                controller.start(args.service)
            elif args.action == 'stop':
                controller.stop(args.service)
            for name, value in controller.status(args.service).items():
                print(f'{name}: {value}')
            print(f'Native logs: {controller.directory}')
        return 0
    except (sc.ServiceError, OSError) as exc:
        print(f'workbench native: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
