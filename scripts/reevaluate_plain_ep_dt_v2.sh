#!/usr/bin/env bash
set -euo pipefail
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
export PYTHONPATH="$repo_root"
export PREFECT_API_URL="${PREFECT_API_URL:-http://127.0.0.1:4200/api}"
exec "$repo_root/final/.venv_orchestration/bin/python" -m final.src.orchestration.reevaluate_v2 "$@"
