#!/usr/bin/env bash
# shellcheck shell=bash
# shellcheck disable=SC2034  # API globals (HARNESS_API_VERSION, RUN_*) are read by the sourcing product test
#
# Shared installer selftest harness (plan 231 §2.1, API v1).
#
# This file is a LIBRARY, never a test runner: a product
# `scripts/install.selftest.sh` sources it and keeps its own cases inline.
# It is vendored byte-identically as `scripts/selftest-harness.sh` by
# `scripts/sync-installer.sh` (artifact `selftest-harness`). Never edit the
# vendored copy.
#
# Contract (API v1):
#   * Sourced, never executed. It sets no `set -e`, calls no `exit` at source
#     time and runs no suites. A product defines its hooks after sourcing and
#     before `harness_begin`.
#   * `HARNESS_API_VERSION=1` is the compatibility marker. A product test must
#     assert it equals 1.
#   * `harness_new_sandbox` builds the common extracted-bundle tree and calls
#     the product hook `product_sandbox` for product-specific files.
#   * `harness_run` runs a real bundle script with a sandboxed HOME/XDG/state,
#     the fake `docker`/`curl`, and returns 0; callers read `RUN_STATUS`, not
#     `$?` (a failing script must not abort the wall).
#
# Globals a product sets before `harness_begin`:
#   HARNESS_PRODUCT   contract slug (career|study|health); required.
#   HARNESS_CORE      the extracted-bundle root (the repo/worktree); required.
#   VERBOSE=1         echo each captured command's output.
#
# Globals the harness owns/documents:
#   HARNESS_WORK      per-run mktemp dir (removed by the EXIT trap).
#   HARNESS_BG_PIDS   listener PIDs (space-separated).
#   HARNESS_PASS      passing assertion count.
#   HARNESS_FAIL      failing assertion count.
#   HARNESS_SKIPS     skipped-case count.
#   HARNESS_TODOS     deliberately deferred cases (one per line).
#   HARNESS_FAILED_CASES  labels of the failed assertions (one per line).
#   CASE_OUT          last command's combined stdout/stderr.
#   RUN_STATUS        last command's exit status.
#   RUN_CALLS         docker calls of the last run (then truncated).
#   RUN_CURLS         curl calls of the last run (then truncated).
#   FREE_PORT/BUSY_PORT  two free loopback ports.
#   TEST_PATH         optional PATH prefix for one run (fake `id`, etc.).
#   CURL_MODE         `ok` (default) or `fail`.
#   PULL_MODE         `ok` (default) or `fail`.
#   DOCKER_VOLUME_EXISTS  `1` makes `docker volume inspect` succeed.
#
# Product hooks (define after sourcing; defaults are documented):
#   product_pins              optional; set HARNESS_PIN/HARNESS_VERSION for the
#                             default manifest. Default: no-op.
#   product_sandbox DIR PORT  required for a product-specific tree; write the
#                             compose model, manifest, fixtures and env example.
#                             It must not write to stdout. Default: no-op.
#   product_seed_env DIR      optional; write an existing operator env. No-op.
#   product_installer_assert FILE  optional; assert product values. No-op.
#   product_help_specs        optional; print `script|header` lines. No-op.
#   product_bundle_members    optional; print bundle members. No-op.
#   product_bundle_prefix     optional; print the bundle prefix. No-op.
#   product_bundle_build DIR  optional action. Default: clear error.
#   product_reset_volumes DIR optional action. Default: clear error.
#   product_stack_start DIR   optional action. Default: clear error.
#   product_cases             product-owned cases; the harness never calls it.
#                             Default: clear error (call it from the test).
#
# Functions:
#   harness_begin, harness_end
#   say, ok, bad, skip, todo
#   assert_eq LABEL GOT WANT
#   assert_contains LABEL HAYSTACK NEEDLE
#   assert_not_contains LABEL HAYSTACK NEEDLE
#   harness_free_port
#   harness_new_sandbox NAME [PORT]      -> prints the sandbox dir
#   harness_run DIR SCRIPT [ARGS...]
#   harness_start_listener PORT / harness_stop_listeners
#   harness_assert_installer_keys FILE [LABEL]
#   harness_source_lib LIB [COMMAND...]  -> runs in a subshell
#
# No `harness_suite_*` helpers are generated: the suites and their order stay
# product-owned so the parity gate compares the same `ok` labels before/after
# adoption.

