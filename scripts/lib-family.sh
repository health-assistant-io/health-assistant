#!/bin/bash
# lib-family.sh — shared installer primitives (plan 231 / ADR-0068).
#
# Sourced by each product's scripts/lib-docker.sh, AFTER that file defines:
#   ENV_FILE  COMPOSE_FILE  COMPOSE_ENV_ARGS  PROJECT_FALLBACK
#   GREEN  YELLOW  RED  NC
#
# This is generated/vendored: edit the dev template, never a product copy.
# It carries no product name, port or env prefix; product-specific helpers
# stay product-owned in lib-docker.sh.

# take_install_lock [ROOT] — serialise install/update/backup/restore on one
# install tree. The bootstrap exports NEURONECTION_LOCK_HELD=1 (and
# NEURONECTION_LOCK_FILE) when it already holds the lock; children then skip
# it so flock cannot deadlock against itself.
take_install_lock() {
    local root="${1:-$(pwd)}"
    if [ "${NEURONECTION_LOCK_HELD:-0}" = "1" ]; then return 0; fi
    if ! command -v flock >/dev/null 2>&1; then
        echo "warning: flock not available — the install lock is skipped." >&2
        return 0
    fi
    local lockfile="${NEURONECTION_LOCK_FILE:-${root%/}.installer.lock}"
    exec 9>"$lockfile" || { echo "error: cannot create $lockfile" >&2; exit 1; }
    if ! flock -w 30 9; then
        echo "error: another install, upgrade, backup or restore is running for $root — wait for it to finish." >&2
        exit 1
    fi
    export NEURONECTION_LOCK_HELD=1
    export NEURONECTION_LOCK_FILE="$lockfile"
}


# place_archived_env SRC ROOT REL — write the env file carried in a backup
# beside (never over) the live one, mode 600, and print a key-level diff.
# Values are compared but never printed: the archive is secret material.
# The output path is exclusive: an existing <env>.restored is the operator's to
# inspect and remove, and a symlink must never be followed (that would let a
# crafted archive write outside the install root).
place_archived_env() {
    local src="$1" root="$2" rel="${3:-docker/.env}" target out key val tmp
    if [ ! -f "$src" ]; then
        echo "warning: this archive carries no env file — nothing to place." >&2
        return 0
    fi
    target="$root/$rel"
    out="$target.restored"
    if [ -e "$out" ] || [ -L "$out" ]; then
        echo "error: refusing to overwrite $out — inspect it, merge by hand, then remove it." >&2
        return 1
    fi
    mkdir -p "$(dirname "$out")" || { echo "error: cannot create $(dirname "$out")" >&2; return 1; }
    # Write a private temp beside the target, then atomically move it into
    # place with -n so a path that appears during the write is never replaced.
    tmp="$(mktemp "$(dirname "$out")/.env.restored.XXXXXX")" \
        || { echo "error: cannot create a temp file beside $out" >&2; return 1; }
    if ! install -m 600 "$src" "$tmp"; then
        rm -f "$tmp"
        echo "error: cannot write $out" >&2
        return 1
    fi
    if ! mv -n "$tmp" "$out"; then
        rm -f "$tmp"
        echo "error: cannot place $out" >&2
        return 1
    fi
    if [ -e "$tmp" ]; then
        # mv -n left the temp in place: $out exists (a racer, or the
        # pre-check was bypassed), so it was not replaced.
        rm -f "$tmp"
        echo "error: refusing to overwrite $out — it appeared during placement." >&2
        return 1
    fi
    echo "==> Archived environment written to $out (mode 600)."
    echo "    The live $target was NOT modified. Review the key-level diff below,"
    echo "    merge what you need by hand, then remove $out."
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|'#'*) continue ;; esac
        line="${line#export }"
        key="${line%%=*}"; val="${line#*=}"
        case "$key" in *[!A-Za-z0-9_]*) continue ;; esac
        if ! grep -qE "^[[:space:]]*(export[[:space:]]+)?${key}=" "$target" 2>/dev/null; then
            echo "    only in archive: $key"
        elif [ "$(grep -m1 -E "^[[:space:]]*(export[[:space:]]+)?${key}=" "$target" | cut -d= -f2-)" != "$val" ]; then
            echo "    differs:         $key"
        fi
    done < "$src"
    return 0
}

