#!/usr/bin/env bash
# shellcheck disable=SC2034,SC1091,SC2015,SC2153  # API globals, sourced harness and assertion idiom

# Health Assistant — installer self-test (the family installer contract wall)
#
# Exercises the bundle installer (scripts/install.sh), the updater
# (scripts/update.sh + the update-docker.sh alias), the bundle builder
# (scripts/build-deploy-bundle.sh) and the generated bootstrap
# (scripts/bootstrap.sh — the bundle flow, fail-closed) against a fake
# `docker`/`curl` (no daemon, no images, no network) plus a real bound socket
# for the port-conflict cases. Covers the contract flags, the per-slot image
# pins (manifest / --image KEY=REF / --image-tag), the :latest refusal, the
# image assert, the port pre-flight (exit 4), --auto-ports, --reset, the
# /health + /ready waits, the setup-token rules (printed once, --no-token,
# .env 0600), every operator script's --help header, the shared lib-family
# runtime (source order + PROJECT_FALLBACK) and the source-free contract-v2
# bundle shape (scripts/lib-family.sh, manifest contractVersion 2).
#
# The shared sandbox/runner/shims/assertions live in
# scripts/selftest-harness.sh (plan 231 §2.1, API v1). This file keeps every
# health case and label inline and supplies only the product hooks; it never
# generates suites.
#
# Usage:
#   bash scripts/install.selftest.sh          # run every case
#   bash scripts/install.selftest.sh -v       # also print each command's output
#
# Exit: 0 all cases pass, 1 at least one failed.

set -u


HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CORE="$(cd "$HERE/.." && pwd)"

HARNESS_PRODUCT="health"
HARNESS_CORE="$CORE"
# shellcheck source=scripts/selftest-harness.sh
. "$HERE/selftest-harness.sh"
[ "${HARNESS_API_VERSION:-}" = "1" ] \
    || { echo "selftest-harness.sh API v1 is required (got: ${HARNESS_API_VERSION:-unset})" >&2; exit 1; }

VERBOSE=0
[ "${1:-}" = "-v" ] && VERBOSE=1

command -v python3 >/dev/null 2>&1 || { echo "python3 is required for the selftest" >&2; exit 1; }
command -v openssl >/dev/null 2>&1 || { echo "openssl is required for the selftest (VAPID key generation)" >&2; exit 1; }

# ── pins and ports ───────────────────────────────────────────────────────────
A64="$(printf 'a%.0s' $(seq 1 64))"
B64="$(printf 'b%.0s' $(seq 1 64))"
C64="$(printf 'c%.0s' $(seq 1 64))"
D64="$(printf 'd%.0s' $(seq 1 64))"
BACKEND_REPO="ghcr.io/health-assistant-io/health-assistant/health-assistant-backend"
FRONTEND_REPO="ghcr.io/health-assistant-io/health-assistant/health-assistant-frontend"
BACKEND_PIN="${BACKEND_REPO}:0.10.3@sha256:${A64}"
FRONTEND_PIN="${FRONTEND_REPO}:0.10.3@sha256:${B64}"
OLD_BACKEND_PIN="${BACKEND_REPO}:0.10.2@sha256:${C64}"
OLD_FRONTEND_PIN="${FRONTEND_REPO}:0.10.2@sha256:${D64}"
SANDBOX_VERSION="0.10.3"

# The sandbox's postgres publishes a loopback port for the port pre-flight.
PG_PORT="$(harness_free_port)"

# ── product hooks (defined after sourcing, before harness_begin) ────────────
product_pins() {
    HARNESS_PIN="$BACKEND_PIN"
    HARNESS_VERSION="$SANDBOX_VERSION"
}

# The health sandbox: harness_new_sandbox copies the REAL install/update/lib
# scripts, installer.json and .env.example; this writes the health compose
# model (two image slots + postgres), the release manifest (contractVersion 2),
# the rendered-compose fixture and the healthy-backend container fixture. The
# per-sandbox pins come from the new_sandbox wrapper (NBIMG/NFIMG). It must not
# write to stdout.
product_sandbox() { # DIR PORT
    local DIR="$1" port="$2"
    local bimg="${NBIMG:-$BACKEND_PIN}" fimg="${NFIMG:-$FRONTEND_PIN}"
    cat > "$DIR/docker/docker-compose.standalone.yml" <<YAML
services:
  nginx:
    image: nginx:1.30.6-alpine
    ports:
      - "\${HTTP_BIND:-127.0.0.1}:\${HTTP_PORT:-$port}:80"
  postgres:
    image: timescale/timescaledb:2.32.0-pg16
    ports:
      - "127.0.0.1:\${POSTGRES_PORT:-$PG_PORT}:5432"
  migrate: {image: "$bimg"}
  backend: {image: "$bimg"}
  worker: {image: "$bimg"}
  beat: {image: "$bimg"}
  flower: {image: "$bimg"}
  frontend: {image: "$fimg"}
YAML
    cat > "$DIR/manifest.json" <<JSON
{
  "schemaVersion": 2,
  "product": "health",
  "version": "$HARNESS_VERSION",
  "tag": "v$HARNESS_VERSION",
  "contractVersion": "2",
  "images": {
    "backend": "$bimg",
    "frontend": "$fimg"
  }
}
JSON
    cat > "$DIR/fixtures/compose.json" <<JSON
{"name": "health-assistant", "services": {
  "nginx": {"image": "nginx:1.30.6-alpine", "ports": [{"published": "$port", "target": 80}]},
  "postgres": {"image": "timescale/timescaledb:2.32.0-pg16", "ports": [{"published": "$PG_PORT", "target": 5432}]},
  "migrate": {"image": "$bimg"},
  "backend": {"image": "$bimg"},
  "worker": {"image": "$bimg"},
  "beat": {"image": "$bimg"},
  "flower": {"image": "$bimg"},
  "frontend": {"image": "$fimg"}
}}
JSON
    printf '{"health-assistant-backend": {"health": "healthy", "status": "running", "name": "health-assistant-backend"}}' \
        > "$DIR/fixtures/containers.json"
}

# An existing operator .env (at the repo root — health's envFile): the update
# cases start from the previous pins and the sandbox's published port.
product_seed_env() { # DIR
    cat > "$1/.env" <<ENV
HA_SESSION_KEY=marker-session-secret-keep-me
HA_REFRESH_KEY=marker-refresh-secret-keep-me
HA_DATA_KEY=marker-data-secret-keep-me
POSTGRES_PASSWORD=marker-owner-pw
HA_DB_PASSWORD=marker-app-pw
REDIS_PASSWORD=marker-redis-pw
FLOWER_PASSWORD=marker-flower-pw
HA_BACKEND_IMAGE=$OLD_BACKEND_PIN
HA_FRONTEND_IMAGE=$OLD_FRONTEND_PIN
IMAGE_TAG=0.10.2
HTTP_PORT=$FREE_PORT
ENV
}

# Run a script from the sandbox's own scripts/ copy so ROOT/SCRIPT_DIR is the
# sandbox (harness_run always runs the repo copy).
run_sandbox_script() { # DIR SCRIPT [ARGS...]
    local DIR="$1" script="$2"
    shift 2
    CASE_OUT="$(cd "$DIR" && env \
        HOME="$DIR/home" \
        XDG_STATE_HOME="$DIR/home/.local/state" \
        XDG_DATA_HOME="$DIR/home/.local/share" \
        NEURONECTION_STATE_DIR="$DIR/state" \
        DOCKER_FIXTURES="$DIR/fixtures" \
        DOCKER_CALLS="$DIR/calls" \
        CURL_FIXTURES="$DIR/fixtures" \
        CURL_CALLS="$DIR/curl_calls" \
        CURL_MODE="${CURL_MODE:-ok}" PULL_MODE="${PULL_MODE:-ok}" \
        bash "$DIR/scripts/$script" "$@" </dev/null 2>&1)"
    RUN_STATUS=$?
    RUN_CALLS="$(cat "$DIR/calls" 2>/dev/null || true)"
}