# ── compatibility guard ─────────────────────────────────────────────────────
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    printf 'selftest-harness.sh is a library; source it from a product selftest.\n' >&2
    exit 2
fi

HARNESS_API_VERSION=1

# Defaults preserve anything the product set before sourcing.
HARNESS_PRODUCT="${HARNESS_PRODUCT:-}"
HARNESS_CORE="${HARNESS_CORE:-}"
HARNESS_WORK="${HARNESS_WORK:-}"
HARNESS_SANDBOX="${HARNESS_SANDBOX:-}"
HARNESS_BG_PIDS="${HARNESS_BG_PIDS:-}"
HARNESS_PASS=0
HARNESS_FAIL=0
HARNESS_SKIPS=0
HARNESS_TODOS=""
HARNESS_FAILED_CASES=""
CASE_OUT=""
RUN_STATUS=0
RUN_CALLS=""
RUN_CURLS=""
FREE_PORT="${FREE_PORT:-}"
BUSY_PORT="${BUSY_PORT:-}"
TEST_PATH="${TEST_PATH:-}"
CURL_MODE="${CURL_MODE:-ok}"
PULL_MODE="${PULL_MODE:-ok}"
DOCKER_VOLUME_EXISTS="${DOCKER_VOLUME_EXISTS:-}"
VERBOSE="${VERBOSE:-0}"

HARNESS_GREEN=$'\033[0;32m'
HARNESS_RED=$'\033[0;31m'
HARNESS_YELLOW=$'\033[1;33m'
HARNESS_NC=$'\033[0m'

# ── output and counters ─────────────────────────────────────────────────────
say() { printf '%s\n' "$*"; }

ok() {
    HARNESS_PASS=$((HARNESS_PASS + 1))
    printf '%s  ok%s   %s\n' "$HARNESS_GREEN" "$HARNESS_NC" "$1"
}

bad() {
    HARNESS_FAIL=$((HARNESS_FAIL + 1))
    HARNESS_FAILED_CASES="${HARNESS_FAILED_CASES}${1}"$'\n'
    printf '%s  FAIL%s %s\n' "$HARNESS_RED" "$HARNESS_NC" "$1"
}

skip() {
    HARNESS_SKIPS=$((HARNESS_SKIPS + 1))
    printf '%s  SKIP%s %s\n' "$HARNESS_YELLOW" "$HARNESS_NC" "$1"
}

todo() {
    HARNESS_TODOS="${HARNESS_TODOS}  TODO ${1}"$'\n'
}

# ── assertions ──────────────────────────────────────────────────────────────
assert_eq() { # LABEL GOT WANT
    if [ "$2" = "$3" ]; then
        ok "$1"
    else
        bad "$1 (want '$3', got '$2')"
    fi
}

assert_contains() { # LABEL HAYSTACK NEEDLE
    case "$2" in
        *"$3"*) ok "$1" ;;
        *)
            bad "$1 (missing: $3)"
            if [ "${VERBOSE:-0}" -ne 1 ] && [ -n "${CASE_OUT:-}" ]; then
                printf '%s\n' "$CASE_OUT" | sed 's/^/       | /' | tail -n 25
            fi
            ;;
    esac
}

assert_not_contains() { # LABEL HAYSTACK NEEDLE
    case "$2" in
        *"$3"*)
            bad "$1 (unexpected: $3)"
            if [ "${VERBOSE:-0}" -ne 1 ] && [ -n "${CASE_OUT:-}" ]; then
                printf '%s\n' "$CASE_OUT" | sed 's/^/       | /' | tail -n 25
            fi
            ;;
        *) ok "$1" ;;
    esac
}

# ── product hooks: defaults ─────────────────────────────────────────────────
_harness_missing_hook() { # HOOK
    printf 'harness: HARNESS_PRODUCT=%s does not define the %s hook\n' \
        "${HARNESS_PRODUCT:-<unset>}" "$1" >&2
    return 1
}

