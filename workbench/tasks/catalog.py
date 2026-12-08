"""Administrator-only sample selection under a deployment-controlled directory."""
import json
import os
import stat
from pathlib import Path, PurePosixPath

from workbench.evaluation.ragas_runner import validate_samples

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAX_SAMPLE_BYTES = 16 * 1024 * 1024


def evaluation_root():
    return Path(os.environ.get('WORKBENCH_EVALUATION_ROOT', PROJECT_ROOT / 'workbench-data' / 'evaluation'))


def sample_bytes(sample_id):
    """Open every component with O_NOFOLLOW, including during concurrent renames."""
    parts = PurePosixPath(sample_id).parts
    if not parts or sample_id.startswith('/') or any(p in {'.', '..'} for p in parts) or '\\' in sample_id or '\x00' in sample_id:
        raise ValueError('invalid_sample_path')
    if PurePosixPath(sample_id).suffix not in {'.json', '.jsonl'}:
        raise ValueError('unsupported_sample_format')
    fd = os.open(evaluation_root(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SAMPLE_BYTES:
                raise ValueError('sample_size_or_type_limit')
            raw = stream.read(MAX_SAMPLE_BYTES + 1)
            if len(raw) > MAX_SAMPLE_BYTES:
                raise ValueError('sample_size_limit')
            return raw
    finally:
        os.close(fd)


def snapshot(sample_id):
    raw = sample_bytes(sample_id)
    text = raw.decode('utf-8')
    rows = [json.loads(line) for line in text.splitlines() if line.strip()] if sample_id.endswith('.jsonl') else json.loads(text)
    if not isinstance(rows, list) or len(rows) > 1000:
        raise ValueError('sample_count_limit')
    validate_samples(rows)
    # Store a canonical JSONL snapshot in SQL so changing the source cannot change a queued run.
    return ''.join(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n' for row in rows)


def list_samples():
    root = evaluation_root()
    if not root.is_dir() or root.is_symlink():
        return []
    result = []
    # Never follow directory symlinks. Cap scanning to keep this diagnostic bounded.
    visited = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and not (Path(directory) / d).is_symlink())
        for name in sorted(files):
            visited += 1
            if visited > 5000 or len(result) >= 500:
                return result
            path = Path(directory) / name
            if path.suffix not in {'.json', '.jsonl'} or path.is_symlink():
                continue
            sample_id = path.relative_to(root).as_posix()
            try:
                # Manifests, judge artifacts and raw corpora are not selectable samples.
                snapshot(sample_id)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            result.append({'id': sample_id, 'label': sample_id})
    return sorted(result, key=lambda item: item['id'])


def execute_configuration(environ=None):
    from workbench.evaluation.benchmark import endpoint
    environ = os.environ if environ is None else environ
    python = Path(environ.get('WORKBENCH_RAGAS_PYTHON', PROJECT_ROOT / '.local-tmp' / 'ragas-venv' / 'bin' / 'python'))
    from workbench.evaluation.judge_provider import judge_configuration
    try:
        config = judge_configuration(environ)
    except ValueError:
        return None, 'RAGAS 评审模型配置无效或不完整'
    if not python.is_file() or not os.access(python, os.X_OK):
        return None, 'RAGAS 独立运行环境尚未安装'
    return {**config, 'python': str(python)}, None