# installer.json is the public projection: the dev-workspace facts repoDir and
# phase are intentionally absent. It must match the contract schema shape
# (installer.schema.json: required keys, additionalProperties:false, the health
# values the family contract pins — contractVersion 2, the four runtime facts,
# PHI invariants).
product_installer_assert() { # FILE
    python3 - "$1" <<'PY'
import json, sys
required = ["product", "title", "repo", "targetPath",
            "bundlePrefix", "bootstrapAsset", "envPrefix", "imageEnv",
            "imageKeys", "envFile", "dbService", "backupLedger", "restoreMode",
            "defaultDirName", "defaultPort", "healthPath", "readyPath",
            "setupMode", "minRamGb", "docsUrl", "installUrl", "contractVersion",
            "installFlags", "cookiePrefix", "sensitiveBackups"]
cfg = json.load(open(sys.argv[1]))
missing = [k for k in required if k not in cfg]
extra = [k for k in cfg if k not in required]
assert not missing, "missing required keys: %s" % missing
assert not extra, "extra keys rejected by additionalProperties:false: %s" % extra
assert cfg["product"] == "health", cfg["product"]
assert cfg["repo"] == "health-assistant-io/health-assistant"
assert cfg["targetPath"] == "scripts/bootstrap.sh"
assert cfg["imageEnv"] == "IMAGE_TAG"
assert cfg["imageKeys"] == ["backend", "frontend"], cfg["imageKeys"]
assert cfg["readyPath"] == "/ready", cfg["readyPath"]
assert cfg["setupMode"] == "setup token", cfg["setupMode"]
assert cfg["defaultPort"] == 8090, cfg["defaultPort"]  # family default (8090/8091/8092)
assert cfg["healthPath"] == "/health"
assert cfg["installUrl"] == "https://neuronection.com/install/health.sh", cfg["installUrl"]
assert cfg["contractVersion"] == "2", cfg["contractVersion"]
# Contract v2 runtime facts (runtime.md §4): health's own, never career/study's.
assert cfg["envFile"] == ".env", cfg["envFile"]
assert cfg["dbService"] == "postgres", cfg["dbService"]
assert cfg["backupLedger"] == "postgres", cfg["backupLedger"]
assert cfg["restoreMode"] == "throwaway-target", cfg["restoreMode"]
flags = set(cfg["installFlags"])
need = {"no-pull", "no-wait", "auto-ports", "no-ports", "http-port", "app-url", "bind",
        "env-only", "reset", "yes", "image-tag", "no-token"}
assert need <= flags, "installFlags missing: %s" % (need - flags)
assert cfg["cookiePrefix"] == "ha_", cfg["cookiePrefix"]
# PHI invariants: PHI backups are encrypted by default and restore is never
# in place.
assert cfg["sensitiveBackups"] is True, cfg["sensitiveBackups"]
print("installer.json schema shape OK")
PY
}

# The simple `script|header` help specs. restore.sh documents its flags in a
# `# Usage:` block, so its extra assertions stay inline in the cases.
product_help_specs() {
    printf '%s\n' \
        "install.sh|Health Assistant — bundle installer" \
        "update.sh|Health Assistant — bundle updater" \
        "backup.sh|BACKUP_DESTINATION" \
        "uninstall.sh|Health Assistant — uninstall"
}

product_bundle_prefix() { printf '%s' "health-compose"; }

# Host scripts the source-free bundle ships (build-deploy-bundle.sh is the
# builder, not a member).
product_bundle_members() {
    printf '%s\n' install.sh update.sh upgrade-check.sh backup.sh restore.sh \
        uninstall.sh lib-docker.sh lib-family.sh
}

# Health's builder takes two explicit image slots (--backend-image /
# --frontend-image); every other flag is passed through.
product_bundle_build() { # DIR [ARGS...]
    local DIR="$1"
    shift
    ( cd "$DIR" && bash scripts/build-deploy-bundle.sh "$@" )
}

# Health's --reset path is install.sh --reset --yes (the volume list/removal
# lives in lib-docker.sh), so the hook is the same guarded run.
product_reset_volumes() { # DIR [ARGS...]
    local DIR="$1"
    shift
    harness_run "$DIR" install.sh --reset --yes "$@"
}

# Health starts (and waits on) its stack through install.sh; the hook keeps the
# shared start shape available to the cases.
product_stack_start() { # DIR [ARGS...]
    local DIR="$1"
    shift
    harness_run "$DIR" install.sh "$@"
}

# Thin adapters so the inline cases keep their original call shape; the
# harness owns the sandbox, runner, shims and listeners.
new_sandbox() { # NAME PORT [backend-pin frontend-pin]
    NBIMG="${3:-$BACKEND_PIN}"
    NFIMG="${4:-$FRONTEND_PIN}"
    harness_new_sandbox "$1" "${2:-$FREE_PORT}"
}

seed_env() { # DIR
    product_seed_env "$1"
}