product_pins() { :; }
product_sandbox() { :; }
product_seed_env() { :; }
product_installer_assert() { :; }
product_help_specs() { :; }
product_bundle_members() { :; }
product_bundle_prefix() { :; }
product_bundle_build() { _harness_missing_hook product_bundle_build; }
product_reset_volumes() { _harness_missing_hook product_reset_volumes; }
product_stack_start() { _harness_missing_hook product_stack_start; }
product_cases() { _harness_missing_hook product_cases; }

# ── ports and listeners ─────────────────────────────────────────────────────
harness_free_port() {
    python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

harness_start_listener() { # PORT
    local port="$1" i=0
    python3 - "$port" <<'PY' &
import socket, sys, time
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", int(sys.argv[1])))
srv.listen(4)
time.sleep(120)
PY
    HARNESS_BG_PIDS="$HARNESS_BG_PIDS $!"
    while [ "$i" -lt 40 ]; do
        if python3 -c "import socket,sys
s=socket.socket(); s.settimeout(0.2)
sys.exit(0 if s.connect_ex(('127.0.0.1', int('$port'))) == 0 else 1)"; then
            return 0
        fi
        sleep 0.1
        i=$((i + 1))
    done
    return 1
}

harness_stop_listeners() {
    local pid
    # shellcheck disable=SC2086  # space-separated PID list, intentionally word-split
    for pid in $HARNESS_BG_PIDS; do
        kill "$pid" 2>/dev/null || true
    done
    HARNESS_BG_PIDS=""
    sleep 0.2
}

# ── fake docker / curl / id shims ──────────────────────────────────────────
_harness_install_shims() {
    mkdir -p "$HARNESS_WORK/bin" "$HARNESS_WORK/bin-curl" "$HARNESS_WORK/bin-root"

    cat > "$HARNESS_WORK/bin/docker" <<'SHIM'
#!/usr/bin/env python3
"""Fixture docker CLI: the union of career/study/health selftest needs."""
import json
import os
import sys

args = sys.argv[1:]
fixtures = os.environ.get("DOCKER_FIXTURES", ".")

if os.environ.get("DOCKER_CALLS"):
    with open(os.environ["DOCKER_CALLS"], "a") as fh:
        fh.write(" ".join(args) + "\n")


def fx(name):
    path = os.path.join(fixtures, name)
    if os.path.exists(path):
        with open(path) as fh:
            return fh.read()
    return ""


if args[:1] == ["info"]:
    sys.exit(0)

if "version" in args and "compose" in args and "config" not in args:
    sys.stdout.write("Docker Compose version v2.31.0\n")
    sys.exit(0)

if "config" in args and "--services" in args:
    try:
        model = json.loads(fx("compose.json") or "{}")
    except ValueError:
        model = {}
    for name in (model.get("services") or {}):
        print(name)
    sys.exit(0)

if "config" in args and "--format" in args:
    sys.stdout.write(fx("compose.json"))
    sys.exit(0)

if "pull" in args and os.environ.get("PULL_MODE") == "fail":
    sys.stderr.write("fixture: pull failed\n")
    sys.exit(1)

if "ps" in args and "--filter" in args:
    spec = args[args.index("--filter") + 1]
    if spec.startswith("publish="):
        port = spec.split("=", 1)[1]
        for line in fx("port_owners").splitlines():
            if "\t" not in line:
                continue
            owned, project = line.split("\t", 1)
            if owned == port:
                print(project)
        sys.exit(0)
    if spec.startswith("label="):
        sys.stdout.write(fx("ids"))
        sys.exit(0)

if "ps" in args:
    sys.stdout.write(fx("compose_ps") or "NAME                 STATUS\n")
    sys.exit(0)

if "exec" in args and "psql" in args:
    # select 1 answers through; pg_database/pg_roles lookups find nothing.
    if args[-1].strip() == "select 1":
        print("1")
    sys.exit(0)

if "inspect" in args and "-f" in args:
    target = args[-1]
    try:
        meta = json.loads(fx("containers.json") or "{}").get(target, {})
    except ValueError:
        meta = {}
    fmt = args[args.index("-f") + 1]
    if "Health" in fmt:
        print(meta.get("health", "none"))
    elif "ExitCode" in fmt:
        print(meta.get("exit", 0))
    elif "State.Status" in fmt:
        print(meta.get("status", "running"))
    elif "Name" in fmt:
        print("/" + meta.get("name", target))
    else:
        print("")
    sys.exit(0)

if args[:1] == ["volume"]:
    if "rm" in args:
        sys.exit(0)
    if os.environ.get("DOCKER_VOLUME_EXISTS") == "1":
        sys.exit(0)
    sys.exit(1)

if args[:1] == ["image"]:
    sys.exit(0)

if "up" in args and os.environ.get("DOCKER_FAIL_RECREATE") == "1" \
        and "--force-recreate" in args and "nginx" in args:
    sys.stderr.write("fixture: nginx recreate failed\n")
    sys.exit(1)

if args[:1] == ["logs"]:
    print(fx("logs_" + args[-1].replace("/", "_")) or "fixture: service log line")
    sys.exit(0)

sys.exit(0)
SHIM
    chmod +x "$HARNESS_WORK/bin/docker"

    cat > "$HARNESS_WORK/bin-curl/curl" <<'SHIM'
#!/usr/bin/env bash
# Fixture curl: serves $CURL_FIXTURES by URL basename, honors -o, records calls.
if [ "${CURL_MODE:-ok}" = "fail" ]; then
    exit 1
fi
[ -n "${CURL_CALLS:-}" ] && printf '%s\n' "$*" >> "$CURL_CALLS"
out=""; url=""; prev=""
for arg in "$@"; do
    [ "$prev" = "-o" ] && out="$arg"
    case "$arg" in
        http*) url="$arg" ;;
    esac
    prev="$arg"
done
base="${url##*/}"
case "$url" in
    *api.github.com*) base="api.json" ;;
    */health|*/ready)
        printf '{"status": "ready"}\n'
        exit 0
        ;;
