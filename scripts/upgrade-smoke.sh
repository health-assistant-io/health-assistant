#!/bin/bash
# N-1 -> N upgrade smoke for the release workflow (health: two image pins).
#
# Installs the previous stable release from its published GitHub assets, then
# runs the new bootstrap with the bundle built by this release and asserts the
# updater moved both pins, kept the rollback comments, and is idempotent.
#
# Usage:
#   scripts/upgrade-smoke.sh --previous-tag v0.11.2 --new-bundle /path/bundle.tar.gz [--port 18090] [--dir DIR]
#
# Needs Docker + Compose v2, gh (authenticated via GH_TOKEN in CI), and the new
# bundle's manifest.json + SHA256SUMS beside it. Never touches a real install.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREV=""; NEW=""; PORT=18090; DIR=""
usage() { sed -n '2,/^[^#]/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }
while [ "$#" -gt 0 ]; do
  case "$1" in
    --previous-tag) PREV="${2:?}"; shift 2 ;;
    --new-bundle) NEW="${2:?}"; shift 2 ;;
    --port) PORT="${2:?}"; shift 2 ;;
    --dir) DIR="${2:?}"; shift 2 ;;
    -h|--help) usage 0 ;;
    *) echo "unknown argument: $1" >&2; usage 2 ;;
  esac
done
[ -n "$PREV" ] && [ -n "$NEW" ] || usage 2
[ -f "$NEW" ] || { echo "new bundle not found: $NEW" >&2; exit 2; }
[ -f "$(dirname "$NEW")/manifest.json" ] || { echo "manifest.json must sit beside $NEW" >&2; exit 2; }

# Isolate this smoke from a developer stack using the default project.
export HA_COMPOSE_PROJECT="health-assistant-smoke-$$"

WORK="${DIR:-$(mktemp -d)}"
export NEURONECTION_STATE_DIR="$WORK/state"
INST="$WORK/install"
PREVDIR="$WORK/prev"
mkdir -p "$INST" "$PREVDIR"
cleanup() {
  if [ -f "$INST/docker/docker-compose.standalone.yml" ]; then
    ( cd "$INST" && docker compose -f docker/docker-compose.standalone.yml --env-file .env down -v >/dev/null 2>&1 || true )
  fi
  [ -n "$DIR" ] || rm -rf "$WORK"
}
trap cleanup EXIT

echo "==> Downloading $PREV"
gh release download "$PREV" --pattern 'health-compose-*.tar.gz' --pattern manifest.json --pattern SHA256SUMS --dir "$PREVDIR"
tar -xzf "$PREVDIR"/health-compose-*.tar.gz -C "$INST"
cp "$PREVDIR/manifest.json" "$INST/"

echo "==> Installing $PREV on port $PORT"
INSTALL_ARGS=(--http-port "$PORT")
if grep -q -- '--no-token' "$INST/scripts/install.sh"; then
  INSTALL_ARGS+=(--no-token)
fi
# A developer host may have redis/postgres ports busy; let the installer move
# them, then probe the port it actually chose.
if grep -q -- '--auto-ports' "$INST/scripts/install.sh"; then
  INSTALL_ARGS+=(--auto-ports)
fi
( cd "$INST" && bash scripts/install.sh "${INSTALL_ARGS[@]}" )
PORT="$(grep -m1 '^HTTP_PORT=' "$INST/.env" | cut -d= -f2-)"
[ -n "$PORT" ] || { echo "FAIL: install did not record HTTP_PORT" >&2; exit 1; }

# Health runs with HA_APP_ENV=production and TrustedHostMiddleware rejects a
# bare 127.0.0.1 Host; probe through the configured public host instead.
probe() { # PATH
  local path="$1" origin host
  origin="$(grep -m1 -E '^(APP_URL|FRONTEND_URL|HA_APP_URL)=' "$INST/.env" 2>/dev/null | cut -d= -f2- || true)"
  host="${origin#*://}"; host="${host%%/*}"; host="${host%%:*}"
  [ -n "$host" ] || host="localhost"
  curl -fsS -H "Host: $host" "http://127.0.0.1:$PORT$path" >/dev/null
}

echo "==> Waiting for the N-1 install to be ready before upgrading"
ready_ok=0
for _ in $(seq 1 90); do
  if probe /ready; then ready_ok=1; break; fi
  sleep 2
done
[ "$ready_ok" -eq 1 ] || { echo "FAIL: N-1 install never became ready" >&2; exit 1; }

echo "==> Upgrading to the bundle built by this release"
BACKUP_ALLOW_UNENCRYPTED=1 bash "$ROOT/scripts/bootstrap.sh" --upgrade --offline "$NEW" --dir "$INST"

echo "==> Verifying the pin moves"
grep -q '^# previous HA_BACKEND_IMAGE' "$INST/.env" \
  || { echo "FAIL: no previous backend-pin comment in .env" >&2; exit 1; }
grep -q '^# previous HA_FRONTEND_IMAGE' "$INST/.env" \
  || { echo "FAIL: no previous frontend-pin comment in .env" >&2; exit 1; }
NEW_BACKEND="$(grep '^HA_BACKEND_IMAGE=' "$INST/.env" | tail -1 | cut -d= -f2-)"
NEW_FRONTEND="$(grep '^HA_FRONTEND_IMAGE=' "$INST/.env" | tail -1 | cut -d= -f2-)"
EXPECTED_BACKEND="$(sed -n 's/.*"backend"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$(dirname "$NEW")/manifest.json" | head -1)"
EXPECTED_FRONTEND="$(sed -n 's/.*"frontend"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$(dirname "$NEW")/manifest.json" | head -1)"
[ "$NEW_BACKEND" = "$EXPECTED_BACKEND" ] \
  || { echo "FAIL: backend pin is '$NEW_BACKEND', expected '$EXPECTED_BACKEND'" >&2; exit 1; }
[ "$NEW_FRONTEND" = "$EXPECTED_FRONTEND" ] \
  || { echo "FAIL: frontend pin is '$NEW_FRONTEND', expected '$EXPECTED_FRONTEND'" >&2; exit 1; }
probe /health
probe /ready

[ -f "$WORK/state/health/install.json" ] \
  && grep -q "\"dir\":\"$INST\"" "$WORK/state/health/install.json" \
  || { echo "FAIL: install state not written for $INST" >&2; exit 1; }

echo "==> The new release's backup runs (lock + archive path)"
( cd "$INST" && BACKUP_ALLOW_UNENCRYPTED=1 bash scripts/backup.sh "$WORK/backup-check" ) >/dev/null \
  || { echo "FAIL: the upgraded tree's backup.sh failed" >&2; exit 1; }
[ -n "$(ls -1 "$WORK"/backup-check/*.tar.gz* 2>/dev/null)" ] \
  || { echo "FAIL: backup.sh produced no archive" >&2; exit 1; }

echo "==> Idempotent second upgrade"
bash "$ROOT/scripts/bootstrap.sh" --upgrade --offline "$NEW" --dir "$INST" --no-backup
probe /health

echo "upgrade smoke: OK ($PREV -> $(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$(dirname "$NEW")/manifest.json" | head -1))"