product_cases() {

# ── HTTP_BIND default/persistence + explicit public opt-in ──────────────────
say "${HARNESS_YELLOW}install.sh: HTTP_BIND defaults to loopback, persists and needs an explicit override${HARNESS_NC}"
SB="$(new_sandbox bind-default "$FREE_PORT")"
seed_env "$SB"
harness_run "$SB" install.sh --env-only
assert_eq "existing .env install with no bind input exits 0" "$RUN_STATUS" "0"
assert_contains "missing HTTP_BIND persists loopback default" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=127.0.0.1"
harness_run "$SB" install.sh --env-only
assert_contains "re-run keeps persisted loopback HTTP_BIND" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=127.0.0.1"
harness_run "$SB" install.sh --env-only --bind 0.0.0.0
assert_eq "explicit --bind 0.0.0.0 exits 0" "$RUN_STATUS" "0"
assert_contains "explicit --bind persists 0.0.0.0" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=0.0.0.0"
assert_contains "explicit public bind prints a loud warning" "$CASE_OUT" "non-loopback HTTP_BIND=0.0.0.0"
harness_run "$SB" install.sh --env-only
assert_contains "subsequent no-input re-run preserves explicit prior bind" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=0.0.0.0"
harness_run "$SB" install.sh --env-only --bind 127.0.0.1
assert_eq "--bind loopback exits 0" "$RUN_STATUS" "0"
assert_contains "--bind loopback persists 127.0.0.1" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=127.0.0.1"

# ── help / unknown flags / root refusal ───────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: --help, unknown flags, root refusal${HARNESS_NC}"
SB="$(new_sandbox help "$FREE_PORT")"
harness_run "$SB" install.sh --help
assert_eq "--help exits 0" "$RUN_STATUS" "0"
assert_contains "help names --image-tag" "$CASE_OUT" "--image-tag"
assert_contains "help names --http-port" "$CASE_OUT" "--http-port"
assert_contains "help names --bind 0.0.0.0 opt-in" "$CASE_OUT" "--bind 0.0.0.0"
assert_contains "help names --no-token" "$CASE_OUT" "--no-token"
assert_contains "help names --reset --yes" "$CASE_OUT" "--reset --yes"
assert_contains "help names the exit codes" "$CASE_OUT" "4 port conflict"
assert_not_contains "--help performs no install" "$RUN_CALLS" "up -d"

harness_run "$SB" install.sh --bogus-flag
assert_eq "unknown flag exits 1" "$RUN_STATUS" "1"
assert_contains "unknown flag points at --help" "$CASE_OUT" "try --help"

say "${HARNESS_YELLOW}install.sh: refuses root${HARNESS_NC}"
TEST_PATH="$HARNESS_WORK/bin-root"
harness_run "$SB" install.sh --env-only
unset TEST_PATH
assert_eq "root exits 1" "$RUN_STATUS" "1"
assert_contains "root refusal names the fix" "$CASE_OUT" "Refusing to run as root"
assert_not_contains "root refusal starts nothing" "$RUN_CALLS" "up -d"

# Every operator-facing script answers --help from its own header (the bundle
# invokes them as scripts/<name>.sh; restore documents its flags in a
# `# Usage:` block rather than the top banner).
say "${HARNESS_YELLOW}every bundle script: --help exits 0 with its own header${HARNESS_NC}"
while IFS='|' read -r HELP_SCRIPT HELP_HEADER; do
    [ -n "$HELP_SCRIPT" ] || continue
    harness_run "$SB" "$HELP_SCRIPT" --help
    assert_eq "$HELP_SCRIPT --help exits 0" "$RUN_STATUS" "0"
    assert_contains "$HELP_SCRIPT --help prints its own header" "$CASE_OUT" "$HELP_HEADER"
done < <(product_help_specs)
help_of() { # script
    harness_run "$SB" "$1" --help
}
help_of restore.sh
assert_eq "restore.sh --help exits 0" "$RUN_STATUS" "0"
assert_contains "restore.sh --help prints its Usage block" "$CASE_OUT" "Usage:"
assert_contains "restore.sh --help prints its own usage line" "$CASE_OUT" "scripts/restore.sh <archive.tar.gz> --target"
assert_contains "restore.sh --help names --target" "$CASE_OUT" "--target NAME"

# ── installer.json is the canonical config ────────────────────────────────────
say "${HARNESS_YELLOW}installer.json: canonical contract config${HARNESS_NC}"
if product_installer_assert "$CORE/installer.json" >/dev/null 2>&1; then
    ok "repo installer.json matches the schema shape"
else
    bad "repo installer.json matches the schema shape"
    product_installer_assert "$CORE/installer.json" 2>&1 | sed 's/^/       | /' | head -5
fi

# ── shared family runtime (lib-family.sh, contract v2) ──────────────────────
# lib-docker.sh must source the vendored family library AFTER its own globals,
# so the moved primitives exist before any caller takes the lock or reads
# .env. The library itself must stay product-free.
say "${HARNESS_YELLOW}lib-docker.sh: sources lib-family.sh after its globals${HARNESS_NC}"
SRC_DIR="$(mktemp -d)"
SRC_OUT="$(cd "$SRC_DIR" && bash -c '
    set -u
    DOCKER_COMPOSE_CMD=false   # no daemon here: the compose model cannot render
    . "$1"
    [ "$ENV_FILE" = ".env" ] && echo "env_file=.env"
    for fn in take_install_lock place_archived_env die run_compose check_docker \
              env_value set_env_value backfill_env write_install_state json_field \
              json_keys resolve_compose_project rendered_ports port_in_use \
              port_owner_is_project port_env_var next_free_port; do
        declare -F "$fn" >/dev/null || echo "missing=$fn"
    done
    echo "resolved=$(resolve_compose_project)"
    PROJECT_FALLBACK="probe-project"
    echo "followed=$(resolve_compose_project)"
' _ "$CORE/scripts/lib-docker.sh" 2>&1)"
rm -rf "$SRC_DIR"
assert_contains "ENV_FILE stays .env" "$SRC_OUT" "env_file=.env"
assert_not_contains "all 17 moved helpers are defined (lib-family sourced)" "$SRC_OUT" "missing="
assert_contains "resolve_compose_project uses health's PROJECT_FALLBACK" "$SRC_OUT" "resolved=health-assistant"
assert_contains "resolve_compose_project follows a product's PROJECT_FALLBACK" "$SRC_OUT" "followed=probe-project"
# The shared runtime is product-neutral in code; its docs may name the products
# when explaining the legacy env migration.
if sed 's/#.*//' "$CORE/scripts/lib-family.sh" | grep -qE '(health|career|study|HA_|8090|8091|8092)'; then
    bad "lib-family.sh carries no product literal, env prefix or port"
else
    ok "lib-family.sh carries no product literal, env prefix or port"
fi

# ── image pin sources (per-slot) ─────────────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: image pin sources${HARNESS_NC}"
SB="$(new_sandbox pin-manifest "$FREE_PORT")"
harness_run "$SB" install.sh --env-only
assert_eq "--env-only with manifest exits 0" "$RUN_STATUS" "0"
assert_contains "backend digest pinned" "$(grep '^HA_BACKEND_IMAGE=' "$SB/.env")" "HA_BACKEND_IMAGE=$BACKEND_PIN"
assert_contains "frontend digest pinned" "$(grep '^HA_FRONTEND_IMAGE=' "$SB/.env")" "HA_FRONTEND_IMAGE=$FRONTEND_PIN"
assert_contains "release tag recorded in IMAGE_TAG" "$(grep '^IMAGE_TAG=' "$SB/.env")" "IMAGE_TAG=0.10.3"
assert_not_contains "--env-only pulls nothing" "$RUN_CALLS" " pull"
assert_not_contains "--env-only starts nothing" "$RUN_CALLS" "up -d"

say "${HARNESS_YELLOW}install.sh: fresh .env is 0600 and fully generated${HARNESS_NC}"
assert_eq ".env is 0600" "$(stat -c %a "$SB/.env")" "600"
assert_contains "fresh .env persists loopback HTTP_BIND" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=127.0.0.1"
if grep -qE '^(POSTGRES_PASSWORD=secure_password_here|HA_DB_PASSWORD=secure_app_password_here|REDIS_PASSWORD=change_me_redis_password|FLOWER_PASSWORD=change_this_to_a_secure_password|HA_SESSION_KEY=$|HA_REFRESH_KEY=$|HA_DATA_KEY=$)' "$SB/.env"; then
    bad "placeholders were replaced by generated secrets"
else
    ok "placeholders were replaced by generated secrets"
fi
SK1="$(grep '^HA_SESSION_KEY=' "$SB/.env" | cut -d= -f2-)"
SK2="$(grep '^HA_REFRESH_KEY=' "$SB/.env" | cut -d= -f2-)"
SK3="$(grep '^HA_DATA_KEY=' "$SB/.env" | cut -d= -f2-)"
if [ -n "$SK1" ] && [ "$SK1" != "$SK2" ] && [ -n "$SK3" ] && [ "$SK3" != "$SK1" ]; then
    ok "the key-family secrets are independent"
else
    bad "the key-family secrets are independent"
fi
OWNER_PW="$(grep '^POSTGRES_PASSWORD=' "$SB/.env" | cut -d= -f2-)"
APP_PW="$(grep '^HA_DB_PASSWORD=' "$SB/.env" | cut -d= -f2-)"
if [ -n "$OWNER_PW" ] && [ "$OWNER_PW" != "$APP_PW" ]; then
    ok "ADR-0064 owner/app DB secrets are distinct"
else
    bad "ADR-0064 owner/app DB secrets are distinct"
fi
assert_contains "setup-token mode is env" "$(grep '^SETUP_TOKEN_MODE=' "$SB/.env")" "SETUP_TOKEN_MODE=env"
TOKEN="$(grep '^SETUP_BOOTSTRAP_TOKEN=' "$SB/.env" | cut -d= -f2-)"
[ -n "$TOKEN" ] && ok "a bootstrap token was generated (stored in .env)" || bad "a bootstrap token was generated"
VAPID_PUB="$(grep '^VAPID_PUBLIC_KEY=' "$SB/.env" | cut -d= -f2-)"
VAPID_PRIV="$(grep '^VAPID_PRIVATE_KEY=' "$SB/.env" | cut -d= -f2-)"
if [ -n "$VAPID_PUB" ] && [ -n "$VAPID_PRIV" ] && [ "$VAPID_PUB" != "$VAPID_PRIV" ]; then
    ok "a VAPID Web Push pair was generated"
else
    bad "a VAPID Web Push pair was generated"
fi
if grep -q '^# HA_DEMO_EMAIL=' "$SB/.env"; then
    ok "demo credentials stay commented out"
else
    bad "demo credentials stay commented out"
fi
assert_not_contains "secrets are not printed (session key)" "$CASE_OUT" "$SK1"
assert_not_contains "secrets are not printed (db owner)" "$CASE_OUT" "$OWNER_PW"
assert_not_contains "the setup token is not printed by --env-only" "$CASE_OUT" "$TOKEN"

SB="$(new_sandbox pin-keyref "$FREE_PORT")"
harness_run "$SB" install.sh --env-only --image "backend=$BACKEND_PIN" --image "frontend=$FRONTEND_PIN"
assert_eq "--image KEY=REF (the bootstrap hand-off form) exits 0" "$RUN_STATUS" "0"
assert_contains "backend KEY=REF pin lands in .env" "$(grep '^HA_BACKEND_IMAGE=' "$SB/.env")" "HA_BACKEND_IMAGE=$BACKEND_PIN"
assert_contains "frontend KEY=REF pin lands in .env" "$(grep '^HA_FRONTEND_IMAGE=' "$SB/.env")" "HA_FRONTEND_IMAGE=$FRONTEND_PIN"

SB="$(new_sandbox pin-rogue "$FREE_PORT")"
harness_run "$SB" install.sh --env-only --image "rogue=$BACKEND_PIN"
assert_eq "a foreign image key exits 1" "$RUN_STATUS" "1"
assert_contains "foreign key names imageKeys" "$CASE_OUT" "unknown image key 'rogue'"

SB="$(new_sandbox pin-bare "$FREE_PORT")"
harness_run "$SB" install.sh --env-only --image "$BACKEND_PIN"
assert_eq "a bare ref (two image slots) exits 1" "$RUN_STATUS" "1"
assert_contains "bare ref asks for the slot" "$CASE_OUT" "refusing the bare image ref"
if [ -f "$SB/.env" ]; then
    bad "refusal happens before .env is written"
else
    ok "refusal happens before .env is written"
fi

SB="$(new_sandbox pin-tag "$FREE_PORT")"
harness_run "$SB" install.sh --env-only --image-tag v0.10.3
assert_eq "--image-tag exits 0" "$RUN_STATUS" "0"
assert_contains "tag resolves via the manifest repo (backend)" "$(grep '^HA_BACKEND_IMAGE=' "$SB/.env")" "HA_BACKEND_IMAGE=${BACKEND_REPO}:0.10.3"
assert_contains "tag resolves via the manifest repo (frontend)" "$(grep '^HA_FRONTEND_IMAGE=' "$SB/.env")" "HA_FRONTEND_IMAGE=${FRONTEND_REPO}:0.10.3"
assert_contains "tag recorded in IMAGE_TAG" "$(grep '^IMAGE_TAG=' "$SB/.env")" "IMAGE_TAG=0.10.3"

SB="$(new_sandbox pin-skew "$FREE_PORT")"
harness_run "$SB" install.sh --env-only --image-tag 0.11.0
assert_eq "tag skewing from the manifest exits 1" "$RUN_STATUS" "1"
assert_contains "skew names the manifest version" "$CASE_OUT" "version 0.10.3"

SB="$(new_sandbox pin-latest "$FREE_PORT")"
harness_run "$SB" install.sh --env-only --image "backend=${BACKEND_REPO}:latest"
assert_eq "operator-typed :latest is refused" "$RUN_STATUS" "1"
assert_contains ":latest refusal cites the rule" "$CASE_OUT" "Refusing the mutable pin"
if [ -f "$SB/.env" ]; then
    bad "mutable refusal happens before .env is written"
else
    ok "mutable refusal happens before .env is written"
fi

SB="$(new_sandbox pin-none "$FREE_PORT")"
rm "$SB/manifest.json"
harness_run "$SB" install.sh
assert_eq "no pin exits 1" "$RUN_STATUS" "1"
assert_contains "no pin explains the bundle has no source" "$CASE_OUT" "No image pin"
assert_contains "no pin names the manifest fix" "$CASE_OUT" "manifest.json"
if [ -f "$SB/.env" ]; then
    bad "no-pin failure writes no .env"
else
    ok "no-pin failure writes no .env"
fi

harness_run "$SB" install.sh --env-only
assert_eq "--env-only without a pin still writes .env" "$RUN_STATUS" "0"
assert_contains "--env-only warns about the missing pin" "$CASE_OUT" "no complete image pin"

# ── existing .env and the re-run contract ────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: existing .env and re-run${HARNESS_NC}"
SB="$(new_sandbox exists "$FREE_PORT")"
rm "$SB/manifest.json"
seed_env "$SB"
BEFORE_SHA="$(sha256sum "$SB/.env" | awk '{print $1}')"
harness_run "$SB" install.sh --env-only
assert_eq "existing .env run exits 0" "$RUN_STATUS" "0"
assert_contains "existing .env is announced" "$CASE_OUT" "leaving it untouched"
assert_contains "existing .env persists loopback HTTP_BIND" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=127.0.0.1"
assert_eq "existing .env other lines are byte-identical" "$(grep -v '^HTTP_BIND=' "$SB/.env" | sha256sum | awk '{print $1}')" "$BEFORE_SHA"
assert_not_contains "existing .env run starts nothing" "$RUN_CALLS" "up -d"

SB="$(new_sandbox rerun "$FREE_PORT")"
product_stack_start "$SB" --http-port "$FREE_PORT"
assert_eq "first full install exits 0" "$RUN_STATUS" "0"
assert_contains "summary names the app" "$CASE_OUT" "Health Assistant is running!"
assert_contains "health wait passes" "$CASE_OUT" "Backend is healthy (/health)"
assert_contains "ready wait passes" "$CASE_OUT" "App is ready"
assert_contains "readiness probe carries APP_URL's host" "$RUN_CURLS" "Host: $(hostname 2>/dev/null || echo localhost)"
assert_contains "summary names the health URL" "$CASE_OUT" "http://127.0.0.1:${FREE_PORT}/health"
assert_contains "summary names the ready URL" "$CASE_OUT" "http://127.0.0.1:${FREE_PORT}/ready"
assert_contains "summary names the backend pin" "$CASE_OUT" "$BACKEND_PIN"
assert_contains "setup URL is printed once" "$(grep -o 'setup?token=' <<<"$CASE_OUT" | wc -l)" "1"
RUN_TOKEN="$(grep '^SETUP_BOOTSTRAP_TOKEN=' "$SB/.env" | cut -d= -f2-)"
assert_contains "the printed setup URL carries the .env token" "$CASE_OUT" "setup?token=${RUN_TOKEN}"
assert_not_contains "no log-grep hint (D12)" "$CASE_OUT" "logs backend"
assert_contains "next steps name the updater" "$CASE_OUT" "scripts/update.sh"
ENV_SHA="$(sha256sum "$SB/.env" | awk '{print $1}')"
harness_run "$SB" install.sh
assert_eq "re-run exits 0" "$RUN_STATUS" "0"
assert_contains "re-run keeps .env" "$CASE_OUT" "leaving it untouched"
assert_eq "re-run does not rewrite .env" "$(sha256sum "$SB/.env" | awk '{print $1}')" "$ENV_SHA"
assert_contains "re-run still refreshes the stack" "$RUN_CALLS" "up -d"
assert_contains "re-run still pulls" "$RUN_CALLS" " pull"

SB="$(new_sandbox no-token "$FREE_PORT")"
harness_run "$SB" install.sh --http-port "$FREE_PORT" --no-token
assert_eq "--no-token full install exits 0" "$RUN_STATUS" "0"
assert_not_contains "the token is never printed with --no-token" "$CASE_OUT" "token="
assert_contains "--no-token still points at the wizard" "$CASE_OUT" "setup wizard"

# ── port pre-flight ───────────────────────────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: port pre-flight${HARNESS_NC}"
harness_start_listener "$BUSY_PORT" || bad "could not bind the busy test port"
SB="$(new_sandbox ports-busy "$BUSY_PORT")"
harness_run "$SB" install.sh --http-port "$BUSY_PORT"
assert_eq "busy port exits 4 (the contract's code)" "$RUN_STATUS" "4"
assert_contains "busy port names the .env knob" "$CASE_OUT" "HTTP_PORT"
assert_contains "busy port names the port" "$CASE_OUT" "$BUSY_PORT"
assert_not_contains "busy port aborts before pulling" "$RUN_CALLS" " pull"
assert_not_contains "busy port aborts before starting" "$RUN_CALLS" " up"

SB="$(new_sandbox ports-ours "$BUSY_PORT")"
printf '%s\thealth-assistant\n' "$BUSY_PORT" > "$SB/fixtures/port_owners"
harness_run "$SB" install.sh --http-port "$BUSY_PORT"
assert_eq "our own project's port is not a conflict" "$RUN_STATUS" "0"
harness_stop_listeners

harness_start_listener "$BUSY_PORT" || bad "could not bind the busy test port"
SB="$(new_sandbox ports-auto "$BUSY_PORT")"
harness_run "$SB" install.sh --http-port "$BUSY_PORT" --auto-ports
assert_eq "--auto-ports exits 0" "$RUN_STATUS" "0"
assert_contains "--auto-ports reports the move" "$CASE_OUT" "written to .env"
AUTO_PORT="$(grep '^HTTP_PORT=' "$SB/.env" | cut -d= -f2)"
if [ -n "$AUTO_PORT" ] && [ "$AUTO_PORT" != "$BUSY_PORT" ]; then
    ok "--auto-ports picked a different port ($AUTO_PORT)"
else
    bad "--auto-ports kept the busy port"
fi
assert_contains "--auto-ports still starts the stack" "$RUN_CALLS" "up -d"

SB="$(new_sandbox ports-skip "$BUSY_PORT")"
harness_run "$SB" install.sh --http-port "$BUSY_PORT" --no-ports
assert_eq "--no-ports skips the conflict check" "$RUN_STATUS" "0"
assert_contains "--no-ports starts the stack" "$RUN_CALLS" "up -d"
harness_stop_listeners

# ── image verification against the rendered compose model ────────────────────
say "${HARNESS_YELLOW}install.sh: image verification${HARNESS_NC}"
SB="$(new_sandbox assert-bad "$FREE_PORT")"
python3 - "$SB/fixtures/compose.json" <<'PY'
import json, sys
path = sys.argv[1]
data = json.load(open(path))
bad = "ghcr.io/health-assistant-io/health-assistant/health-assistant-backend@sha256:" + "b" * 64
for name in ("migrate", "backend", "worker", "beat", "flower"):
    data["services"][name]["image"] = bad
json.dump(data, open(path, "w"))
PY
harness_run "$SB" install.sh
assert_eq "rendered-image mismatch exits 3 (fixtures: manifest-image-compose-assert)" "$RUN_STATUS" "3"
assert_contains "mismatch names both refs" "$CASE_OUT" "Image verification failed"
assert_not_contains "mismatch aborts before pulling" "$RUN_CALLS" " pull"
assert_not_contains "mismatch aborts before starting" "$RUN_CALLS" " up"

SB="$(new_sandbox mutable-manifest "$FREE_PORT" "${BACKEND_REPO}:latest" "${FRONTEND_REPO}:latest")"
harness_run "$SB" install.sh
assert_eq "manifest :latest pins exit 3 at the render wall" "$RUN_STATUS" "3"
assert_contains "the mutable ref is named" "$CASE_OUT" "latest"
assert_not_contains "mutable manifest aborts before pulling" "$RUN_CALLS" " pull"
assert_not_contains "mutable manifest aborts before starting" "$RUN_CALLS" " up"

# ── reset ────────────────────────────────────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: --reset${HARNESS_NC}"
SB="$(new_sandbox reset "$FREE_PORT")"
harness_run "$SB" install.sh --reset
assert_eq "--reset without --yes refuses non-interactively" "$RUN_STATUS" "1"
assert_contains "--reset without --yes explains the flag" "$CASE_OUT" "--reset needs --yes"

DOCKER_VOLUME_EXISTS=1
export DOCKER_VOLUME_EXISTS
SB="$(new_sandbox reset-yes "$FREE_PORT")"
# An existing .env (kept across the reset — the exact stale-volume scenario
# --reset exists for); the leftover guard therefore stays out of the way.
seed_env "$SB"
product_reset_volumes "$SB"
unset DOCKER_VOLUME_EXISTS
assert_eq "--reset --yes exits 0" "$RUN_STATUS" "0"
assert_contains "reset lists the postgres volume" "$CASE_OUT" "health-assistant_postgres_data"
assert_contains "reset lists the redis volume" "$CASE_OUT" "health-assistant_redis_data"
assert_contains "reset removes the volumes" "$RUN_CALLS" "volume rm"

# ── health / readiness wait failures ────────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: health-wait failure reporting${HARNESS_NC}"
SB="$(new_sandbox wait-dead "$FREE_PORT")"
printf '%s' '{"health-assistant-redis": {"status": "exited", "exit": 1, "name": "health-assistant-redis"}, "health-assistant-backend": {"health": "starting", "status": "running", "name": "health-assistant-backend"}}' \
    > "$SB/fixtures/containers.json"
printf 'health-assistant-redis\n' > "$SB/fixtures/ids"
printf 'redis|exited|Exited (1)\n' > "$SB/fixtures/compose_ps"
harness_run "$SB" install.sh
assert_eq "a dead service fails the install (exit 3)" "$RUN_STATUS" "3"
assert_contains "the failure names the culprit" "$CASE_OUT" "Failed containers"

CURL_MODE=fail
SB="$(new_sandbox wait-notready "$FREE_PORT")"
harness_run "$SB" install.sh
assert_eq "a /ready that never turns green exits 3" "$RUN_STATUS" "3"
assert_contains "the readiness timeout is named" "$CASE_OUT" "did not report ready"
CURL_MODE=ok

# Exit 2: an image pull that cannot complete (offline host, registry auth).
PULL_MODE=fail
SB="$(new_sandbox pull-fail "$FREE_PORT")"
harness_run "$SB" install.sh
assert_eq "a failed pull exits 2 (the contract's download code)" "$RUN_STATUS" "2"
assert_contains "the pull failure names the escape hatch" "$CASE_OUT" "--no-pull"
assert_not_contains "a failed pull never starts the stack" "$RUN_CALLS" "up -d"
PULL_MODE=ok

# ── update.sh: pin bump, rollback pin, no destructive ops ────────────────────
say "${HARNESS_YELLOW}update.sh: pin bump, rollback pin, no destructive ops${HARNESS_NC}"
SB="$(new_sandbox update-bump "$FREE_PORT")"
seed_env "$SB"
harness_run "$SB" update.sh
assert_eq "update with the new manifest exits 0" "$RUN_STATUS" "0"
assert_contains "backend pin moved to the manifest digest" "$(grep '^HA_BACKEND_IMAGE=' "$SB/.env")" "HA_BACKEND_IMAGE=$BACKEND_PIN"
assert_contains "frontend pin moved to the manifest digest" "$(grep '^HA_FRONTEND_IMAGE=' "$SB/.env")" "HA_FRONTEND_IMAGE=$FRONTEND_PIN"
assert_contains "previous backend pin kept as a comment" "$(grep '# previous HA_BACKEND_IMAGE' "$SB/.env")" "$OLD_BACKEND_PIN"
assert_contains "previous frontend pin kept as a comment" "$(grep '# previous HA_FRONTEND_IMAGE' "$SB/.env")" "$OLD_FRONTEND_PIN"
assert_contains "pin move is reported" "$CASE_OUT" "Backend pin will move"
assert_contains "rollback command printed" "$CASE_OUT" "--image backend=$OLD_BACKEND_PIN"
assert_contains "update pulls" "$RUN_CALLS" " pull"
assert_contains "update recreates the stack" "$RUN_CALLS" "up -d"
assert_not_contains "update removes no volumes" "$RUN_CALLS" "volume rm"
assert_contains "update backfills missing loopback HTTP_BIND" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=127.0.0.1"

SB="$(new_sandbox update-keep "$FREE_PORT" "$OLD_BACKEND_PIN" "$OLD_FRONTEND_PIN")"
rm "$SB/manifest.json"
seed_env "$SB"
printf 'HTTP_BIND=0.0.0.0\n' >> "$SB/.env"
harness_run "$SB" update.sh
assert_eq "update without a new pin exits 0" "$RUN_STATUS" "0"
assert_contains "update preserves explicit existing HTTP_BIND" "$(grep '^HTTP_BIND=' "$SB/.env")" "HTTP_BIND=0.0.0.0"
assert_contains "current pin kept" "$CASE_OUT" "No new pin found"
assert_contains "backend pin unchanged in .env" "$(grep '^HA_BACKEND_IMAGE=' "$SB/.env")" "HA_BACKEND_IMAGE=$OLD_BACKEND_PIN"

SB="$(new_sandbox update-mutable "$FREE_PORT")"
seed_env "$SB"
harness_run "$SB" update.sh --image "backend=${BACKEND_REPO}:latest"
assert_eq "update refuses an operator-typed :latest" "$RUN_STATUS" "1"
assert_contains "the refusal cites the contract" "$CASE_OUT" "Refusing the mutable pin"

SB="$(new_sandbox update-noenv "$FREE_PORT")"
rm "$SB/manifest.json"
harness_run "$SB" update.sh
assert_eq "update without .env exits 1" "$RUN_STATUS" "1"
assert_contains "points at install.sh" "$CASE_OUT" "Run scripts/install.sh first"

SB="$(new_sandbox update-alias "$FREE_PORT")"
seed_env "$SB"
harness_run "$SB" update-docker.sh
assert_eq "update-docker.sh alias forwards to update.sh" "$RUN_STATUS" "0"
assert_contains "alias moves the pin too" "$(grep '^HA_BACKEND_IMAGE=' "$SB/.env")" "HA_BACKEND_IMAGE=$BACKEND_PIN"

# ── bundle builder (source-free, manifest v2) ───────────────────────────────
say "${HARNESS_YELLOW}build-deploy-bundle.sh: source-free bundle, manifest v2${HARNESS_NC}"
BB="$HARNESS_WORK/bundle-repo"
mkdir -p "$BB/docker" "$BB/scripts"
for f in docker-compose.prod.yml docker-compose.standalone.yml nginx.conf nginx-TLS.conf \
         init-db.sql init-roles.sh README.md; do
    cp "$CORE/docker/$f" "$BB/docker/$f"
done
cp "$CORE/.env.example" "$BB/.env.example"
while IFS= read -r f; do
    cp "$CORE/scripts/$f" "$BB/scripts/$f"
done < <(product_bundle_members)
cp "$CORE/scripts/build-deploy-bundle.sh" "$BB/scripts/build-deploy-bundle.sh"
cp "$CORE/installer.json" "$BB/installer.json"
DUMMY_SHA="3b02ea310f9b3574e9b91f4f65c72f49b4fe73c1"
BB_BACKEND="ghcr.io/health-assistant-io/health-assistant/health-assistant-backend@sha256:${A64}"
BB_FRONTEND="ghcr.io/health-assistant-io/health-assistant/health-assistant-frontend@sha256:${B64}"
if CASE_OUT="$(product_bundle_build "$BB" \
        --version 9.9.9 --commit "$DUMMY_SHA" \
        --backend-image "$BB_BACKEND" --frontend-image "$BB_FRONTEND" \
        --output-dir dist 2>&1)"; then
    ok "bundle build exits 0"
else
    bad "bundle build exits 0"
    printf '%s\n' "$CASE_OUT" | sed 's/^/       | /' | tail -n 25
fi
MANIFEST="$BB/dist/manifest.json"
assert_contains "manifest is schemaVersion 2" "$(cat "$MANIFEST")" '"schemaVersion": 2'
assert_contains "manifest product is the contract slug" "$(cat "$MANIFEST")" '"product": "health"'
assert_contains "manifest carries contractVersion 2" "$(cat "$MANIFEST")" '"contractVersion": "2"'
assert_contains "manifest carries the backend digest ref" "$(cat "$MANIFEST")" "\"backend\": \"${BB_BACKEND%@*}:9.9.9@sha256:${A64}\""
assert_contains "manifest carries the frontend digest ref" "$(cat "$MANIFEST")" "\"frontend\": \"${BB_FRONTEND%@*}:9.9.9@sha256:${B64}\""
assert_contains "manifest carries the version pair" "$(cat "$MANIFEST")" '"version": "9.9.9",'
TARLIST="$(tar -tzf "$BB/dist/health-compose-v9.9.9.tar.gz")"
assert_contains "bundle ships scripts/install.sh" "$TARLIST" "scripts/install.sh"
assert_contains "bundle ships scripts/update.sh" "$TARLIST" "scripts/update.sh"
assert_contains "bundle ships scripts/upgrade-check.sh" "$TARLIST" "scripts/upgrade-check.sh"
assert_contains "bundle ships scripts/lib-docker.sh" "$TARLIST" "scripts/lib-docker.sh"
assert_contains "bundle ships scripts/lib-family.sh (contract v2)" "$TARLIST" "scripts/lib-family.sh"
assert_contains "bundle ships installer.json" "$TARLIST" "installer.json"
assert_contains "bundle ships the env example under docker/" "$TARLIST" "docker/.env.example"
assert_contains "bundle ships backup helpers" "$TARLIST" "scripts/backup.sh"
if printf '%s\n' "$TARLIST" | grep -qE '(^|/)\.env$'; then
    bad "bundle ships no generated .env"
else
    ok "bundle ships no generated .env"
fi
assert_not_contains "bundle ships no source tree (.py)" "$TARLIST" ".py"
MBYTES="$(python3 -c "import json; print(json.load(open('$MANIFEST'))['bundle']['bytes'])")"
ACTUAL_BYTES="$(wc -c < "$BB/dist/health-compose-v9.9.9.tar.gz" | tr -d ' ')"
assert_eq "manifest bundle.bytes matches" "$MBYTES" "$ACTUAL_BYTES"
MSHA="$(python3 -c "import json; print(json.load(open('$MANIFEST'))['bundle']['sha256'])")"
assert_eq "manifest bundle.sha256 matches" "$MSHA" "$(sha256sum "$BB/dist/health-compose-v9.9.9.tar.gz" | awk '{print $1}')"
INNER_SHA="$(python3 -c "import json; print(json.load(open('$MANIFEST'))['sha256sums']['scripts/install.sh'])")"
EXTRACT="$HARNESS_WORK/bundle-extract" && rm -rf "$EXTRACT" && mkdir -p "$EXTRACT"
tar -xzf "$BB/dist/health-compose-v9.9.9.tar.gz" -C "$EXTRACT"
assert_eq "per-file sha256sums are real" "$INNER_SHA" "$(sha256sum "$EXTRACT/scripts/install.sh" | awk '{print $1}')"
VERIFIED="$(cd "$BB/dist" && sha256sum -c SHA256SUMS 2>&1)"
assert_contains "release SHA256SUMS verifies" "$VERIFIED" "OK"
FIRST_SHA="$MSHA"
rm -rf "$BB/dist"
product_bundle_build "$BB" --version 9.9.9 --commit "$DUMMY_SHA" \
    --backend-image "$BB_BACKEND" --frontend-image "$BB_FRONTEND" --output-dir dist >/dev/null 2>&1
SECOND_SHA="$(python3 -c "import json; print(json.load(open('$MANIFEST'))['bundle']['sha256'])")"
assert_eq "the build is deterministic (same content, same bundle sha)" "$FIRST_SHA" "$SECOND_SHA"

# ── bootstrap: the bundle flow, fail-closed ──────────────────────────────────
say "${HARNESS_YELLOW}bootstrap.sh: bundle flow, fail-closed${HARNESS_NC}"
# A fixture release: the exact assets a contract release publishes.
REL="$HARNESS_WORK/release-fixtures"
make_release_fixtures() { # dir-with-a-copy-of-the-sums
    local R="$1"
    mkdir -p "$R/inner/scripts" "$R/inner/docker"
    printf '#!/usr/bin/env bash\necho "stub installer ran: $*"\n' > "$R/inner/scripts/install.sh"
    chmod +x "$R/inner/scripts/install.sh"
    printf '{"product": "health"}\n' > "$R/inner/installer.json"
    printf 'services: {}\n' > "$R/inner/docker/docker-compose.standalone.yml"
    tar -czf "$R/health-compose-v0.10.3.tar.gz" -C "$R/inner" .
    BUNDLE_SHA="$(sha256sum "$R/health-compose-v0.10.3.tar.gz" | cut -d' ' -f1)"
    BUNDLE_BYTES="$(wc -c < "$R/health-compose-v0.10.3.tar.gz")"
    cat > "$R/manifest.json" <<JSON
{
  "schemaVersion": 2,
  "product": "health",
  "version": "0.10.3",
  "tag": "v0.10.3",
  "commit": "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
  "contractVersion": "1",
  "images": {
    "backend": "$BACKEND_PIN",
    "frontend": "$FRONTEND_PIN"
  },
  "bundle": {
    "file": "health-compose-v0.10.3.tar.gz",
    "sha256": "$BUNDLE_SHA",
    "bytes": $BUNDLE_BYTES
  },
  "sha256sums": {}
}
JSON
    ( cd "$R" && sha256sum health-compose-v0.10.3.tar.gz manifest.json > SHA256SUMS )
    printf '{"tag_name": "v0.10.3"}\n' > "$R/api.json"
    rm -rf "$R/inner"
}
make_release_fixtures "$REL"

run_bootstrap() { # args... — the exact-tag asset name is part of the case
    local SCRIPT="${BOOT_SCRIPT:-$CORE/scripts/bootstrap.sh}"
    CASE_OUT="$(PATH="$HARNESS_WORK/bin-curl:$PATH" CURL_FIXTURES="${CURL_FIXTURES:-$REL}" \
        CURL_MODE="${CURL_MODE:-ok}" STUB_HOME="$HARNESS_WORK" \
        bash "$SCRIPT" "$@" </dev/null 2>&1)"
    RUN_STATUS=$?
    [ "$VERBOSE" -eq 1 ] && printf '%s\n' "$CASE_OUT"
    return 0
}

# The exact-tag asset knows its release from its own filename — no API call.
cp "$CORE/scripts/bootstrap.sh" "$HARNESS_WORK/health-bootstrap-v0.10.3.sh"
BOOT_SCRIPT="$HARNESS_WORK/health-bootstrap-v0.10.3.sh"
TARGET="$HARNESS_WORK/bootstrap-target"
rm -rf "$TARGET"
run_bootstrap --dry-run --dir "$TARGET"
assert_eq "exact-tag dry run exits 0" "$RUN_STATUS" "0"
assert_contains "the tag resolves from the filename" "$CASE_OUT" "resolving the tag v0.10.3 from this file's name"
assert_contains "the release assets are fetched" "$CASE_OUT" "Fetching the release assets of v0.10.3"
assert_contains "the bundle sha is printed" "$CASE_OUT" "Bundle SHA-256:"
assert_contains "the hand-off forwards the backend pin" "$CASE_OUT" "--image backend=$BACKEND_PIN"
assert_contains "the hand-off forwards the frontend pin" "$CASE_OUT" "--image frontend=$FRONTEND_PIN"
if [ -e "$TARGET" ]; then
    bad "dry run wrote nothing to the target dir"
else
    ok "dry run wrote nothing to the target dir"
fi

# Mutable refs are refused, never silently installed.
run_bootstrap --ref main --dry-run --dir "$TARGET"
assert_eq "--ref main exits 1 (mutable refused)" "$RUN_STATUS" "1"
assert_contains "the refusal is explicit" "$CASE_OUT" "refusing mutable ref 'main'"

run_bootstrap --edge --dry-run --dir "$TARGET"
assert_eq "--edge is refused loudly (exit 2)" "$RUN_STATUS" "2"
assert_contains "--edge names the rule" "$CASE_OUT" "--edge selects a branch"

# The GitHub API being unreachable fails closed — never a branch fallback.
BOOT_SCRIPT="$CORE/scripts/bootstrap.sh"
CURL_MODE=fail
run_bootstrap --dir "$TARGET"
CURL_MODE=ok
assert_eq "api unreachable exits 2" "$RUN_STATUS" "2"
assert_contains "fail-closed names the rule" "$CASE_OUT" "never falls back to a branch"
assert_not_contains "no silent main appears" "$CASE_OUT" "falling back to 'main'"

# A tampered bundle aborts before extraction.
TAMPER="$HARNESS_WORK/release-tampered"
cp -r "$REL" "$TAMPER"
printf '\n# tampered\n' >> "$TAMPER/health-compose-v0.10.3.tar.gz"
BOOT_SCRIPT="$HARNESS_WORK/health-bootstrap-v0.10.3.sh"
CURL_FIXTURES="$TAMPER" run_bootstrap --dir "$TARGET"
assert_eq "checksum mismatch exits 2" "$RUN_STATUS" "2"
assert_contains "the mismatch aborts" "$CASE_OUT" "SHA-256 mismatch"
assert_contains "nothing was extracted" "$CASE_OUT" "nothing was extracted"
if [ -e "$TARGET" ]; then
    bad "a tampered bundle extracted nothing"
else
    ok "a tampered bundle extracted nothing"
fi

# Offline without SHA256SUMS refuses (fail closed).
OFFLINE_DIR="$HARNESS_WORK/offline"
mkdir -p "$OFFLINE_DIR"
cp "$REL/health-compose-v0.10.3.tar.gz" "$OFFLINE_DIR/"
run_bootstrap --offline "$OFFLINE_DIR/health-compose-v0.10.3.tar.gz" --dir "$TARGET"
assert_eq "offline without sums exits 2" "$RUN_STATUS" "2"
assert_contains "unverified offline bundles are refused" "$CASE_OUT" "refusing to install an unverified bundle"

# Offline WITH sums verifies and hands off to the bundle's own installer.
cp "$REL/SHA256SUMS" "$REL/manifest.json" "$OFFLINE_DIR/"
run_bootstrap --offline "$OFFLINE_DIR/health-compose-v0.10.3.tar.gz" --dir "$TARGET"
assert_eq "offline with sums exits 0 (stub installer ran)" "$RUN_STATUS" "0"
assert_contains "offline mode is announced" "$CASE_OUT" "Offline mode"
assert_contains "the hand-off reached the bundle installer" "$CASE_OUT" "stub installer ran"

# ── PHI isolation: no legacy env read ───────────────────────────────────────
say "${HARNESS_YELLOW}install.sh: never reads a legacy docker/.env (PHI isolation)${HARNESS_NC}"
SB="$(new_sandbox phi-legacy "$FREE_PORT")"
mkdir -p "$SB/docker"
cat > "$SB/docker/.env" <<ENV
HA_SESSION_KEY=legacy-marker-do-not-read
POSTGRES_PASSWORD=legacy-owner-pw
HTTP_PORT=$FREE_PORT
ENV
LEGACY_SHA="$(sha256sum "$SB/docker/.env" | awk '{print $1}')"
harness_run "$SB" install.sh --env-only
assert_eq "install exits 0 with only a legacy env" "$RUN_STATUS" "0"
assert_eq "root .env is created" "$([ -f "$SB/.env" ] && echo yes)" "yes"
assert_eq "root .env is mode 600" "$(stat -c %a "$SB/.env" 2>/dev/null)" "600"
assert_eq "the legacy env is untouched" "$(sha256sum "$SB/docker/.env" | awk '{print $1}')" "$LEGACY_SHA"
assert_not_contains "the legacy secret is never read" "$(cat "$SB/.env")" "legacy-marker-do-not-read"

# ── backup archive members ───────────────────────────────────────────────────
say "${HARNESS_YELLOW}backup.sh: archive carries installer.json and env${HARNESS_NC}"
SB="$(new_sandbox backup-archive "$FREE_PORT")"
seed_env "$SB"
printf 'BACKUP_ALLOW_UNENCRYPTED=1\n' >> "$SB/.env"
cp "$CORE/scripts/backup.sh" "$SB/scripts/backup.sh"
OUT="$HARNESS_WORK/backup-archive"
run_sandbox_script "$SB" backup.sh "$OUT"
assert_eq "backup run exits 0" "$RUN_STATUS" "0"
ARCHIVE="$(find "$OUT" -maxdepth 1 -name 'health-assistant-*.tar.gz' -print -quit)"
TARLIST="$(tar -tzf "$ARCHIVE" 2>/dev/null)"
assert_contains "archive lists installer.json" "$TARLIST" "./installer.json"
assert_contains "archive lists env" "$TARLIST" "./env"

# ── summary ──────────────────────────────────────────────────────────────────

# place_archived_env: writes beside the live file (never over it), mode 600.
say "${HARNESS_YELLOW}place_archived_env: --with-env safety${HARNESS_NC}"
PE="$(mktemp -d)"
printf 'A=1\nB=old\n' > "$PE/.env"
printf 'A=1\nB=new\nC=3\n' > "$PE/env"
( source "$CORE/scripts/lib-docker.sh"; place_archived_env "$PE/env" "$PE" .env ) >/dev/null 2>&1
[ -f "$PE/.env.restored" ] && ok "archived env is written beside the live file" \
  || bad "archived env is written beside the live file"
[ "$(stat -c '%a' "$PE/.env.restored" 2>/dev/null)" = "600" ] \
  && ok "archived env is mode 600" || bad "archived env is mode 600"
grep -qx 'B=old' "$PE/.env" && ok "the live env is not overwritten" \
  || bad "the live env is not overwritten"
grep -qx 'C=3' "$PE/.env.restored" && ok "the archived env is complete" \
  || bad "the archived env is complete"
# Health's live env is .env: the same exclusive rule applies.
# An existing <env>.restored is the operator's to inspect: never overwrite it.
rm -f "$PE/.env.restored"
printf 'SENTINEL=keep\n' > "$PE/.env.restored"
if ( source "$CORE/scripts/lib-docker.sh"; place_archived_env "$PE/env" "$PE" .env ) >/dev/null 2>&1; then
  bad "an existing .env.restored file is refused"
else
  ok "an existing .env.restored file is refused"
fi
grep -qx 'SENTINEL=keep' "$PE/.env.restored" \
  && ok "the existing .env.restored file is not overwritten" \
  || bad "the existing .env.restored file is not overwritten"
# A symlink at <env>.restored must never be followed (no write outside root).
rm -f "$PE/.env.restored"
printf 'SENTINEL=target\n' > "$PE/keep-target"
ln -s "$PE/keep-target" "$PE/.env.restored"
if ( source "$CORE/scripts/lib-docker.sh"; place_archived_env "$PE/env" "$PE" .env ) >/dev/null 2>&1; then
  bad "a symlinked .env.restored path is refused"
else
  ok "a symlinked .env.restored path is refused"
fi
grep -qx 'SENTINEL=target' "$PE/keep-target" \
  && ok "the symlink target is never written through" \
  || bad "the symlink target is never written through"
rm -rf "$PE"

# safe_tar_extract: an archive member that escapes the destination is refused
# before anything is written; restore.sh uses this guard on the host.
say "${HARNESS_YELLOW}safe_tar_extract: refuses a ../ member${HARNESS_NC}"
STE="$(mktemp -d)"
mkdir -p "$STE/dest"
python3 - "$STE/escape.tar.gz" <<'PY'
import io
import sys
import tarfile

with tarfile.open(sys.argv[1], "w:gz") as archive:
    payload = b"pwned\n"
    member = tarfile.TarInfo("../escape")
    member.size = len(payload)
    archive.addfile(member, io.BytesIO(payload))
PY
if ( source "$CORE/scripts/lib-docker.sh"; safe_tar_extract "$STE/escape.tar.gz" "$STE/dest" ) >/dev/null 2>&1; then
  bad "safe_tar_extract refuses a ../ member"
else
  ok "safe_tar_extract refuses a ../ member"
fi
[ ! -e "$STE/escape" ] && [ -z "$(ls -A "$STE/dest")" ] \
  && ok "a refused archive writes nothing outside the destination" \
  || bad "a refused archive writes nothing outside the destination"
rm -rf "$STE"


# Legacy `.env` templates wrote `KEY=value # note`; bash keeps the note in the
# value and Compose rejects a service command. The migration strips it.
say "${HARNESS_YELLOW}normalize_env_inline_comments: legacy inline comments${HARNESS_NC}"
PE="$(mktemp -d)"
printf 'HA_APP_ENV=production\nCELERY_MAX_TASKS_PER_CHILD=100   # recycle worker\n' > "$PE/.env"
( source "$CORE/scripts/lib-docker.sh"; ENV_FILE="$PE/.env"; normalize_env_inline_comments ) >/dev/null 2>&1
grep -qx 'CELERY_MAX_TASKS_PER_CHILD=100' "$PE/.env" \
  && ok "inline comment stripped from the worker setting" \
  || bad "inline comment stripped from the worker setting"
grep -qx 'HA_APP_ENV=production' "$PE/.env" \
  && ok "clean values are left alone" || bad "clean values are left alone"
rm -rf "$PE"

say ""
}

harness_begin
product_cases
harness_end
