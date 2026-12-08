#!/usr/bin/env bash
# Explicitly installs into a dedicated environment. Does not start services/models.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
uv="${WORKBENCH_UV:-uv}"
if [[ ! -x .venv-workbench/bin/python ]]; then
  "$uv" venv --python "${WORKBENCH_PYTHON_VERSION:-3.12}" .venv-workbench
fi
"$uv" pip install --python .venv-workbench/bin/python -r workbench/requirements.lock
"$uv" pip install --python .venv-workbench/bin/python --default-index https://pypi.org/simple --require-hashes -r workbench/enterprise-requirements.lock
"$uv" pip install --python .venv-workbench/bin/python --require-hashes -r workbench/media-requirements.lock
"$uv" pip check --python .venv-workbench/bin/python
if [[ -n "${WORKBENCH_NODE_BIN:-}" ]]; then export PATH="$WORKBENCH_NODE_BIN:$PATH"; fi
node -e 'const [major,minor]=process.versions.node.split(".").map(Number); if(major<22||(major===22&&minor<13))throw Error("Node >=22.13.0 required")'
npm ci --prefix web --no-audit --no-fund
