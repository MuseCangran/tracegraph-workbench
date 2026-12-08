#!/usr/bin/env bash
# Enterprise management plus an explicitly retained legacy CLI.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
action="${1:-serve}"
# Only adopt a registered environment belonging to this checkout. Isolated Python
# keeps an inherited PYTHONPATH from affecting marker validation.
registered_prefix=""
candidates=("${CONDA_PREFIX:-}")
if [[ -n "${CONDA_EXE:-}" ]]; then
  candidates+=("$(dirname "$(dirname "$CONDA_EXE")")/envs/graphrag-ragas")
fi
candidates+=("$HOME/anaconda3/envs/graphrag-ragas" "$HOME/miniconda3/envs/graphrag-ragas" "$HOME/miniforge3/envs/graphrag-ragas" "$HOME/.conda/envs/graphrag-ragas")
for candidate in "${candidates[@]}"; do
  if [[ -n "$candidate" && -x "$candidate/bin/python" && -f "$candidate/.graphrag-environment.json" ]]; then
    if "$candidate/bin/python" -I -c '
import json, pathlib, sys
try:
    marker = json.loads(pathlib.Path(sys.argv[1]).read_text())
    valid = (isinstance(marker, dict) and marker.get("purpose") == "application_and_ragas"
             and isinstance(marker.get("project"), str)
             and pathlib.Path(marker["project"]).is_absolute()
             and pathlib.Path(marker["project"]).resolve() == pathlib.Path(sys.argv[2]).resolve())
except (OSError, ValueError, TypeError):
    valid = False
sys.exit(0 if valid else 1)
' "$candidate/.graphrag-environment.json" "$repo"; then
      registered_prefix="$candidate"
      break
    fi
  fi
done
if [[ -n "$registered_prefix" ]]; then
  export WORKBENCH_PYTHON="${WORKBENCH_PYTHON:-$registered_prefix/bin/python}"
  export WORKBENCH_NODE_BIN="${WORKBENCH_NODE_BIN:-$registered_prefix/bin}"
  export WORKBENCH_RAGAS_PYTHON="${WORKBENCH_RAGAS_PYTHON:-$registered_prefix/bin/python}"
  export WORKBENCH_NATIVE_PREFIX="${WORKBENCH_NATIVE_PREFIX:-$registered_prefix}"
  java_home="$registered_prefix"
  if [[ -d "$registered_prefix/lib/jvm" ]]; then java_home="$registered_prefix/lib/jvm"; fi
  export JAVA_HOME="${JAVA_HOME:-$java_home}"
fi
python="${WORKBENCH_PYTHON:-$repo/.venv-workbench/bin/python}"
export PYTHONPATH="$repo"
export GRAPHRAG_PROJECT_ROOT="$repo"
export RAGAS_DO_NOT_TRACK=true
export CUDA_VISIBLE_DEVICES=""
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false
# Recovery commands must remain available even when deploy/.env is malformed.
load_config=1
case "$action:${2:-}" in
  preview:*|frontend:*|build:*|status:*|stop:*|logs:*|doctor:*|apply-config:*|portfolio-check:*|offline-test:*|test:*|native:status|native:stop|native:logs)
    load_config=0 ;;
esac
if [[ "$load_config" == "1" && "${WORKBENCH_CONFIG_LOADED:-}" != "1" && -f "$repo/deploy/.env" ]]; then
  # The same pure data parser is used by the settings API. Never source a file.
  config_python="$python"
  exec "$config_python" -m workbench.configuration.launch -- bash "$repo/scripts/workbench.sh" "$@"
fi
unset WORKBENCH_CONFIG_LOADED
# Use a user-installed toolchain without changing system Node.
node_bin="${WORKBENCH_NODE_BIN:-$HOME/.local/share/graphrag-tools/node-v22.22.0-linux-x64/bin}"
if [[ -x "$node_bin/node" ]]; then export PATH="$node_bin:$PATH"; fi
if [[ "$action" == "frontend" || "$action" == "preview" ]]; then
  # This shared development host can exhaust inotify watches. Poll only the
  # frontend's watched files; callers can opt back into native watching.
  export CHOKIDAR_USEPOLLING="${CHOKIDAR_USEPOLLING:-true}"
  export CHOKIDAR_INTERVAL="${CHOKIDAR_INTERVAL:-1000}"
