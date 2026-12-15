#!/usr/bin/env bash
# Run the repo-pinned ruff on staged backend files. pre-commit passes paths
# relative to the repo root; ruff runs from backend.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mode="${1:-check}"
shift || true
files=()
for path in "$@"; do
  case "$path" in
    backend/*.py) files+=("${path#backend/}") ;;
  esac
done
if [[ ${#files[@]} -eq 0 ]]; then
  exit 0
fi
cd "$ROOT/backend"
if [[ "$mode" == "format" ]]; then
  exec uv run --frozen ruff format --force-exclude "${files[@]}"
fi
exec uv run --frozen ruff check --fix --force-exclude "${files[@]}"
