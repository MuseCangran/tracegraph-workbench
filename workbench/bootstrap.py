"""Ordered native setup; never overwrite environment files, passwords or accounts."""
import argparse
from pathlib import Path
import subprocess
import sys

from workbench.runtime.dependencies import endpoints
from workbench.service_control import ServiceError
from workbench.settings import Settings


def run(root, *, start_app=False, execute=None):
    execute = execute or subprocess.run
    try:
        addresses = endpoints(Settings.from_env())
    except ValueError:
        raise ServiceError('Configure deploy/.env first; run: bash scripts/workbench.sh doctor --no-probes') from None
    # The native controller owns fixed loopback addresses. Never start it for a
    # deployment configured to use different services or repurpose foreign ports.
    expected = {'PostgreSQL': 25432, 'Redis': 26379, 'Neo4j': 27687}
    if any(host not in {'127.0.0.1', 'localhost'} or port != expected[name]
           for name, (host, port) in addresses.items()):
        raise ServiceError('Native bootstrap requires project loopback endpoints (25432/26379/27687). For external dependencies run migrate and checkpoints explicitly; no native services were started.')
    script = str(Path(root) / 'scripts/workbench.sh')
    steps = [['native', 'start'], ['migrate'], ['checkpoints']]
    if start_app:
        steps.extend([['build'], ['start']])
    for step in steps:
        try:
            execute(['bash', script, *step], cwd=root, check=True)
        except (subprocess.CalledProcessError, OSError):
            raise ServiceError(f'Bootstrap stopped at {" ".join(step)}. Fix that step and rerun; configuration/data were not reset. Inspect: bash scripts/workbench.sh doctor') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start-app', action='store_true', help='After migrations/checkpoints, build the frontend and start owned application services.')
    args = parser.parse_args(argv)
    try:
        run(Path(__file__).resolve().parents[1], start_app=args.start_app)
    except ServiceError as exc:
        print(f'workbench: {exc}', file=sys.stderr)
        return 1
    print('Native dependencies, migrations and checkpoints completed. No accounts were created or changed.')
    print('Create an account explicitly: bash scripts/workbench.sh manage create-user --email <email>')
    print('Check readiness: bash scripts/workbench.sh doctor; start app: bash scripts/workbench.sh start')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