esac
src="${CURL_FIXTURES:-.}/$base"
[ -f "$src" ] || exit 1
[ -n "$out" ] && cp "$src" "$out"
printf '%s' "$url"
exit 0
SHIM
    chmod +x "$HARNESS_WORK/bin-curl/curl"

    printf '#!/usr/bin/env bash\necho 0\n' > "$HARNESS_WORK/bin-root/id"
    chmod +x "$HARNESS_WORK/bin-root/id"
}

# ── sandbox and runner ──────────────────────────────────────────────────────
harness_new_sandbox() { # NAME [PORT] -> prints DIR
    local name="$1"
    local port="${2:-${FREE_PORT:-}}"
    local DIR
    local script
    local example
    local example_dir

    [ -n "$name" ] || { printf 'harness: harness_new_sandbox needs a name\n' >&2; return 2; }
    [ -n "${HARNESS_WORK:-}" ] || { printf 'harness: call harness_begin first\n' >&2; return 2; }
    [ -f "$HARNESS_CORE/installer.json" ] \
        || { printf 'harness: %s/installer.json is missing\n' "$HARNESS_CORE" >&2; return 2; }
    for script in install.sh update.sh lib-docker.sh; do
        [ -f "$HARNESS_CORE/scripts/$script" ] \
            || { printf 'harness: %s/scripts/%s is missing\n' "$HARNESS_CORE" "$script" >&2; return 2; }
    done

    DIR="$HARNESS_WORK/$name"
    mkdir -p "$DIR/docker" "$DIR/scripts" "$DIR/fixtures" "$DIR/home" "$DIR/state"
    : > "$DIR/calls"
    : > "$DIR/curl_calls"
    : > "$DIR/fixtures/port_owners"
    : > "$DIR/fixtures/compose_ps"
    : > "$DIR/fixtures/ids"

    for script in install.sh update.sh lib-docker.sh lib-family.sh lib-update.sh; do
        if [ -f "$HARNESS_CORE/scripts/$script" ]; then
            cp "$HARNESS_CORE/scripts/$script" "$DIR/scripts/$script"
        fi
    done
    cp "$HARNESS_CORE/installer.json" "$DIR/installer.json"

    for example in docker/.env.production.example docker/.env.example .env.example; do
        if [ -f "$HARNESS_CORE/$example" ]; then
            example_dir="$(dirname "$example")"
            mkdir -p "$DIR/$example_dir"
            cp "$HARNESS_CORE/$example" "$DIR/$example"
            break
        fi
    done

    cat > "$DIR/docker/docker-compose.standalone.yml" <<YAML
services:
  nginx:
    image: nginx:1.31.8-alpine
    ports:
      - "\${HTTP_PORT:-$port}:80"
YAML

    # A generic single-image manifest; product_sandbox may overwrite it.
    cat > "$DIR/manifest.json" <<JSON
{
  "schemaVersion": 2,
  "product": "$HARNESS_PRODUCT",
  "version": "${HARNESS_VERSION:-0.0.0}",
  "tag": "v${HARNESS_VERSION:-0.0.0}",
  "contractVersion": "2",
  "images": {
    "app": "${HARNESS_PIN:-ghcr.io/neuronection/$HARNESS_PRODUCT-assistant@sha256:000000000000000000000000000000000000000000000000000000000000c0ffee}"
  }
}
JSON

    HARNESS_SANDBOX="$DIR"
    product_sandbox "$DIR" "$port"
    printf '%s' "$DIR"
}