fi
python="${WORKBENCH_PYTHON:-$repo/.venv-workbench/bin/python}"
export GRAPHRAG_WORKBENCH_ROOT="${GRAPHRAG_WORKBENCH_ROOT:-$repo/workbench-data}"
if [[ $# -gt 0 ]]; then shift; fi
if [[ "$action" == "portfolio-check" || "$action" == "offline-test" || "$action" == "test" ]]; then
  export CUDA_VISIBLE_DEVICES="" WORKBENCH_OFFLINE=1
  export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false
fi
case "$action" in
  serve|worker|worker-ingestion|worker-query|worker-ragas|dispatch|bootstrap|migrate|checkpoints|integration|index|manage)
    "$python" -m scripts.check_specialized_environment ;;
esac
case "$action" in
  start|status|stop|restart|logs) exec "$python" -m workbench.service_control "$action" "$@" ;;
  native) exec "$python" -m workbench.native_control "$@" ;;
  doctor) exec "$python" -m workbench.doctor "$@" ;;
  bootstrap) exec "$python" -m workbench.bootstrap "$@" ;;
  apply-config) exec "$python" -m workbench.configuration.activation "$@" ;;
  tasks) exec "$python" -m workbench.task_cli "$@" ;;
  serve) exec "$python" -m uvicorn workbench.app:app --host 127.0.0.1 --port 8020 "$@" ;;
  init) exec "$python" -m graphrag init --root "$GRAPHRAG_WORKBENCH_ROOT" "$@" ;;
  index) exec "$python" -m graphrag index --root "$GRAPHRAG_WORKBENCH_ROOT" "$@" ;;
  preview) cd "$repo/web"; unset NEXT_PUBLIC_RAG_API_URL; export WORKBENCH_UI_PREVIEW=1; exec npm run dev -- "$@" ;;
  frontend) cd "$repo/web"; export RAG_API_PROXY_TARGET="${RAG_API_PROXY_TARGET:-http://127.0.0.1:8020}"; exec npm run dev -- "$@" ;;
  build) cd "$repo/web"; exec npm run build -- "$@" ;;
  portfolio-check) exec "$python" -m workbench.evaluation.agent_portfolio "${@:-examples/agent-demo/manifest.json}" ;;
  offline-test|test) exec "$python" -m pytest -c "$repo/workbench/pytest.ini" "$repo/workbench/tests" "$@" ;;
  model-check) exec "$python" -m scripts.check_rag_models "$@" ;;
  dataset-check) exec "$python" -m scripts.check_rag_dataset "$@" ;;
  lexical-preview) exec "$python" -m scripts.preview_enterprise_bm25 "$@" ;;
  evaluate) exec "$python" -m scripts.evaluate_rag "$@" ;;
  checkpoints) exec "$python" -m workbench.agent.checkpoints "$@" ;;
  migrate) exec "$python" -m alembic upgrade head "$@" ;;
  manage) exec "$python" -m workbench.manage "$@" ;;
  worker|worker-ingestion) exec "$python" -m workbench.workers.launch ingestion "$@" ;;
  worker-query) exec "$python" -m workbench.workers.launch query "$@" ;;
  worker-ragas) exec "$python" -m workbench.workers.launch ragas "$@" ;;
  dispatch) exec "$python" -m workbench.workers.dispatch "$@" ;;
  integration) exec "$python" -m pytest -c "$repo/workbench/pytest.ini" "$repo/workbench/integration_tests" "$@" ;;
  *) printf 'Usage: bash scripts/workbench.sh {doctor|bootstrap|apply-config|native|preview|start|status|stop|restart|logs|tasks|serve|init|index|frontend|build|test|offline-test|portfolio-check|migrate|manage|worker-ingestion|worker-query|worker-ragas|worker|dispatch|integration|checkpoints|model-check|dataset-check|lexical-preview|evaluate}\n' >&2; exit 2 ;;
esac
