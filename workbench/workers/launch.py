"""Bound each worker to one queue; command-line overrides cannot steal capacity."""
import argparse
import os
import sys

from .routing import CONCURRENCY, QUEUES


def command(role, loglevel='INFO'):
    return [sys.executable, '-m', 'celery', '-A', 'workbench.workers.celery_app:celery_app',
            'worker', '--loglevel', loglevel, '--queues', QUEUES[role],
            '--concurrency', str(CONCURRENCY[role]), '--hostname', role + '@%h']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=QUEUES)
    parser.add_argument('--loglevel', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], default='INFO')
    args = parser.parse_args(argv)
    invocation = command(args.role, args.loglevel)
    os.environ['WORKBENCH_WORKER_ROLE'] = args.role
    os.execv(invocation[0], invocation)


if __name__ == '__main__':
    main()