die() {
    echo -e "${RED}Error: $1${NC}" >&2
    exit 1
}

# run_compose ARGS... — run docker compose with the standalone stack args.
run_compose() {
    # DOCKER_COMPOSE_CMD intentionally word-splits: "docker compose" or "docker-compose".
    # shellcheck disable=SC2086
    $DOCKER_COMPOSE_CMD "${COMPOSE_ENV_ARGS[@]}" "$@"
}

check_docker() {
    if ! command -v docker &> /dev/null; then
        die "Docker is not installed. Please install Docker first."
    fi
    if ! docker info &> /dev/null; then
        die "Docker daemon is not running. Please start Docker first."
    fi
    DOCKER_COMPOSE_CMD="docker compose"
    if ! docker compose version &> /dev/null; then
        if command -v docker-compose &> /dev/null; then
            DOCKER_COMPOSE_CMD="docker-compose"
        else
            die "Docker Compose is not installed (neither 'docker compose' nor 'docker-compose' is available)."
        fi
    fi
}

# Read one KEY from the env file (last occurrence wins, compose's own rule).
# Usage: env_value KEY [default]
env_value() {
    local VALUE
    VALUE="$(grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -n1 | cut -d= -f2- || true)"
    printf '%s' "${VALUE:-$2}"
}

# Persist KEY=VALUE in the env file without disturbing anything else. Replaces
# every uncommented occurrence (a duplicate cannot shadow the new value),
# appends when absent, writes through a temp file so a failure cannot
# truncate it. The caller is responsible for never clobbering a KEY the
# operator set by hand — the installer only writes pins/ports and freshly
# generated secrets.
# Usage: set_env_value KEY VALUE
set_env_value() {
    local KEY="$1" VALUE="$2" TMP
    [ -f "$ENV_FILE" ] || die "set_env_value: $ENV_FILE not found in $(pwd)"
    TMP="$(mktemp "${ENV_FILE}.XXXXXX")"
    awk -v k="$KEY" -v v="$VALUE" '
        index($0, k "=") == 1 { print k "=" v; next }
        { print }
    ' "$ENV_FILE" > "$TMP" || { rm -f "$TMP"; die "Could not update ${KEY} in ${ENV_FILE}"; }
    if ! grep -qE "^${KEY}=" "$TMP"; then
        printf '%s=%s\n' "$KEY" "$VALUE" >> "$TMP"
    fi
    chmod 600 "$TMP"
    mv -f "$TMP" "$ENV_FILE"
}


# backfill_env NEW_EXAMPLE OLD_EXAMPLE ENV_FILE -> append keys that are newly
# introduced by this release (absent from the installed tree's example), are
# not secret, and cannot change networking/security/debug posture. Never
# overwrites; runs after the image pull so a failed pull leaves the env file
# untouched.
backfill_env() {
    local new_ex="$1" old_ex="$2" envf="$3" line key value old_keys=" "
    [ -f "$new_ex" ] && [ -n "$old_ex" ] && [ -f "$old_ex" ] && [ -f "$envf" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|'#'*) continue ;; esac
        key="${line%%=*}"
        case "$key" in *[!A-Za-z0-9_]*) continue ;; esac
        old_keys="$old_keys$key "
    done < "$old_ex"
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in ''|'#'*) continue ;; esac
        key="${line%%=*}"; value="${line#*=}"
        case "$key" in *[!A-Za-z0-9_]*) continue ;; esac
        case "$old_keys" in *" $key "*) continue ;; esac
        grep -q "^${key}=" "$envf" && continue
        case "$key" in
            *PORT*|*HOST*|*BIND*|*URL*|*SECRET*|*PASSWORD*|*TOKEN*|*KEY*|DEBUG|*_ENV|*_MODE)
                continue
                ;;
        esac
        [ -n "$value" ] || continue
        printf '%s=%s\n' "$key" "$value" >> "$envf"
        echo "Added ${key} to ${envf} from the release example"
    done < "$new_ex"
}

