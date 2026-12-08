#!/usr/bin/env bash
# CPU-only local orchestration; all model inference is remote SiliconFlow HTTPS.
# No GPU commands, local inference servers, service restarts or process signals.
# Quality rerun: --rerun-from BASELINE --run-label quality-v2 --revision-map MAP
# Omit --execute for an offline source-hash/selection plan. Repeat the exact
# execute command to resume the same run; never use a new label to recover it.
set -euo pipefail
umask 077
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
export CUDA_VISIBLE_DEVICES='' NVIDIA_VISIBLE_DEVICES=void
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export TOKENIZERS_PARALLELISM=false RAGAS_DO_NOT_TRACK=true LANGSMITH_TRACING=false
export GRAPHRAG_PROJECT_ROOT="$repo" PYTHONPATH="$repo"
pilot_python="${WORKBENCH_PYTHON:-$HOME/anaconda3/envs/graphrag-ragas/bin/python}"
exec nice -n 10 "$pilot_python" -m workbench.configuration.launch -- "$pilot_python" -m workbench.evaluation.pilot "$@"
