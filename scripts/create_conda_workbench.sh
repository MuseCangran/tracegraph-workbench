#!/usr/bin/env bash
# Recreate the dedicated environment from local wheels and cached Conda packages.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
env_name="${1:-graphrag-ragas}"
if [[ ! "$env_name" =~ ^[a-zA-Z0-9_-]+$ || "$env_name" == base ]]; then
  printf 'Choose a dedicated environment name.\n' >&2; exit 2
fi
conda_bin="${WORKBENCH_CONDA:-$HOME/anaconda3/bin/conda}"
uv_bin="${WORKBENCH_UV:-$HOME/.local/share/graphrag-tools/uv}"
conda_root="$("$conda_bin" info --base)"
prefix="$conda_root/envs/$env_name"
bundle="$repo/.local-tmp/conda-validation/wheelhouse"
if [[ ! -f "$bundle/manifest.json" ]]; then
  "$repo/.venv-workbench/bin/python" -m scripts.export_workbench_wheels --output "$bundle"
fi
if [[ -e "$prefix" ]]; then
  if [[ ! -f "$prefix/.graphrag-environment.json" ]]; then
    printf 'Existing environment has no project marker; choose a NEW name.\n' >&2; exit 2
  fi
  "$prefix/bin/python" - "$repo" "$prefix/.graphrag-environment.json" <<'PY'
import json, sys
if json.load(open(sys.argv[2]))['project'] != sys.argv[1]:
    raise SystemExit('Existing environment belongs to another workspace')
PY
else
  "$conda_bin" create -p "$prefix" --offline --no-default-packages \
    --file workbench/conda-linux-64.explicit.txt --yes
fi
"$prefix/bin/python" -m scripts.configure_conda_workbench --prefix "$prefix"
"$uv_bin" pip install --python "$prefix/bin/python" --offline --no-index \
  --find-links "$bundle" --no-deps --require-hashes -r workbench/conda-requirements.lock
"$uv_bin" pip check --python "$prefix/bin/python"
printf '\nReady: conda activate %s\n' "$env_name"
