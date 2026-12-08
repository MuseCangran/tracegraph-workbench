"""Linux background service lifecycle; durable tasks are never cancelled here."""

import argparse
from collections import deque
from contextlib import contextmanager
import fcntl
import ctypes
import platform
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import uuid
from urllib.error import URLError
from urllib.request import urlopen

SERVICES = {'api': 'serve', 'worker-ingestion': 'worker-ingestion',
            'worker-query': 'worker-query', 'worker-ragas': 'worker-ragas', 'dispatch': 'dispatch'}
LEGACY_SERVICES = {'worker'}
URL = 'http://127.0.0.1:8020'
TOKEN_KEY = 'WORKBENCH_SERVICE_TOKEN'
PROC_ROOT = Path('/proc')


class ServiceError(RuntimeError):
    pass


def _pidfd_syscall(number, *args):
    # Some supported Conda Python builds omit the Python pidfd wrappers.
    if platform.system() != 'Linux' or platform.machine() not in {'x86_64', 'aarch64'}:
        raise ServiceError('The launcher requires Linux pidfd support (x86_64/aarch64).')
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(ctypes.c_long(number), *args)
    if result == -1:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return result


def open_pidfd(pid):
    if hasattr(os, 'pidfd_open'):
        return os.pidfd_open(pid)
    return _pidfd_syscall(434, ctypes.c_int(pid), ctypes.c_uint(0))


def send_term(descriptor):
    if hasattr(signal, 'pidfd_send_signal'):
        return signal.pidfd_send_signal(descriptor, signal.SIGTERM)
    return _pidfd_syscall(424, ctypes.c_int(descriptor), ctypes.c_int(signal.SIGTERM),
                          ctypes.c_void_p(), ctypes.c_uint(0))


def process_identity(pid, token):
    """A PID alone is not ownership: bind it to boot, start, directory and token."""
    try:
        proc = PROC_ROOT / str(pid)
        fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        marker = f'{TOKEN_KEY}={token}'.encode()
        if marker not in (proc / 'environ').read_bytes().split(b'\0'):
            return None
        return dict(pid=pid, starttime=fields[19],
                    boot_id=(PROC_ROOT / 'sys/kernel/random/boot_id').read_text().strip(),
                    cwd=str((proc / 'cwd').resolve(strict=True)), token=token)
    except (OSError, ValueError, IndexError):
        return None


def check_environment():
    from scripts.check_specialized_environment import main
    try:
        main()
    except SystemExit as exc:
        raise ServiceError(str(exc)) from None


