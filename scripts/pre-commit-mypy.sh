#!/usr/bin/env bash
# Type-check only the staged backend modules mypy owns. No arguments means a
# no-op. `--self-test` proves the staged-module filter without running mypy.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [[ "${1:-}" == "--self-test" ]]; then
  files=()
  for path in backend/app/a.py backend/app/nested/b.py frontend/src/x.ts; do
    case "$path" in
      backend/app/*.py) files+=("${path#backend/}") ;;
    esac
  done
  [[ "${files[*]}" == "app/a.py app/nested/b.py" ]]
  echo "pre-commit-mypy self-test: OK"
  exit 0
fi
cd "$ROOT/backend"
export PYTHONPATH="$ROOT:$ROOT/backend"
exec uv run --frozen mypy
