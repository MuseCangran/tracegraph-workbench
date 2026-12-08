"""Bind a dedicated Conda prefix to this checkout; starts no services.

Use --rebind to replace an existing owned binding, preserving its marker and
hooks under PREFIX/.graphrag-backups before any replacement.
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from shlex import quote
import shutil
import tempfile


HEADER = '# GraphRAG workbench managed hook v3.'
V2_HEADER = '# GraphRAG workbench managed hook v2.'
LEGACY_HEADER = '# Project-scoped values, restored on conda deactivate.'


def hook_payloads(repo, *, legacy=False, version=3):
    values = {
        'WORKBENCH_PYTHON': '"$CONDA_PREFIX/bin/python"',
        'GRAPHRAG_PROJECT_ROOT': quote(str(repo)),
        'PYTHONPATH': quote(str(repo)),
        'RAGAS_DO_NOT_TRACK': '"true"',
    }
    if legacy:
        values['PYTHONPATH'] += '${PYTHONPATH:+:$PYTHONPATH}'
    else:
        values.update({
            'WORKBENCH_NODE_BIN': '"$CONDA_PREFIX/bin"',
            'WORKBENCH_RAGAS_PYTHON': '"$CONDA_PREFIX/bin/python"',
            'WORKBENCH_NATIVE_PREFIX': '"$CONDA_PREFIX"',
            'JAVA_HOME': '"$CONDA_PREFIX"',
            'CUDA_VISIBLE_DEVICES': '""',
            'OMP_NUM_THREADS': '"1"',
            'OPENBLAS_NUM_THREADS': '"1"',
            'MKL_NUM_THREADS': '"1"',
            'NUMEXPR_NUM_THREADS': '"1"',
            'TOKENIZERS_PARALLELISM': '"false"',
        })
    header = V2_HEADER if version == 2 else HEADER
    activate = [LEGACY_HEADER if legacy else header]
    deactivate = [] if legacy else [header]
    for key, value in values.items():
        old = '_GRAPHRAG_OLD_' + key
        activate.extend([
            f'export {old}_SET="${{{key}+set}}"',
            f'export {old}="${{{key}-}}"',
            f'export {key}={value}',
        ])
        if not legacy and version >= 3 and key == 'JAVA_HOME':
            activate[-1] = ('if [ -d "$CONDA_PREFIX/lib/jvm" ]; then '
                            'export JAVA_HOME="$CONDA_PREFIX/lib/jvm"; '
                            'else export JAVA_HOME="$CONDA_PREFIX"; fi')
        restore = [
            f'if [ "${{{old}_SET-}}" = set ]; then export {key}="${{{old}-}}"; else unset {key}; fi',
            f'unset {old} {old}_SET',
        ]
        if not legacy and version >= 3:
            # A rebind may replace an already-active legacy hook. Variables
            # absent from that hook have no saved sentinel and must be untouched.
            deactivate.extend([f'if [ "${{{old}_SET+x}}" = x ]; then',
                               *restore, 'fi'])
        else:
            deactivate.extend(restore)
    return {
        Path(f'etc/conda/{kind}.d/graphrag.sh'): '\n'.join(lines) + '\n'
        for kind, lines in [('activate', activate), ('deactivate', deactivate)]
    }


def read_marker(path):
    data = json.loads(path.read_text())
    if (not isinstance(data, dict)
            or data.get('purpose') != 'application_and_ragas'
            or not isinstance(data.get('project'), str)
            or not Path(data['project']).is_absolute()):
        raise ValueError('invalid_environment_marker:' + str(path))
    return data


def atomic_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.graphrag-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(payload)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure(prefix, repo, *, rebind=False):
    prefix, repo = prefix.resolve(), repo.resolve()
    if not (prefix / 'conda-meta/history').is_file():
        raise ValueError('target_is_not_a_conda_environment')
    marker = Path('.graphrag-environment.json')
    payloads = hook_payloads(repo)
    payloads[marker] = json.dumps({
        'schema_version': 3,
        'project': str(repo),
        'purpose': 'application_and_ragas',
        'python': str(prefix / 'bin/python'),
    }, indent=2) + '\n'

    # Validate everything before making directories or replacing any file.
    for relative in payloads:
        path = prefix / relative
        if path.is_symlink():
            raise ValueError('refusing_symlink:' + str(path))
    previous = {
        relative: (prefix / relative).read_text()
        for relative in payloads if (prefix / relative).exists()
    }
    changed = [relative for relative, text in payloads.items() if previous.get(relative) != text]
    old_marker = read_marker(prefix / marker) if marker in previous else None
    if not changed:
        return None
    if previous and not rebind:
        raise ValueError('existing_environment_binding_differs: rerun with --rebind to back up and replace')
    if previous:
        if old_marker is None:
            raise ValueError('cannot_rebind_hooks_without_valid_environment_marker')
        old_repo = Path(old_marker['project'])
        recognized = [hook_payloads(old_repo), hook_payloads(old_repo, version=2),
                      hook_payloads(old_repo, legacy=True)]
        for relative, text in previous.items():
            if relative != marker and not any(text == variant[relative] for variant in recognized):
                raise ValueError('refusing_unowned_or_modified_hook:' + str(prefix / relative))

    backup = None
    if previous:
        backup_root = prefix / '.graphrag-backups'
        backup_root.mkdir(mode=0o700, exist_ok=True)
        backup = Path(tempfile.mkdtemp(
            prefix=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-'), dir=backup_root))
        for relative in previous:
            destination = backup / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(prefix / relative, destination)
    try:
        for relative in changed:
            atomic_write(prefix / relative, payloads[relative])
    except Exception:
        for relative in changed:
            if relative in previous:
                atomic_write(prefix / relative, previous[relative])
            else:
                (prefix / relative).unlink(missing_ok=True)
        raise
    return backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--rebind', action='store_true',
                        help='back up and replace an existing recognized GraphRAG binding')
    args = parser.parse_args()
    prefix = args.prefix.resolve()
    backup = configure(prefix, Path(__file__).resolve().parents[1], rebind=args.rebind)
    if backup:
        print('Previous binding backed up:', backup)
    print('Configured dedicated environment:', prefix)
    print('Deactivate and reactivate this environment to load the current hooks.')


if __name__ == '__main__':
    main()
