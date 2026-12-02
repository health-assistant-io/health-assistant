#!/bin/bash
# upgrade-smoke.sh — N-1 -> N upgrade smoke for the family installer (plan 231).
#
# Product-neutral: every product fact is read from installer.json at runtime
# (product, bundlePrefix, defaultPort, healthPath, readyPath, envFile,
# imageKeys, installFlags). This file is generated/vendored by
# dev/scripts/sync-installer.sh; edit the dev template, never a product copy.
#
# Installs the previous stable release from its published GitHub assets, then
# runs the new bootstrap with the bundle built by this release and asserts the
# updater moved every image pin, kept the rollback comments, wrote install
# state, produced a backup archive, and is idempotent.
#
# Usage:
#   scripts/upgrade-smoke.sh --previous-tag v1.2.3 --new-bundle /path/bundle.tar.gz \
#       [--port PORT] [--dir DIR]
#
# Needs Docker + Compose v2, gh (authenticated via GH_TOKEN in CI), curl, and
# the new bundle's manifest.json + SHA256SUMS beside it. Never touches a real
# install: the state dir and the Compose project are both per-run.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PREV=""; NEW=""; PORT=""; DIR=""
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
NEW_MANIFEST="$(dirname "$NEW")/manifest.json"
[ -f "$NEW_MANIFEST" ] || { echo "manifest.json must sit beside $NEW" >&2; exit 2; }

CONFIG="$ROOT/installer.json"
[ -f "$CONFIG" ] || { echo "installer.json not found at $CONFIG" >&2; exit 2; }

# ── product facts come from installer.json, never from this script ──────────
load_config() { # CONFIG -> KEY<TAB>VALUE lines
  python3 - "$1" <<'PY'
import json
import sys

try:
    cfg = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError) as exc:
    sys.exit(f"cannot read installer config {sys.argv[1]}: {exc}")

values = {
    "PRODUCT": cfg.get("product", ""),
    "BUNDLE_PREFIX": cfg.get("bundlePrefix", ""),
    "DEFAULT_PORT": cfg.get("defaultPort", ""),
    "HEALTH_PATH": cfg.get("healthPath") or "",
    "READY_PATH": cfg.get("readyPath") or "",
    "ENV_FILE": cfg.get("envFile", ".env"),
    "IMAGE_KEYS": " ".join(cfg.get("imageKeys", [])),
    "INSTALL_FLAGS": " ".join(cfg.get("installFlags", [])),
}
for key, value in values.items():
    print(f"{key}\t{value}")
PY
}

apply_config() { # CONFIG
  local key value
  while IFS=$'\t' read -r key value; do
    case "$key" in
      PRODUCT) PRODUCT="$value" ;;
      BUNDLE_PREFIX) BUNDLE_PREFIX="$value" ;;
      DEFAULT_PORT) DEFAULT_PORT="$value" ;;
      HEALTH_PATH) HEALTH_PATH="$value" ;;
      READY_PATH) READY_PATH="$value" ;;
      ENV_FILE) ENV_FILE="$value" ;;
      IMAGE_KEYS) IMAGE_KEYS="$value" ;;
      INSTALL_FLAGS) INSTALL_FLAGS="$value" ;;
    esac
  done < <(load_config "$1")
}

PRODUCT=""; BUNDLE_PREFIX=""; DEFAULT_PORT=""; HEALTH_PATH=""; READY_PATH=""
ENV_FILE=""; IMAGE_KEYS=""; INSTALL_FLAGS=""
apply_config "$CONFIG"
for required in PRODUCT BUNDLE_PREFIX DEFAULT_PORT ENV_FILE IMAGE_KEYS; do
  [ -n "${!required}" ] || { echo "FAIL: installer.json is missing $required" >&2; exit 2; }
done
PORT="${PORT:-$DEFAULT_PORT}"

WORK="${DIR:-$(mktemp -d)}"
export NEURONECTION_STATE_DIR="$WORK/state"
INST="$WORK/install"
PREVDIR="$WORK/prev"
mkdir -p "$INST" "$PREVDIR"

# Isolate this smoke from a developer stack using the default project. The
# four family names are harmless for the products that do not read them.
SMOKE_PROJECT="${PRODUCT}-smoke-$$"
export COMPOSE_PROJECT_NAME="$SMOKE_PROJECT"
export CAREER_COMPOSE_PROJECT="$SMOKE_PROJECT"
export STUDY_COMPOSE_PROJECT="$SMOKE_PROJECT"
export SA_COMPOSE_PROJECT="$SMOKE_PROJECT"
export HA_COMPOSE_PROJECT="$SMOKE_PROJECT"

