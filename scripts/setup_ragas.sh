#!/usr/bin/env bash
# Install evaluation dependencies only; no dataset downloads or model calls.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
uv_bin="${WORKBENCH_UV:-uv}"
eval_python="$repo/.local-tmp/ragas-venv/bin/python"
if [[ ! -x "$eval_python" ]]; then
  "$uv_bin" venv "$repo/.local-tmp/ragas-venv" --python "$repo/.venv-workbench/bin/python"
fi
"$uv_bin" pip sync workbench/evaluation/ragas-requirements.lock --python "$eval_python" --require-hashes
"$uv_bin" pip check --python "$eval_python"
RAGAS_DO_NOT_TRACK=true "$eval_python" -c 'import ragas; print("Ragas", ragas.__version__, "ready; no model calls")'