harness_run() { # DIR SCRIPT [ARGS...]
    local DIR="$1"
    local script="$2"
    local status=0
    shift 2

    mkdir -p "$DIR/home" "$DIR/state"
    : > "$DIR/calls"
    : > "$DIR/curl_calls"

    CASE_OUT="$(cd "$DIR" && env \
        PATH="${TEST_PATH:+$TEST_PATH:}$PATH" \
        HOME="$DIR/home" \
        XDG_STATE_HOME="$DIR/home/.local/state" \
        XDG_DATA_HOME="$DIR/home/.local/share" \
        NEURONECTION_STATE_DIR="$DIR/state" \
        DOCKER_FIXTURES="$DIR/fixtures" \
        DOCKER_CALLS="$DIR/calls" \
        CURL_FIXTURES="${CURL_FIXTURES:-$DIR/fixtures}" \
        CURL_CALLS="$DIR/curl_calls" \
        DOCKER_VOLUME_EXISTS="${DOCKER_VOLUME_EXISTS:-}" \
        HEALTH_WAIT_INTERVAL="${HEALTH_WAIT_INTERVAL:-1}" \
        HEALTH_WAIT_ATTEMPTS="${HEALTH_WAIT_ATTEMPTS:-2}" \
        HEALTH_WAIT_TIMEOUT="${HEALTH_WAIT_TIMEOUT:-6}" \
        READY_WAIT_INTERVAL="${READY_WAIT_INTERVAL:-1}" \
        READY_WAIT_ATTEMPTS="${READY_WAIT_ATTEMPTS:-2}" \
        PULL_MODE="${PULL_MODE:-ok}" \
        CURL_MODE="${CURL_MODE:-ok}" \
        bash "$HARNESS_CORE/scripts/$script" "$@" </dev/null 2>&1)" || status=$?
    RUN_STATUS=$status
    RUN_CALLS="$(cat "$DIR/calls" 2>/dev/null || true)"
    RUN_CURLS="$(cat "$DIR/curl_calls" 2>/dev/null || true)"

    # "Reset per run": a path prefix or volume flag is consumed by this run.
    : > "$DIR/calls" 2>/dev/null || true
    : > "$DIR/curl_calls" 2>/dev/null || true
    TEST_PATH=""
    DOCKER_VOLUME_EXISTS=""

    if [ "${VERBOSE:-0}" -eq 1 ]; then
        printf '%s\n' "$CASE_OUT"
    fi
    return 0
}

# ── installer.json and library helpers ─────────────────────────────────────
harness_assert_installer_keys() { # FILE [LABEL]
    local file="$1"
    local label="${2:-installer.json}"
    local out status=0
    out="$(python3 - "$file" <<'PY'
import json
import sys

required = [
    "product", "title", "repo", "repoDir", "targetPath", "phase",
    "bundlePrefix", "bootstrapAsset", "envPrefix", "imageEnv", "imageKeys",
    "envFile", "dbService", "backupLedger", "restoreMode", "defaultDirName",
    "defaultPort", "healthPath", "readyPath", "setupMode", "minRamGb",
    "docsUrl", "installUrl", "contractVersion", "installFlags",
    "cookiePrefix", "sensitiveBackups",
]
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        cfg = json.load(fh)
except (OSError, ValueError) as exc:
    sys.exit("cannot read %s: %s" % (sys.argv[1], exc))
missing = [key for key in required if key not in cfg]
extra = [key for key in cfg if key not in required]
if missing or extra:
    print("missing=%s extra=%s" % (missing, extra))
    sys.exit(1)
PY
)" || status=$?
    if [ "$status" -eq 0 ]; then
        ok "$label carries the installer contract keys"
    else
        bad "$label installer keys ($out)"
    fi
}