# The N-1 tree predates the root .env contract: it may have recorded its env
# at the root or under the legacy docker/ path. The new installer.json (.env)
# must not be used to read the N-1 tree; resolve the tree's own file instead.
RESOLVED_ENV=""
resolve_tree_env() {
  if [ -f "$INST/.env" ]; then
    printf '%s' "$INST/.env"
  elif [ -f "$INST/docker/.env" ]; then
    printf '%s' "$INST/docker/.env"
  fi
}

cleanup() {
  if [ -f "$INST/docker/docker-compose.standalone.yml" ]; then
    ( cd "$INST" && docker compose -f docker/docker-compose.standalone.yml \
        --env-file "${RESOLVED_ENV:-$INST/$ENV_FILE}" down -v >/dev/null 2>&1 || true )
  fi
  [ -n "$DIR" ] || rm -rf "$WORK"
}
trap cleanup EXIT

echo "==> Downloading $PREV"
gh release download "$PREV" --pattern "${BUNDLE_PREFIX}-*.tar.gz" \
  --pattern manifest.json --pattern SHA256SUMS --dir "$PREVDIR"
BUNDLE="$(find "$PREVDIR" -maxdepth 1 -name "${BUNDLE_PREFIX}-*.tar.gz" -print -quit)"
[ -n "$BUNDLE" ] || { echo "FAIL: no ${BUNDLE_PREFIX}-*.tar.gz asset in $PREV" >&2; exit 2; }
tar -xzf "$BUNDLE" -C "$INST"
cp "$PREVDIR/manifest.json" "$INST/"

# The N-1 tree's install.sh is what runs; read its flags, falling back to the
# repo config when the older release predates a flag list.
if [ -f "$INST/installer.json" ]; then
  N1_FLAGS="$(python3 - "$INST/installer.json" <<'PY' || true
import json
import sys

cfg = json.load(open(sys.argv[1], encoding="utf-8"))
print(" ".join(cfg.get("installFlags", [])))
PY
)"
  [ -n "$N1_FLAGS" ] && INSTALL_FLAGS="$N1_FLAGS"
fi

contains_flag() { # flag
  case " $INSTALL_FLAGS " in
    *" $1 "*) return 0 ;;
    *) return 1 ;;
  esac
}

echo "==> Installing $PREV on port $PORT"
INSTALL_ARGS=(--http-port "$PORT")
contains_flag no-token && INSTALL_ARGS+=(--no-token)
contains_flag no-integrations && INSTALL_ARGS+=(--no-integrations)
contains_flag auto-ports && INSTALL_ARGS+=(--auto-ports)
( cd "$INST" && bash scripts/install.sh "${INSTALL_ARGS[@]}" )
# The N-1 tree's env file is resolved from that tree, not from the new
# installer.json: root .env when present, else the legacy file under $INST/.
RESOLVED_ENV="$(resolve_tree_env)"
[ -n "$RESOLVED_ENV" ] \
  || { echo "FAIL: the N-1 install recorded no env file at $INST/.env or $INST/docker/.env" >&2; exit 1; }
# auto-ports may move the HTTP port; probe the one actually recorded.
RECORDED_PORT="$(grep -m1 '^HTTP_PORT=' "$RESOLVED_ENV" || true)"
RECORDED_PORT="${RECORDED_PORT#*=}"
[ -n "$RECORDED_PORT" ] \
  || { echo "FAIL: install did not record HTTP_PORT in $RESOLVED_ENV" >&2; exit 1; }
PORT="$RECORDED_PORT"

# Host-aware probe: a production install may reject a bare 127.0.0.1 Host, so
# send the configured public host when the env names one.
probe() { # path
  local path="$1" origin host
  origin="$(grep -m1 -E '^(APP_URL|FRONTEND_URL|[A-Z0-9_]+_APP_URL)=' "$RESOLVED_ENV" || true)"
  origin="${origin#*=}"
  if [ -n "$origin" ]; then
    host="${origin#*://}"; host="${host%%/*}"; host="${host%%:*}"
    curl -fsS -H "Host: $host" "http://127.0.0.1:$PORT$path" >/dev/null
  else
    curl -fsS "http://127.0.0.1:$PORT$path" >/dev/null
  fi
}

wait_ready() {
  local path="$READY_PATH" i
  [ -n "$path" ] || path="$HEALTH_PATH"
  [ -n "$path" ] || return 0
  for ((i = 0; i < 90; i++)); do
    probe "$path" && return 0
    sleep 2
  done
  return 1
}

probe_paths() {
  [ -n "$HEALTH_PATH" ] && probe "$HEALTH_PATH"
  [ -n "$READY_PATH" ] && probe "$READY_PATH"
  return 0
}

