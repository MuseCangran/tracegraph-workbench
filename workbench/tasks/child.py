"""Linux child bootstrap: evaluator dies with the worker that owns it."""
import ctypes
import os
import signal
import sys


def arm_parent_death(expected_parent):
    if not sys.platform.startswith('linux'):
        raise RuntimeError('evaluation_requires_linux_parent_guard')
    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_PDEATHSIG. Called inside the new interpreter, never preexec_fn in a
    # threaded server. This child executes the evaluator in the same process.
    if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'parent_death_guard_failed')
    # Parent may have died between Popen and prctl; do not start a model call.
    if os.getppid() != expected_parent:
        raise SystemExit(125)


def main():
    expected_parent = int(sys.argv[1])
    arm_parent_death(expected_parent)
    sys.argv = ['workbench.evaluation.ragas_runner', *sys.argv[2:]]
    import runpy
    runpy.run_module('workbench.evaluation.ragas_runner', run_name='__main__')


if __name__ == '__main__':
    main()
