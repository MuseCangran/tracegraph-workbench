#!/usr/bin/env bash
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
python="${WORKBENCH_PYTHON:-$repo/.venv-workbench/bin/python}"
uv="${WORKBENCH_UV:-uv}"
constraints="$(mktemp)"
trap 'rm -f "$constraints"' EXIT
"$python" - "$constraints" <<'PY'
from pathlib import Path
import sys
lines = Path('workbench/requirements.lock').read_text().splitlines()
Path(sys.argv[1]).write_text('\n'.join(line for line in lines if '==' in line) + '\n')
PY
"$uv" pip compile --python "$python" --default-index https://pypi.org/simple \
  workbench/enterprise-requirements.in -c "$constraints" --generate-hashes \
  --custom-compile-command 'bash scripts/lock_enterprise.sh' --no-annotate \
  -o workbench/enterprise-requirements.lock