echo "==> Waiting for the N-1 install to be ready before upgrading"
wait_ready || { echo "FAIL: N-1 install never became ready" >&2; exit 1; }

echo "==> Upgrading to the bundle built by this release"
BACKUP_ALLOW_UNENCRYPTED=1 bash "$ROOT/scripts/bootstrap.sh" \
  --upgrade --offline "$NEW" --dir "$INST"

echo "==> Verifying the legacy env migrated to the root .env"
[ -f "$INST/.env" ] \
  || { echo "FAIL: the upgrade did not create $INST/.env — the root .env is canonical in contract v2, so migration did not happen." >&2; exit 1; }
[ ! -e "$INST/docker/.env" ] \
  || { echo "FAIL: the legacy $INST/docker/.env still exists after the upgrade — migration did not run." >&2; exit 1; }
RESOLVED_ENV="$INST/.env"

echo "==> Verifying every image pin moved"
manifest_image() { # key
  python3 - "$NEW_MANIFEST" "$1" <<'PY'
import json
import sys

man = json.load(open(sys.argv[1], encoding="utf-8"))
print(man.get("images", {}).get(sys.argv[2], ""))
PY
}
read -r -a IMAGE_KEY_ARR <<< "$IMAGE_KEYS"
ENV_PATH="$INST/$ENV_FILE"
for key in "${IMAGE_KEY_ARR[@]}"; do
  REF="$(manifest_image "$key")"
  [ -n "$REF" ] || { echo "FAIL: new manifest has no image '$key'" >&2; exit 1; }
  grep -Fq -- "$REF" "$ENV_PATH" \
    || { echo "FAIL: new pin '$key' ($REF) is not in $ENV_FILE" >&2; exit 1; }
done
PREV_COMMENTS="$(grep -c '^# previous ' "$ENV_PATH" || true)"
[ "${PREV_COMMENTS:-0}" -ge "${#IMAGE_KEY_ARR[@]}" ] \
  || { echo "FAIL: expected >= ${#IMAGE_KEY_ARR[@]} '# previous ' comments in $ENV_FILE, found $PREV_COMMENTS" >&2; exit 1; }
probe_paths

echo "==> Verifying install state under NEURONECTION_STATE_DIR"
STATE_FILE="$NEURONECTION_STATE_DIR/$PRODUCT/install.json"
[ -f "$STATE_FILE" ] \
  || { echo "FAIL: install state not written at $STATE_FILE" >&2; exit 1; }
# Schema v2 names installDir/httpPort; an unversioned/older file names `dir`.
# The reader accepts both, but the upgraded tree must have written v2.
if ! python3 - "$STATE_FILE" "$INST" "$PRODUCT" "$PORT" <<'PY'
import json
import sys

path, install, product, port = sys.argv[1:5]
try:
    state = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError) as exc:
    sys.exit(f"install state is unreadable: {exc}")
if state.get("schemaVersion") != 2:
    sys.exit(f"install state schemaVersion is {state.get('schemaVersion')!r}, expected 2")
recorded = state.get("installDir") or state.get("dir")
if recorded != install:
    sys.exit(f"install state does not name {install} (got {recorded!r})")
if state.get("product") != product:
    sys.exit(f"install state product is {state.get('product')!r}, expected {product!r}")
if str(state.get("httpPort")) != str(port):
    sys.exit(f"install state httpPort is {state.get('httpPort')!r}, expected {port!r}")
for field in ("contractVersion", "installedAt"):
    if not state.get(field):
        sys.exit(f"install state is missing {field}")
PY
then
  echo "FAIL: install state at $STATE_FILE does not match the v2 contract" >&2
  exit 1
fi

echo "==> The new release's backup runs (lock + archive path)"
( cd "$INST" && BACKUP_ALLOW_UNENCRYPTED=1 bash scripts/backup.sh "$WORK/backup-check" ) >/dev/null \
  || { echo "FAIL: the upgraded tree's backup.sh failed" >&2; exit 1; }
ARCHIVE="$(find "$WORK/backup-check" -maxdepth 1 -type f -name '*.tar.gz*' -print -quit 2>/dev/null || true)"
[ -n "$ARCHIVE" ] || { echo "FAIL: backup.sh produced no archive" >&2; exit 1; }

echo "==> Idempotent second upgrade"
BACKUP_ALLOW_UNENCRYPTED=1 bash "$ROOT/scripts/bootstrap.sh" \
  --upgrade --offline "$NEW" --dir "$INST" --no-backup
probe_paths

VERSION="$(python3 - "$NEW_MANIFEST" <<'PY'
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8")).get("version", ""))
PY
)"
echo "upgrade smoke: OK ($PREV -> $VERSION)"
