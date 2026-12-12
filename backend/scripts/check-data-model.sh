#!/usr/bin/env bash
# The family data-model gate lives at the repository root. This wrapper keeps
# the backend-cwd acceptance command working without a second vendored copy.
set -euo pipefail
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
exec bash "$repo_root/scripts/check-data-model.sh" "$@"
