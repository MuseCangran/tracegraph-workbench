"""Conda rebinding and launcher selection use only disposable prefixes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts/configure_conda_workbench.py'


def make_prefix(path):
    (path / 'conda-meta').mkdir(parents=True)
    (path / 'conda-meta/history').write_text('test environment\n')
    (path / 'bin').mkdir()
    (path / 'bin/python').symlink_to(sys.executable)
    return path


def configure(prefix, *args, script=SCRIPT):
    return subprocess.run([sys.executable, str(script), '--prefix', str(prefix), *args],
                          text=True, capture_output=True)


def old_binding(tmp_path, prefix):
    old_repo = tmp_path / 'old project'
    (old_repo / 'scripts').mkdir(parents=True)
    shutil.copyfile(SCRIPT, old_repo / 'scripts/configure_conda_workbench.py')
    result = configure(prefix, script=old_repo / 'scripts/configure_conda_workbench.py')
    assert result.returncode == 0, result.stderr
    return old_repo


def owned_files(prefix):
    return [prefix / '.graphrag-environment.json',
            prefix / 'etc/conda/activate.d/graphrag.sh',
            prefix / 'etc/conda/deactivate.d/graphrag.sh']


def test_rebind_requires_explicit_flag_and_backs_up_before_replacing(tmp_path):
    prefix = make_prefix(tmp_path / 'env')
    old_binding(tmp_path, prefix)
    before = {p.relative_to(prefix): p.read_bytes() for p in owned_files(prefix)}
    assert configure(prefix).returncode != 0
    assert {p.relative_to(prefix): p.read_bytes() for p in owned_files(prefix)} == before
    result = configure(prefix, '--rebind')
    assert result.returncode == 0, result.stderr
    assert json.loads(owned_files(prefix)[0].read_text())['project'] == str(REPO)
    backups = list((prefix / '.graphrag-backups').iterdir())
    assert len(backups) == 1
    for path, data in before.items():
        assert (backups[0] / path).read_bytes() == data
    assert configure(prefix, '--rebind').returncode == 0
    assert len(list((prefix / '.graphrag-backups').iterdir())) == 1


def test_rebind_rejects_unowned_hook_without_partial_writes(tmp_path):
    prefix = make_prefix(tmp_path / 'env')
    old_binding(tmp_path, prefix)
    owned_files(prefix)[2].write_text('echo unrelated-hook\n')
    before = [p.read_bytes() for p in owned_files(prefix)]
    result = configure(prefix, '--rebind')
    assert result.returncode != 0
    assert [p.read_bytes() for p in owned_files(prefix)] == before


@pytest.mark.parametrize('existing', [False, True])
def test_hooks_bind_toolchain_and_restore_original_environment(tmp_path, existing):
    prefix = make_prefix(tmp_path / 'env')
    assert configure(prefix).returncode == 0
    keys = ['WORKBENCH_PYTHON', 'WORKBENCH_NODE_BIN', 'WORKBENCH_RAGAS_PYTHON',
            'WORKBENCH_NATIVE_PREFIX', 'GRAPHRAG_PROJECT_ROOT', 'JAVA_HOME',
            'PYTHONPATH', 'RAGAS_DO_NOT_TRACK', 'OMP_NUM_THREADS', 'CUDA_VISIBLE_DEVICES']
    env = {k: v for k, v in os.environ.items() if k not in keys}
    env['CONDA_PREFIX'] = str(prefix)
    if existing:
        env.update({key: '/old/project' for key in keys})
        env['RAGAS_DO_NOT_TRACK'] = ''
    probe = 'import json, os; print(json.dumps(dict(os.environ)))'
    shell = '\n'.join([
        'set -eu',
        f'source "{owned_files(prefix)[1]}"',
        f'"{sys.executable}" -c \'{probe}\'',
        f'source "{owned_files(prefix)[2]}"',
        f'"{sys.executable}" -c \'{probe}\'',
    ])
    result = subprocess.run(['bash', '-c', shell], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    active, restored = map(json.loads, result.stdout.splitlines())
    assert active['WORKBENCH_PYTHON'] == str(prefix / 'bin/python')
    assert active['WORKBENCH_RAGAS_PYTHON'] == str(prefix / 'bin/python')
    assert active['WORKBENCH_NODE_BIN'] == str(prefix / 'bin')
    assert active['WORKBENCH_NATIVE_PREFIX'] == str(prefix)
    assert active['JAVA_HOME'] == str(prefix)
    assert active['PYTHONPATH'] == str(REPO)
    assert active['RAGAS_DO_NOT_TRACK'] == 'true'
    assert active['OMP_NUM_THREADS'] == '1'
    assert active['CUDA_VISIBLE_DEVICES'] == ''
    for key in keys:
        assert (key in restored) == (key in env)
        assert restored.get(key) == env.get(key)


def launcher_fixture(tmp_path):
    repo = tmp_path / 'repo'
    (repo / 'scripts').mkdir(parents=True)
    shutil.copyfile(REPO / 'scripts/workbench.sh', repo / 'scripts/workbench.sh')
    (repo / 'workbench').mkdir()
    (repo / 'workbench/__init__.py').write_text('')
    (repo / 'workbench/native_control.py').write_text(
        'import os, json, sys\nprint(json.dumps({"exe": sys.executable, "argv": sys.argv[1:], "env": dict(os.environ)}))\n')
    fallback = repo / '.venv-workbench/bin'
    fallback.mkdir(parents=True)
    (fallback / 'python').symlink_to(sys.executable)
    home = tmp_path / 'home'
    prefix = make_prefix(home / 'anaconda3/envs/graphrag-ragas')
    return repo, home, prefix


@pytest.mark.parametrize('matching', [True, False])
def test_launcher_selects_only_registered_project_environment(tmp_path, matching):
    repo, home, prefix = launcher_fixture(tmp_path)
    (prefix / '.graphrag-environment.json').write_text(json.dumps({
        'project': str(repo if matching else tmp_path / 'other'), 'purpose': 'application_and_ragas'}))
    env = {k: v for k, v in os.environ.items() if not k.startswith(('WORKBENCH_', 'CONDA_'))}
    env.update(HOME=str(home), PYTHONPATH='/old/project')
    result = subprocess.run(['bash', str(repo / 'scripts/workbench.sh'), 'native', 'status'],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    expected = prefix / 'bin/python' if matching else repo / '.venv-workbench/bin/python'
    assert data['exe'] == str(expected)
    assert data['argv'] == ['status']
    assert data['env']['PYTHONPATH'] == str(repo)
    if matching:
        assert data['env']['WORKBENCH_NODE_BIN'] == str(prefix / 'bin')
        assert data['env']['WORKBENCH_NATIVE_PREFIX'] == str(prefix)


def test_rebind_accepts_existing_legacy_hooks(tmp_path):
    prefix = make_prefix(tmp_path / 'env')
    activate = ['# Project-scoped values, restored on conda deactivate.']
    deactivate = []
    # Literal values reflect the previous public configurator's four bindings.
    legacy_values = {
        'WORKBENCH_PYTHON': '"$CONDA_PREFIX/bin/python"',
        'GRAPHRAG_PROJECT_ROOT': '/old/project',
        'PYTHONPATH': '/old/project${PYTHONPATH:+:$PYTHONPATH}',
        'RAGAS_DO_NOT_TRACK': '"true"',
    }
    for key, value in legacy_values.items():
        old = '_GRAPHRAG_OLD_' + key
        activate.extend([f'export {old}_SET="${{{key}+set}}"',
                         f'export {old}="${{{key}-}}"', f'export {key}={value}'])
        deactivate.extend([
            f'if [ "${{{old}_SET-}}" = set ]; then export {key}="${{{old}-}}"; else unset {key}; fi',
            f'unset {old} {old}_SET'])
    marker, activation, deactivation = owned_files(prefix)
    marker.write_text(json.dumps({'project': '/old/project', 'purpose': 'application_and_ragas',
                                 'python': '3.12.7', 'wheel_bundle': '/old/project/wheels'}))
    for path, lines in [(activation, activate), (deactivation, deactivate)]:
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(lines) + '\n')
    result = configure(prefix, '--rebind')
    assert result.returncode == 0, result.stderr
    assert '/old/project' not in activation.read_text()
    assert 'wheel_bundle' not in json.loads(marker.read_text())


def test_rebind_rejects_invalid_marker_before_writing(tmp_path):
    prefix = make_prefix(tmp_path / 'env')
    assert configure(prefix).returncode == 0
    marker = owned_files(prefix)[0]
    marker.write_text('{"project": "relative", "purpose": "something_else"}')
    before = [p.read_bytes() for p in owned_files(prefix)]
    result = configure(prefix, '--rebind')
    assert result.returncode != 0
    assert [p.read_bytes() for p in owned_files(prefix)] == before
    assert not (prefix / '.graphrag-backups').exists()


@pytest.mark.parametrize('explicit', [True, False])
def test_launcher_honors_explicit_overrides_and_active_registered_prefix(tmp_path, explicit):
    repo, home, default_prefix = launcher_fixture(tmp_path)
    active_prefix = make_prefix(tmp_path / 'active-env')
    for prefix in [default_prefix, active_prefix]:
        (prefix / '.graphrag-environment.json').write_text(json.dumps({
            'project': str(repo), 'purpose': 'application_and_ragas'}))
    env = {k: v for k, v in os.environ.items() if not k.startswith(('WORKBENCH_', 'CONDA_'))}
    env.update(HOME=str(home), CONDA_PREFIX=str(active_prefix))
    if explicit:
        env.update(WORKBENCH_PYTHON=str(repo / '.venv-workbench/bin/python'),
                   WORKBENCH_NODE_BIN='/explicit/node', WORKBENCH_NATIVE_PREFIX='/explicit/native',
                   WORKBENCH_RAGAS_PYTHON='/explicit/ragas')
    result = subprocess.run(['bash', str(repo / 'scripts/workbench.sh'), 'native', 'status'],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data['exe'] == (env['WORKBENCH_PYTHON'] if explicit else str(active_prefix / 'bin/python'))
    assert data['env']['WORKBENCH_NODE_BIN'] == ('/explicit/node' if explicit else str(active_prefix / 'bin'))
    assert data['env']['WORKBENCH_NATIVE_PREFIX'] == ('/explicit/native' if explicit else str(active_prefix))
    assert data['env']['WORKBENCH_RAGAS_PYTHON'] == ('/explicit/ragas' if explicit else str(active_prefix / 'bin/python'))


@pytest.mark.parametrize('action', ['status', 'stop', 'logs', 'init', 'start'])
def test_native_launcher_readonly_actions_survive_invalid_dotenv(tmp_path, action):
    repo, home, _ = launcher_fixture(tmp_path)
    # Exercise the real launcher, parser and controller in an isolated checkout.
    for module in ('native_control.py', 'service_control.py'):
        shutil.copyfile(REPO / 'workbench' / module, repo / 'workbench' / module)
    shutil.copytree(REPO / 'workbench/configuration', repo / 'workbench/configuration')
    (repo / 'deploy').mkdir()
    (repo / 'deploy/.env').write_text('POSTGRES_PASSWORD=$(must-never-execute)\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('WORKBENCH_', 'CONDA_'))}
    env.update(HOME=str(home), WORKBENCH_PYTHON=sys.executable)
    result = subprocess.run(['bash', str(repo / 'scripts/workbench.sh'), 'native', action, 'redis'],
                            env=env, text=True, capture_output=True)
    if action in {'status', 'stop', 'logs'}:
        assert result.returncode == 0, result.stderr
        assert ('redis: stopped' if action != 'logs' else '(no log yet)') in result.stdout
    else:
        assert result.returncode != 0
        assert '配置文件无法读取' in result.stderr
    assert not (repo / 'workbench-data').exists()


def test_rebinding_active_legacy_environment_preserves_unsaved_variables(tmp_path):
    from scripts.configure_conda_workbench import hook_payloads
    from shlex import quote

    prefix = make_prefix(tmp_path / 'env')
    old_repo = tmp_path / 'legacy'
    marker, activation, deactivation = owned_files(prefix)
    marker.write_text(json.dumps({'project': str(old_repo), 'purpose': 'application_and_ragas'}))
    for relative, payload in hook_payloads(old_repo, legacy=True).items():
        path = prefix / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload)
    env = {k: v for k, v in os.environ.items() if not k.startswith('_GRAPHRAG_OLD_')}
    preserved = {'JAVA_HOME': '/original/jvm', 'CUDA_VISIBLE_DEVICES': '',
                 'OMP_NUM_THREADS': '7', 'WORKBENCH_NATIVE_PREFIX': '/original/tools',
                 'WORKBENCH_NODE_BIN': '/original/node', 'WORKBENCH_RAGAS_PYTHON': '/original/ragas'}
    env.update(preserved, CONDA_PREFIX=str(prefix))
    probe = quote('import json, os; print(json.dumps(dict(os.environ)))')
    shell = '\n'.join([
        'set -eu', f'source {quote(str(activation))}',
        f'{quote(sys.executable)} {quote(str(SCRIPT))} --prefix {quote(str(prefix))} --rebind >/dev/null',
        f'source {quote(str(deactivation))}', f'{quote(sys.executable)} -c {probe}',
        f'source {quote(str(activation))}', f'source {quote(str(deactivation))}',
        f'{quote(sys.executable)} -c {probe}',
    ])
    result = subprocess.run(['bash', '-c', shell], env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    for restored in map(json.loads, result.stdout.splitlines()):
        for key, value in preserved.items():
            assert restored.get(key) == value, key


def test_hooks_and_launcher_use_real_jdk_home(tmp_path):
    repo, home, prefix = launcher_fixture(tmp_path)
    jdk = prefix / 'lib/jvm'
    jdk.mkdir(parents=True)
    copied_configurator = repo / 'scripts/configure_conda_workbench.py'
    shutil.copyfile(SCRIPT, copied_configurator)
    assert configure(prefix, script=copied_configurator).returncode == 0
    env = {k: v for k, v in os.environ.items() if not k.startswith(('WORKBENCH_', 'CONDA_')) and k != 'JAVA_HOME'}
    env.update(HOME=str(home), CONDA_PREFIX=str(prefix))
    result = subprocess.run(['bash', '-c', f'source "{owned_files(prefix)[1]}"; printf "%s" "$JAVA_HOME"'],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == str(jdk)
    result = subprocess.run(['bash', str(repo / 'scripts/workbench.sh'), 'native', 'status'],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['env']['JAVA_HOME'] == str(jdk)


def test_rebind_recognizes_previous_v2_managed_hooks(tmp_path):
    from scripts.configure_conda_workbench import hook_payloads

    prefix = make_prefix(tmp_path / 'env')
    marker = owned_files(prefix)[0]
    marker.write_text(json.dumps({'schema_version': 2, 'project': str(REPO),
                                 'purpose': 'application_and_ragas', 'python': str(prefix / 'bin/python')}))
    for relative, payload in hook_payloads(REPO, version=2).items():
        path = prefix / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload)
    before = {p.relative_to(prefix): p.read_bytes() for p in owned_files(prefix)}
    result = configure(prefix, '--rebind')
    assert result.returncode == 0, result.stderr
    backup = next((prefix / '.graphrag-backups').iterdir())
    for relative, contents in before.items():
        assert (backup / relative).read_bytes() == contents
    assert configure(prefix).returncode == 0


@pytest.mark.parametrize('action', ['test', 'offline-test'])
@pytest.mark.parametrize('dotenv', ['PRIVATE_FILE_SENTINEL=must-not-load\n', 'BROKEN=$(must-not-execute)\n'])
def test_test_launchers_skip_private_dotenv_and_force_offline(tmp_path, action, dotenv):
    repo, home, _ = launcher_fixture(tmp_path)
    shutil.copytree(REPO / 'workbench/configuration', repo / 'workbench/configuration')
    (repo / 'deploy').mkdir()
    (repo / 'deploy/.env').write_text(dotenv)
    # Probe the environment at the pytest boundary without recursively running tests.
    (repo / 'pytest.py').write_text('import os, json, sys\nprint(json.dumps({"env": dict(os.environ), "args": sys.argv[1:]}))\n')
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('WORKBENCH_', 'CONDA_')) and k != 'PRIVATE_FILE_SENTINEL'}
    env.update(HOME=str(home), WORKBENCH_PYTHON=sys.executable, WORKBENCH_OFFLINE='0')
    result = subprocess.run(['bash', str(repo / 'scripts/workbench.sh'), action, '-q'],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert 'PRIVATE_FILE_SENTINEL' not in data['env']
    assert data['env']['WORKBENCH_OFFLINE'] == '1'
    assert data['env']['CUDA_VISIBLE_DEVICES'] == ''
    assert data['args'] == ['-c', str(repo / 'workbench/pytest.ini'), str(repo / 'workbench/tests'), '-q']