# json_escape_string VALUE — escape a value for interpolation inside a JSON
# string. Bash parameter expansion only; no jq/python dependency at runtime.
json_escape_string() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    value="${value//$'\n'/\\n}"
    value="${value//$'\r'/\\r}"
    value="${value//$'\t'/\\t}"
    printf '%s' "$value"
}

# install state (non-secret), schema v2, under XDG state:
#   {schemaVersion, product, version, installDir, httpPort, contractVersion,
#    installedAt}
# A bare re-run without --dir uses installDir to find a non-default install
# instead of creating a second tree. The compatibility reader
# (bootstrap/upgrade-smoke) also accepts the unversioned v1 field `dir`.
write_install_state() { # DIR PORT VERSION
    local dir="$1" port="$2" version="$3" product contract state
    product="$(json_field installer.json product 2>/dev/null || true)"
    [ -n "$product" ] || product="unknown"
    contract="$(json_field installer.json contractVersion 2>/dev/null || true)"
    [ -n "$contract" ] || contract="1"
    case "$port" in ''|*[!0-9]*) port=0 ;; esac
    state="${NEURONECTION_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/neuronection}/$product"
    mkdir -p "$state" 2>/dev/null || return 0
    chmod 700 "$state" 2>/dev/null || true
    ( umask 077
      printf '{"schemaVersion":2,"product":"%s","version":"%s","installDir":"%s","httpPort":%s,"contractVersion":"%s","installedAt":"%s"}\n' \
        "$(json_escape_string "$product")" "$(json_escape_string "$version")" \
        "$(json_escape_string "$dir")" "$port" "$(json_escape_string "$contract")" \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$state/install.json" ) 2>/dev/null || true
}

# One scalar field from a JSON file, dotted-path form ("images.app").
# Strings and numbers (the schema's path/mode/port scalar fields);
# booleans and null read as empty. python3 when available, sed fallback for
# flat fields, empty when the file or key is missing — callers carry their
# own defaults. Used for the release manifest (./manifest.json) and the
# product config (./installer.json) that ship with the source-free bundle.
# Usage: json_field FILE KEY[.KEY…]
json_field() {
    local FILE="$1" KEYPATH="$2" OUT=""
    [ -f "$FILE" ] || { printf ''; return 0; }
    if command -v python3 &>/dev/null; then
        OUT="$(python3 -c '
import json, sys
try:
    node = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
for part in sys.argv[2].split("."):
    node = node.get(part) if isinstance(node, dict) else None
    if node is None:
        sys.exit(0)
if isinstance(node, (str, int, float)) and not isinstance(node, bool):
    print(node)
' "$FILE" "$KEYPATH" 2>/dev/null || true)"
    fi
    if [ -z "$OUT" ]; then
        OUT="$(sed -n "s/.*\"${KEYPATH##*.}\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$FILE" 2>/dev/null | head -n1)"
    fi
    if [ -z "$OUT" ]; then
        # numeric scalar fallback (defaultPort, minRamGb…)
        OUT="$(sed -n "s/.*\"${KEYPATH##*.}\"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p" "$FILE" 2>/dev/null | head -n1)"
    fi
    printf '%s' "$OUT"
}

# A flat JSON array of strings as space-separated words (installer.json's
# imageKeys — the closed vocabulary of manifest image slots). Empty when the
# file or key is missing; callers warn and fall back.
# Usage: json_keys FILE KEY
json_keys() {
    local FILE="$1" KEY="$2" OUT=""
    [ -f "$FILE" ] || { printf ''; return 0; }
    if command -v python3 &>/dev/null; then
        OUT="$(python3 -c '
import json, sys
try:
    node = json.load(open(sys.argv[1])).get(sys.argv[2])
except Exception:
    sys.exit(0)
if isinstance(node, list):
    print(" ".join(str(v) for v in node))
' "$FILE" "$KEY" 2>/dev/null || true)"
    fi
    if [ -z "$OUT" ]; then
        OUT="$(sed -n "s/.*\"$KEY\"[[:space:]]*:[[:space:]]*\[\([^]]*\)\].*/\1/p" "$FILE" 2>/dev/null \
            | tr -d '"' | tr ',' ' ')"
    fi
    printf '%s' "$OUT"
}

