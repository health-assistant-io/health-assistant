#!/bin/bash
# upgrade-smoke.sh — N-1 -> N upgrade smoke for the family installer (plan 231).
#
# Product-neutral: every product fact is read from installer.json at runtime
# (product, bundlePrefix, defaultPort, healthPath, readyPath, envFile,
# imageKeys, installFlags). This file is generated/vendored by
# the family sync; edit the template, never a product copy.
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

# verify_release_assets DIR BUNDLE_NAME -> 0 only when the downloaded bundle
# and manifest.json match their own SHA256SUMS lines and the manifest's
# bundle.sha256 equals the bundle digest. A release SHA256SUMS also lists the
# bootstrap assets, which this smoke does not download: those lines are
# unrelated and ignored, but a missing bundle or manifest line is a failure.
verify_release_assets() {
  local dir="$1" bundle_name="$2"
  local sums="$dir/SHA256SUMS" manifest="$dir/manifest.json"
  local bundle="$dir/$bundle_name"
  [ -f "$sums" ] || { echo "FAIL: no SHA256SUMS in $dir" >&2; return 2; }
  [ -f "$manifest" ] || { echo "FAIL: no manifest.json in $dir" >&2; return 2; }
  [ -f "$bundle" ] || { echo "FAIL: bundle not found: $bundle" >&2; return 2; }

  local bundle_sha manifest_sha sums_bundle sums_manifest manifest_bundle
  bundle_sha="$(sha256sum "$bundle" | cut -d' ' -f1)"
  manifest_sha="$(sha256sum "$manifest" | cut -d' ' -f1)"

  sums_bundle="$(awk -v f="$bundle_name" '$2 == f || $2 == "./" f {print $1; exit}' "$sums")"
  [ -n "$sums_bundle" ] \
    || { echo "FAIL: SHA256SUMS has no entry for $bundle_name — refusing an unverified bundle." >&2; return 2; }
  [ "$bundle_sha" = "$sums_bundle" ] \
    || { echo "FAIL: SHA-256 mismatch for $bundle_name (SHA256SUMS says $sums_bundle) — refusing." >&2; return 2; }

  sums_manifest="$(awk '$2 == "manifest.json" || $2 == "./manifest.json" {print $1; exit}' "$sums")"
  [ -n "$sums_manifest" ] \
    || { echo "FAIL: SHA256SUMS has no entry for manifest.json — refusing an unverified manifest." >&2; return 2; }
  [ "$manifest_sha" = "$sums_manifest" ] \
    || { echo "FAIL: SHA-256 mismatch for manifest.json — refusing an unverified manifest." >&2; return 2; }

  # Second gate: the manifest's own bundle.sha256 must agree with the bytes.
  manifest_bundle="$(python3 - "$manifest" <<'PY'
import json
import sys
print(json.load(open(sys.argv[1], encoding="utf-8")).get("bundle", {}).get("sha256", ""))
PY
)"
  [ -n "$manifest_bundle" ] \
    || { echo "FAIL: manifest is missing bundle.sha256 — refusing an unverified manifest." >&2; return 2; }
  [ "$manifest_bundle" = "$bundle_sha" ] \
    || { echo "FAIL: manifest bundle.sha256 does not match the downloaded bundle — refusing." >&2; return 2; }
  return 0
}

# Test seam: the checker's self-test sources this file to exercise
# verify_release_assets without running the smoke. Never set it in CI.
if [ "${UPGRADE_SMOKE_LIBRARY:-0}" = "1" ]; then
  return 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# safe_tar_extract is the shared extraction guard used for the N-1 bundle.
# lib-family.sh defines functions only and has no side effects when sourced.
# shellcheck source=lib-family.sh
# shellcheck disable=SC1091  # source is resolved at runtime from $ROOT/scripts
. "$ROOT/scripts/lib-family.sh"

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

# The N-1 tree predates the root .env contract: an older install may have
# recorded its env at the root or under the legacy docker/ path. Health never
# has a legacy docker/.env (PHI isolation), so it resolves the root .env only.
# The new installer.json (.env) must not be used to read the N-1 tree.
RESOLVED_ENV=""
resolve_tree_env() {
  if [ -f "$INST/.env" ]; then
    printf '%s' "$INST/.env"
  elif [ "$PRODUCT" != "health" ] && [ -f "$INST/docker/.env" ]; then  # PHI: health has no legacy env
    printf '%s' "$INST/docker/.env"
  fi
}

