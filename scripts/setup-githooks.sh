#!/usr/bin/env bash
# Opt-in: point this worktree at the reviewed local hooks. The path is stored
# worktree-locally (extensions.worktreeConfig), so another worktree sharing the
# clone keeps its own hooks.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
git -C "$ROOT" config extensions.worktreeConfig true
git -C "$ROOT" config --worktree core.hooksPath scripts/githooks
chmod +x "$ROOT/scripts/githooks/"*
echo "core.hooksPath -> scripts/githooks (worktree-local, opt-in)"
