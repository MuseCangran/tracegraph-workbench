#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

config_dir=deploy
project=tracegraph
overlay=()
case "${1:-}" in
  --dev)
    overlay=(-f deploy/compose.dev.yaml)
    shift ;;
  --demo)
    config_dir=deploy/demo
    project=tracegraph-demo
    overlay=(-f deploy/compose.demo.yaml)
    export WORKBENCH_CONFIG_DIR="$PWD/$config_dir" WORKBENCH_ENV_FILE="$PWD/$config_dir/.env"
    export WORKBENCH_API_PORT="${WORKBENCH_API_PORT:-8021}"
    export WORKBENCH_POSTGRES_PORT="${WORKBENCH_POSTGRES_PORT:-25433}" WORKBENCH_REDIS_PORT="${WORKBENCH_REDIS_PORT:-26380}"
    export WORKBENCH_NEO4J_HTTP_PORT="${WORKBENCH_NEO4J_HTTP_PORT:-27475}" WORKBENCH_NEO4J_BOLT_PORT="${WORKBENCH_NEO4J_BOLT_PORT:-27688}"
    shift ;;
esac
config_file="$config_dir/.env"

if [[ "${1:-}" == "init" ]]; then
  if [[ -f "$config_file" ]]; then
    printf 'Using existing %s.\n' "$config_file"
    exit 0
  fi
  postgres_password=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
  neo4j_password=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
  config=$(mktemp "$config_file.XXXXXXXX")
  trap 'unlink "$config"' EXIT
  sed -e "s/replace-with-random-password/$postgres_password/g" \
      -e "s/replace-with-another-random-password/$neo4j_password/g" \
      "$config_file.example" > "$config"
  ln "$config" "$config_file"
  printf 'Created %s with local database passwords.\n' "$config_file"
  exit 0
fi

if [[ ! -f "$config_file" ]]; then
  printf 'Create %s first using the init command for this mode.\n' "$config_file" >&2
  exit 1
fi

export WORKBENCH_UID="${WORKBENCH_UID:-$(id -u)}" WORKBENCH_GID="${WORKBENCH_GID:-$(id -g)}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-$project}"
export WORKBENCH_DATA_ROOT="${WORKBENCH_DATA_ROOT:-application-data}"
compose=(docker compose --env-file "$config_file" --profile graph
  -f deploy/compose.yaml -f deploy/compose.app.yaml "${overlay[@]}")
if [[ "${1:-}" == "test" ]]; then
  shift
  exec "${compose[@]}" exec -T api env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 WORKBENCH_PYTHON=/usr/local/bin/python \
    WORKBENCH_DATABASE_URL=postgresql+psycopg://offline:offline@127.0.0.1:1/offline \
    bash scripts/workbench.sh offline-test -p no:cacheprovider "$@"
fi
exec "${compose[@]}" "$@"
