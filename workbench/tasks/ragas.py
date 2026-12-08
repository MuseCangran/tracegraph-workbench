"""Single-attempt evaluator: SQL leases fence output; recovery never repeats calls."""
import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select, update

from workbench.configuration.service import ConfigService
from workbench.evaluation.files import sha
from workbench.storage.schema import RagasTask, User, uid, utcnow
from workbench.tasks.catalog import PROJECT_ROOT, execute_configuration

LEASE_SECONDS = 45
TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}


def claim_task(database, task_id):
    token = uid()
    with database.transaction() as db:
        changed = db.execute(update(RagasTask).execution_options(synchronize_session=False).where(
            RagasTask.id == task_id, RagasTask.status == 'queued',
            RagasTask.cancel_requested.is_(False),
        ).values(status='running', stage='starting', lease_token=token,
                 lease_expires_at=utcnow() + timedelta(seconds=LEASE_SECONDS)))
        return token if changed.rowcount else None


def complete_task(database, task_id, token, status, result=None, error=None):
    with database.transaction() as db:
        row = db.scalar(select(RagasTask).where(RagasTask.id == task_id).with_for_update())
        if not row or row.status != 'running' or row.lease_token != token:
            return False
        # An expired worker cannot publish output even before the dispatcher recovers it.
        changed = db.execute(update(RagasTask).execution_options(synchronize_session=False).where(
            RagasTask.id == task_id, RagasTask.lease_token == token,
            RagasTask.status == 'running', RagasTask.lease_expires_at > utcnow(),
        ).values(status='cancelled' if row.cancel_requested else status,
                 stage='cancelled' if row.cancel_requested else ('completed' if status == 'succeeded' else status),
                 result=None if row.cancel_requested else result, error_code=None if row.cancel_requested else error,
                 finished_at=utcnow(), lease_token=None, lease_expires_at=None))
        return bool(changed.rowcount)


def recover_expired(database):
    with database.transaction() as db:
        result = db.execute(update(RagasTask).execution_options(synchronize_session=False).where(
            RagasTask.status == 'running', RagasTask.lease_expires_at < utcnow(),
        ).values(status='interrupted', stage='interrupted', error_code='worker_interrupted_usage_unknown',
                 finished_at=utcnow(), lease_token=None, lease_expires_at=None))
        return result.rowcount


def dispatch_tasks(database, send):
    sent = 0
    for _ in range(20):
        with database.transaction() as db:
            row = db.scalar(select(RagasTask).where(
                RagasTask.status == 'queued', RagasTask.cancel_requested.is_(False),
                RagasTask.next_dispatch_at <= utcnow(),
            ).order_by(RagasTask.created_at).with_for_update(skip_locked=True).limit(1))
            if row is None:
                break
            # Broker acceptance is not execution. Safe redelivery until the SQL claim wins.
            send(row.id)
            row.next_dispatch_at = utcnow() + timedelta(minutes=2)
            sent += 1
    return sent


def pulse(database, task_id, token):
    with database.transaction() as db:
        task = db.get(RagasTask, task_id)
        if not task or task.status != 'running' or task.lease_token != token:
            return 'lease_lost'
        if task.cancel_requested:
            return 'cancelled'
        user = db.get(User, task.user_id)
        if not user or user.disabled or not ConfigService().is_admin(user.id):
            return 'access_revoked'
        changed = db.execute(update(RagasTask).execution_options(synchronize_session=False).where(
            RagasTask.id == task_id, RagasTask.lease_token == token,
            RagasTask.status == 'running', RagasTask.cancel_requested.is_(False),
            RagasTask.lease_expires_at > utcnow(),
        ).values(lease_expires_at=utcnow() + timedelta(seconds=LEASE_SECONDS)))
        return None if changed.rowcount else 'lease_lost'


def stop_owned_process(process):
    """Only signal the Popen child owned by this worker; no PID lookup or worker revoke."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_ragas(database, settings, task_id):
    token = claim_task(database, task_id)
    if token is None:
        return
    process = None
    try:
        reason = pulse(database, task_id, token)
        if reason:
            complete_task(database, task_id, token, 'cancelled' if reason == 'cancelled' else 'failed', error=reason)
            return
        with database.transaction() as db:
            task = db.get(RagasTask, task_id)
            snapshot, expected_hash, execute, budget, judge = task.sample_snapshot, task.sample_sha256, task.execute, task.max_calls, task.judge_config
            task.stage = 'evaluating' if execute else 'preflight'
        if sha(snapshot) != expected_hash:
            raise ValueError('snapshot_hash_mismatch')
        folder = Path(settings.asset_root) / 'ragas-tasks' / task_id
        folder.mkdir(parents=True, exist_ok=False, mode=0o700)
        sample_file = folder / 'samples.jsonl'
        fd = os.open(sample_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(snapshot)
        output = folder / 'scores'
        args = [judge['python'] if execute else sys.executable, '-m', 'workbench.tasks.child', str(os.getpid()), '--samples', str(sample_file.resolve()), '--output', str(output.resolve())]
        env = dict(os.environ)
        env.update(CUDA_VISIBLE_DEVICES='', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', RAGAS_DO_NOT_TRACK='true', LANGSMITH_TRACING='false', LANGCHAIN_TRACING_V2='false')
        # Resolve only the credential at execution time; endpoint/model are frozen at submit.
        if execute:
            current, _ = execute_configuration(env)
            if current is None or current != judge:
                complete_task(database, task_id, token, 'failed', error='judge_configuration_changed')
                return
            # All public transport fields were compared against the frozen task above.
            env['RAGAS_JUDGE_MODEL'] = judge['model']
            args.extend(['--execute', '--max-calls', str(budget)])
        process = subprocess.Popen(args, cwd=PROJECT_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        started = time.monotonic()
        while True:
            reason = pulse(database, task_id, token)
            if reason or time.monotonic() - started > 3600:
                stop_owned_process(process)
                complete_task(database, task_id, token, 'cancelled' if reason == 'cancelled' else 'interrupted', error=reason or 'evaluation_deadline')
                return
            try:
                stdout, _ = process.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode:
            complete_task(database, task_id, token, 'failed', error='evaluation_process_failed')
            return
        payload = (output / 'summary.json').read_text() if execute else stdout
        if len(payload) > 1024 * 1024:
            raise ValueError('result_size_limit')
        result = json.loads(payload)
        if not isinstance(result, dict):
            raise ValueError('invalid_result')
        complete_task(database, task_id, token, 'succeeded', result)
    except Exception:
        # Never return arbitrary evaluator exceptions (provider payloads may include secrets).
        if process is not None:
            stop_owned_process(process)
        complete_task(database, task_id, token, 'failed', error='evaluation_process_failed')
    finally:
        if process is not None:
            stop_owned_process(process)
            if process.stdout:
                process.stdout.close()