cleanup() {
  if [ -f "$INST/docker/docker-compose.standalone.yml" ]; then
    # After the upgrade tree swap the N-1 env path may be gone. Prefer the
    # canonical root .env, then the N-1 legacy path, then the configured name.
    local env_arg
    if [ -f "$INST/.env" ]; then
      env_arg="$INST/.env"
    elif [ -f "$INST/docker/.env" ]; then
      env_arg="$INST/docker/.env"
    else
      env_arg="$ENV_FILE"
    fi
    ( cd "$INST" && docker compose -f docker/docker-compose.standalone.yml \
        --env-file "$env_arg" down -v >/dev/null 2>&1 || true )
  fi
  [ -n "$DIR" ] || rm -rf "$WORK"
}
trap cleanup EXIT

echo "==> Downloading $PREV"
gh release download "$PREV" --pattern "${BUNDLE_PREFIX}-*.tar.gz" \
  --pattern manifest.json --pattern SHA256SUMS --dir "$PREVDIR"
BUNDLE="$(find "$PREVDIR" -maxdepth 1 -name "${BUNDLE_PREFIX}-*.tar.gz" -print -quit)"
[ -n "$BUNDLE" ] || { echo "FAIL: no ${BUNDLE_PREFIX}-*.tar.gz asset in $PREV" >&2; exit 2; }
# Verify the downloaded N-1 assets before extracting anything. SHA256SUMS
# also lists the bootstrap assets (not downloaded here); only the bundle and
# manifest lines are required and checked.
verify_release_assets "$PREVDIR" "$(basename "$BUNDLE")" \
  || { echo "FAIL: the N-1 release assets failed verification — nothing was extracted." >&2; exit 2; }
safe_tar_extract "$BUNDLE" "$INST" \
  || { echo "FAIL: the N-1 bundle failed the extraction guard — nothing was extracted." >&2; exit 2; }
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
if [ -z "$RESOLVED_ENV" ]; then
  if [ "$PRODUCT" = "health" ]; then  # PHI: health never uses docker/.env
    echo "FAIL: the N-1 health install recorded no root .env at $INST/.env (PHI: health never uses docker/.env)." >&2
  else
    echo "FAIL: the N-1 install recorded no env file at $INST/.env or $INST/docker/.env" >&2
  fi
  exit 1
fi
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

# Health must never read or copy a stray legacy docker/.env (PHI isolation).
# Plant one in the N-1 tree and require it to survive untouched in the
# previous tree only.
HEALTH_STRAY_SHA=""
if [ "$PRODUCT" = "health" ]; then  # PHI: health never uses docker/.env
  mkdir -p "$INST/docker"
  printf 'SENTINEL=stray-health-legacy\n' > "$INST/docker/.env"
  HEALTH_STRAY_SHA="$(sha256sum "$INST/docker/.env" | cut -d' ' -f1)"
fi

# Verify the new release's bundle + manifest against its sibling SHA256SUMS
# and the manifest bundle.sha256 before the bootstrap is allowed to upgrade.
NEWDIR="$(dirname "$NEW")"
verify_release_assets "$NEWDIR" "$(basename "$NEW")" \
  || { echo "FAIL: the new release assets failed verification — nothing was upgraded." >&2; exit 2; }

echo "==> Upgrading to the bundle built by this release"
# Pipe the bootstrap exactly as the public one-liner does. The backup child
# must never consume the remaining script from stdin (the silent-stop bug).
export BACKUP_ALLOW_UNENCRYPTED=1
cat "$ROOT/scripts/bootstrap.sh" | bash -s -- --upgrade --offline "$NEW" --dir "$INST"

echo "==> Verifying the legacy env migrated to the root .env"
[ -f "$INST/.env" ] \
  || { echo "FAIL: the upgrade did not create $INST/.env — the root .env is canonical in contract v2, so migration did not happen." >&2; exit 1; }
if [ "$PRODUCT" != "health" ]; then  # PHI: health has no legacy env
  [ ! -e "$INST/docker/.env" ] \
    || { echo "FAIL: the legacy $INST/docker/.env still exists after the upgrade — migration did not run." >&2; exit 1; }
else
  [ ! -e "$INST/docker/.env" ] \
    || { echo "FAIL: health copied a stray docker/.env into the live tree — PHI: health never reads or migrates it." >&2; exit 1; }
  [ -f "$INST.old/docker/.env" ] \
    || { echo "FAIL: the previous tree lost the stray docker/.env — health must leave it untouched (PHI isolation)." >&2; exit 1; }
  [ "$(sha256sum "$INST.old/docker/.env" | cut -d' ' -f1)" = "$HEALTH_STRAY_SHA" ] \
    || { echo "FAIL: health modified the stray docker/.env in the previous tree (PHI isolation)." >&2; exit 1; }
fi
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
cat "$ROOT/scripts/bootstrap.sh" | bash -s -- --upgrade --offline "$NEW" --dir "$INST" --no-backup
probe_paths

VERSION="$(python3 - "$NEW_MANIFEST" <<'PY'
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8")).get("version", ""))
PY
)"
echo "upgrade smoke: OK ($PREV -> $VERSION)"