# The compose project name (the pinned top-level `name:` — fallback
# ${PROJECT_FALLBACK}). The product lib-docker.sh sets PROJECT_FALLBACK before
# sourcing this file; a missing value is a programming error, not a silent
# product default.
resolve_compose_project() {
    local PROJECT
    PROJECT="$(run_compose config --format json 2>/dev/null \
        | python3 -c 'import sys,json; print(json.load(sys.stdin).get("name",""))' 2>/dev/null || true)"
    [ -z "$PROJECT" ] && PROJECT="${PROJECT_FALLBACK:?lib-family: lib-docker.sh must set PROJECT_FALLBACK before sourcing}"
    printf '%s' "$PROJECT"
}

# Ports the stack would publish, as "<service>\t<port>" lines. Empty when
# the model cannot be rendered (no python3, compose v1, broken
# interpolation) — callers treat empty as "skip".
rendered_ports() {
    run_compose config --format json 2>/dev/null | python3 -c '
import json, sys
try:
    model = json.load(sys.stdin)
except Exception:
    sys.exit(0)
for name, svc in (model.get("services") or {}).items():
    for spec in svc.get("ports") or []:
        published = spec.get("published")
        if not published:
            continue
        # compose may render "<ip>:<port>" (bind address) or "<port>";
        # a range "a-b" publishes every port in it.
        for port in str(published).split(":")[-1].split("-"):
            if port:
                print("%s\t%s" % (name, port))
' 2>/dev/null || true
}

# True when something accepts IPv4 connections on this host port. Loopback
# is where the standalone stack binds and also covers 0.0.0.0.
port_in_use() {
    python3 - "$1" <<'PY'
import socket, sys
sock = socket.socket()
sock.settimeout(0.3)
try:
    sock.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
finally:
    sock.close()
sys.exit(0)
PY
}

# True when every container publishing this port belongs to OUR compose
# project — the normal re-run case, which must not read as a conflict.
port_owner_is_project() {
    local PROJECTS
    PROJECTS="$(docker ps --filter "publish=$1" \
        --format '{{.Label "com.docker.compose.project"}}' 2>/dev/null \
        | sed '/^$/d' | sort -u || true)"
    [ -n "$PROJECTS" ] && [ "$PROJECTS" = "$2" ]
}

# The env-file variable a published port comes from. Matched by VALUE — the
# variable's current env value, else its compose default — because the
# rendered port is the overridden one ("${HTTP_PORT:-80}" publishes the
# configured value). Empty for literals ("80:80"), which can only be changed
# in the compose file itself.
port_env_var() {
    local PORT="$1" VAR VALUE DEFAULT
    # shellcheck disable=SC2013  # word-split list of compose env names is intended
    for VAR in $(grep -oE '\$\{[A-Z][A-Z0-9_]*(:-[0-9]+)?\}' "$COMPOSE_FILE" 2>/dev/null \
        | sed -E 's/^\$\{([A-Z][A-Z0-9_]*).*/\1/' | sort -u); do
        VALUE="$(env_value "$VAR" "")"
        if [ -n "$VALUE" ] && [ "$VALUE" = "$PORT" ]; then
            printf '%s' "$VAR"
            return 0
        fi
        if [ -z "$VALUE" ]; then
            DEFAULT="$(sed -n "s/.*\${${VAR}:-\([0-9][0-9]*\)}.*/\1/p" "$COMPOSE_FILE" | head -n1)"
            if [ "$DEFAULT" = "$PORT" ]; then
                printf '%s' "$VAR"
                return 0
            fi
        fi
    done
    return 1
}

next_free_port() {
    local PORT="$1" TRIES=0
    while [ "$TRIES" -lt 50 ] && [ "$PORT" -lt 65535 ]; do
        PORT=$((PORT + 1))
        port_in_use "$PORT" || { printf '%s' "$PORT"; return 0; }
        TRIES=$((TRIES + 1))
    done
    return 1
}
