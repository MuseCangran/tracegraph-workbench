#!/usr/bin/env bash
# Fixed 122-source/20-case harness batch. Default preflight makes zero model calls.
set -euo pipefail
umask 077
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"
export CUDA_VISIBLE_DEVICES='' NVIDIA_VISIBLE_DEVICES=void
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export TOKENIZERS_PARALLELISM=false RAGAS_DO_NOT_TRACK=true LANGSMITH_TRACING=false
export GRAPHRAG_PROJECT_ROOT="$repo" PYTHONPATH="$repo"
pilot_python="${WORKBENCH_PYTHON:-$repo/.venv-workbench/bin/python}"
exec "$pilot_python" -m workbench.configuration.launch -- "$pilot_python" -m workbench.evaluation.harness_v5_launch "$@"