class ServiceController:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.directory = self.root / '.local-tmp' / 'workbench-services'
        self.state_path = self.directory / 'state.json'

    def prepare(self):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)

    @contextmanager
    def lock(self):
        self.prepare()
        with (self.directory / 'control.lock').open('a') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def load(self):
        if not self.state_path.exists():
            return {}
        try:
            state = json.loads(self.state_path.read_text())
            if not isinstance(state, dict) or set(state) - (set(SERVICES) | LEGACY_SERVICES):
                raise ValueError
            for record in state.values():
                if (not isinstance(record, dict)
                    or set(record) != {'pid', 'starttime', 'boot_id', 'cwd', 'token'}
                    or type(record['pid']) is not int or record['pid'] <= 1
                    or record['cwd'] != str(self.root)
                    or any(not isinstance(record[key], str) or not record[key]
                           for key in ('starttime', 'boot_id', 'cwd', 'token'))):
                    raise ValueError
            return state
        except (OSError, ValueError, TypeError):
            raise ServiceError(f'Invalid service state: {self.state_path}; inspect it before retrying.') from None

    def save(self, records):
        self.prepare()
        temporary = self.state_path.with_suffix('.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump(records, handle)
        temporary.chmod(0o600)
        temporary.replace(self.state_path)

    def owned(self, record):
        return process_identity(record['pid'], record['token']) == record

    def status(self):
        records = self.load()
        return {name: ('running' if self.owned(records[name]) else 'stale')
                if name in records else 'stopped' for name in [*SERVICES, *(name for name in LEGACY_SERVICES if name in records)]}

    def terminate(self, record):
        # pidfd prevents PID reuse between ownership verification and signalling.
        try:
            descriptor = open_pidfd(record['pid'])
        except ProcessLookupError:
            return False
        try:
            if not self.owned(record):
                return False
            send_term(descriptor)
            return True
        except ProcessLookupError:
            return False
        finally:
            os.close(descriptor)

    def stop(self, timeout=15):
        records = self.load()
        for name in ('dispatch', 'worker-ragas', 'worker-query', 'worker-ingestion', 'worker', 'api'):
            if name in records and self.owned(records[name]):
                self.terminate(records[name])
        deadline = time.monotonic() + timeout
        while True:
            remaining = {name: record for name, record in records.items() if self.owned(record)}
            self.save(remaining)
            if not remaining:
                return
            if time.monotonic() >= deadline:
                raise ServiceError('Services still stopping: ' + ', '.join(remaining)
                                   + '. Worker shutdown waits for active work; check status/logs later. No tasks were cancelled.')
            time.sleep(0.2)

    def preflight(self, needed):
        check_environment()
        if not (self.root / 'web/dist/client/index.html').is_file():
            raise ServiceError('Frontend build missing. Run: bash scripts/workbench.sh build')
        try:
            descriptor = open_pidfd(os.getpid())
            os.close(descriptor)
        except OSError:
            raise ServiceError('The service launcher requires Linux kernel pidfd support.') from None
        missing = [name for name in ('uvicorn', 'celery', 'sqlalchemy', 'psycopg', 'redis', 'neo4j')
                   if importlib.util.find_spec(name) is None]
        if missing:
            raise ServiceError('Python dependencies missing: ' + ', '.join(missing) + '; install the workbench environment described in WORKBENCH.md.')
        from workbench.settings import Settings
        try:
            settings = Settings.from_env()
            from workbench.runtime.dependencies import endpoints
            addresses = endpoints(settings)
        except ValueError:
            raise ServiceError('Invalid workbench settings; check deploy/.env and WORKBENCH.md.') from None
        for name, (host, port) in addresses.items():
            try:
                with socket.create_connection((host, port), timeout=2):
                    pass
            except OSError:
                raise ServiceError(f'{name} is unavailable at {host}:{port}; check the configured endpoint and run: bash scripts/workbench.sh doctor') from None
        if 'api' in needed:
            try:
                with socket.socket() as listener:
                    listener.bind(('127.0.0.1', 8020))
            except OSError:
                raise ServiceError('Port 8020 is already in use by an untracked service; inspect it before starting. No process was stopped.') from None

    def wait_ready(self, records, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for name, record in records.items():
                if not self.owned(record):
                    raise ServiceError(f'{name} exited during startup. Read: bash scripts/workbench.sh logs {name}')
            try:
                with urlopen(URL + '/api/health/ready', timeout=2) as response:
                    if json.load(response).get('status') == 'ready':
                        return
            except (OSError, URLError, ValueError):
                pass
            time.sleep(0.25)
        raise ServiceError('API readiness timed out; inspect logs and database migrations. Read: bash scripts/workbench.sh logs')

    def capture_identity(self, process, token):
        # /proc reads can briefly fail while bash execs the Python service.
        deadline = time.monotonic() + 1
        while True:
            record = process_identity(process.pid, token)
            if record is not None:
                return record
            if process.poll() is not None:
                raise ServiceError('Service exited immediately; inspect its service log.')
            if time.monotonic() >= deadline:
                raise ServiceError(f'Cannot verify ownership of newly spawned PID {process.pid}; inspect it manually. No unverified process was signalled.')
            time.sleep(0.02)

    def start(self):
        records = {name: record for name, record in self.load().items() if self.owned(record)}
        if 'worker' in records:
            raise ServiceError('A legacy worker is still running. Run: bash scripts/workbench.sh stop; wait for active work to finish, then start the dedicated workers.')
        needed = [name for name in SERVICES if name not in records]
        if not needed:
            return
        self.preflight(needed)
        self.prepare()
        created = []
        try:
            for name in needed:
                token = uuid.uuid4().hex
                env = {**os.environ, TOKEN_KEY: token, 'WORKBENCH_SERVICE_NAME': name, 'WORKBENCH_CONFIG_LOADED': '1',
                       'WORKBENCH_PYTHON': sys.executable, 'CUDA_VISIBLE_DEVICES': ''}
                with (self.directory / f'{name}.log').open('ab') as log:
                    os.chmod(log.name, 0o600)
                    process = subprocess.Popen(
                        ['bash', str(self.root / 'scripts/workbench.sh'), SERVICES[name]],
                        cwd=self.root, env=env, stdin=subprocess.DEVNULL,
                        stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
                record = self.capture_identity(process, token)
                records[name] = record
                created.append(name)
                self.save(records)
            self.wait_ready(records)
        except BaseException:
            for name in reversed(created):
                self.terminate(records[name])
            # Preserve identities until processes actually exit, including warm workers.
            self.save({name: record for name, record in records.items() if self.owned(record)})
            raise

    def log_tail(self, name, lines):
        path = self.directory / f'{name}.log'
        if not path.exists():
            return '(no log yet)\n'
        with path.open(errors='replace') as handle:
            return ''.join(deque(handle, maxlen=lines))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Manage project-owned API, Celery worker and dispatcher. Stop does not cancel durable tasks.')
    parser.add_argument('action', choices=['start', 'status', 'stop', 'restart', 'logs'])
    parser.add_argument('service', nargs='?', choices=[*SERVICES, *LEGACY_SERVICES, 'all'], default='all')
    parser.add_argument('--lines', type=int, default=80)
    parser.add_argument('--follow', action='store_true')
    args = parser.parse_args(argv)
    if args.lines < 1:
        parser.error('--lines must be positive')
    if args.action != 'logs' and (args.service != 'all' or args.follow or args.lines != 80):
        parser.error('service/--lines/--follow are only supported for logs')
    controller = ServiceController(Path(__file__).resolve().parents[1])
    try:
        if args.action == 'logs':
            names = list(SERVICES) if args.service == 'all' else [args.service]
            if args.follow:
                # tail is read-only; Ctrl-C leaves the services and tasks running.
                return subprocess.call(['tail', '-n', str(args.lines), '-F',
                                        *(str(controller.directory / f'{name}.log') for name in names)])
            for name in names:
                print(f'[{name}]\n{controller.log_tail(name, args.lines)}', end='')
            return 0
        with controller.lock():
            if args.action in {'stop', 'restart'}:
                controller.stop()
            if args.action in {'start', 'restart'}:
                controller.start()
            status = controller.status()
            for name, value in status.items():
                print(f'{name}: {value}')
            if status['api'] == 'running':
                print(f'Frontend/API: {URL}')
            print(f'Logs: {controller.directory}')
            if args.action == 'stop':
                print('Services stopped; durable tasks were not cancelled.')
        return 0
    except (ServiceError, OSError) as exc:
        print(f'workbench: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