harness_source_lib() { # LIB [COMMAND...]
    local lib="$1"
    local path
    shift
    path="$HARNESS_CORE/scripts/$lib"
    if [ ! -f "$path" ]; then
        printf 'harness: %s is missing\n' "$path" >&2
        return 2
    fi
    (
        cd "$HARNESS_CORE" || exit 1
        # shellcheck disable=SC1090  # the path is built from HARNESS_CORE
        source "$path" || exit 1
        if [ "$#" -gt 0 ]; then
            "$@"
        fi
    )
}

# ── lifecycle ──────────────────────────────────────────────────────────────
_harness_cleanup() {
    local pid
    # shellcheck disable=SC2086  # space-separated PID list, intentionally word-split
    for pid in $HARNESS_BG_PIDS; do
        kill "$pid" 2>/dev/null || true
    done
    if [ "${HARNESS_KEEP:-0}" = "1" ]; then
        [ -n "${HARNESS_WORK:-}" ] && printf 'harness: kept %s\n' "$HARNESS_WORK" >&2
    elif [ -n "${HARNESS_WORK:-}" ]; then
        rm -rf "$HARNESS_WORK"
    fi
}

harness_begin() {
    if [ -z "${HARNESS_PRODUCT:-}" ]; then
        printf 'harness: set HARNESS_PRODUCT before harness_begin\n' >&2
        return 2
    fi
    if [ -z "${HARNESS_CORE:-}" ]; then
        printf 'harness: set HARNESS_CORE before harness_begin\n' >&2
        return 2
    fi
    command -v python3 >/dev/null 2>&1 \
        || { printf 'harness: python3 is required for the selftest\n' >&2; return 2; }

    HARNESS_PASS=0
    HARNESS_FAIL=0
    HARNESS_SKIPS=0
    HARNESS_TODOS=""
    HARNESS_FAILED_CASES=""
    HARNESS_BG_PIDS=""
    CASE_OUT=""
    RUN_STATUS=0
    RUN_CALLS=""
    RUN_CURLS=""
    TEST_PATH=""
    DOCKER_VOLUME_EXISTS=""
    if [ -z "${HARNESS_WORK:-}" ]; then
        HARNESS_WORK="$(mktemp -d)"
    fi
    _harness_install_shims
    export PATH="$HARNESS_WORK/bin-curl:$HARNESS_WORK/bin:$PATH"
    [ -n "${FREE_PORT:-}" ] || FREE_PORT="$(harness_free_port)"
    [ -n "${BUSY_PORT:-}" ] || BUSY_PORT="$(harness_free_port)"
    trap '_harness_cleanup' EXIT
    product_pins
    return 0
}

harness_end() {
    harness_stop_listeners
    if [ "$HARNESS_FAIL" -eq 0 ]; then
        printf '%sinstall self-test: %s passed%s\n' \
            "$HARNESS_GREEN" "$HARNESS_PASS" "$HARNESS_NC"
        if [ "$HARNESS_SKIPS" -gt 0 ]; then
            printf '%s  %s skipped%s\n' "$HARNESS_YELLOW" "$HARNESS_SKIPS" "$HARNESS_NC"
        fi
        if [ -n "$HARNESS_TODOS" ]; then
            printf '%s\n' "$HARNESS_TODOS"
        fi
        return 0
    fi
    printf '%sinstall self-test: %s passed, %s FAILED%s\n' \
        "$HARNESS_RED" "$HARNESS_PASS" "$HARNESS_FAIL" "$HARNESS_NC"
    printf '%s' "$HARNESS_FAILED_CASES" | sed 's/^/  - /'
    return 1
}
