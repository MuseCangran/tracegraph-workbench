"""The public offline command must not source local credentials or expose GPUs."""
import json
import os
from pathlib import Path
import shutil
import subprocess


def test_portfolio_check_skips_private_env_and_bounds_cpu(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    (tmp_path / 'scripts').mkdir()
    shutil.copyfile(repo / 'scripts/workbench.sh', tmp_path / 'scripts/workbench.sh')
    (tmp_path / 'deploy').mkdir()
    sentinel = tmp_path / 'private-config-was-read'
    (tmp_path / 'deploy/.env').write_text(f'touch "{sentinel}"\nexport CUDA_VISIBLE_DEVICES=0\n')
    interpreter = tmp_path / 'probe'
    interpreter.write_text('#!/bin/sh\n' + "exec /usr/bin/env\n")
    interpreter.chmod(0o700)
    env = dict(os.environ, WORKBENCH_PYTHON=str(interpreter), CUDA_VISIBLE_DEVICES='0', OMP_NUM_THREADS='32')
    result = subprocess.run(['bash', str(tmp_path / 'scripts/workbench.sh'), 'portfolio-check'],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert not sentinel.exists()
    values = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    assert values['CUDA_VISIBLE_DEVICES'] == ''
    assert values['OMP_NUM_THREADS'] == '1'
    assert values['OPENBLAS_NUM_THREADS'] == '1'
    assert values['WORKBENCH_OFFLINE'] == '1'
