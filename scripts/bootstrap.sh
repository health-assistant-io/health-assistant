#!/usr/bin/env bash
#
# Health Assistant — remote bootstrap (one-line install), generated.
#
# Generated from the family installer contract. Do not edit a rendered
# copy in place; change the contract/template and regenerate. The
# rendered script is published as a release asset: read it before running.
#
# What this script does, in the open: resolves a stable release,
# downloads the source-free runtime bundle with its manifest and
# SHA256SUMS from the GitHub release, verifies the bundle's SHA-256
# BEFORE extracting anything, extracts it to the install directory and
# hands off to the bundle's own scripts/install.sh with your terminal
# attached — so its interactive questions still reach you even though
# this script's stdin may be the curl pipe.
#
# It never builds images, never generates secrets, never starts Compose,
# installs no system packages and refuses to run as root. Re-running
# against an existing install re-runs THAT install's own installer
# (nothing is downloaded, your .env is never overwritten).
#
# Usage:
#   curl -fsSL https://neuronection.com/install/health.sh | bash
#   curl -fsSL https://neuronection.com/install/health.sh | bash -s -- --dry-run
#   curl -fsSL https://neuronection.com/install/health.sh | bash -s -- --dir /srv/health
#   curl -fsSL https://neuronection.com/install/health.sh | bash -s -- --dir /srv/health -- --http-port 8090
#   bash this-file.sh --help
#
# Flags:
#   --dir DIR         install directory (default: ~/health-assistant)
#   --ref REF         release tag (default: latest stable release; never a branch)
#   --dry-run         resolve + fetch + verify, print the hand-off, write
#                     nothing outside a temp dir
#   --version         print the bootstrap contract version + resolved release
#   --check           print the install dir, installed/latest release and snapshot (read-only)
#   --rollback        swap back to the previous tree kept by the last upgrade
#   --offline BUNDLE  install from a local bundle (SHA256SUMS beside it)
#   --image REF       override the image pin (advanced; KEY=REF names one image)
#   --edge            reserved: the explicit branch path — accepted and
#                     refused, loudly (a branch is not a release)
#   --allow-root      escape hatch for CI/disposable containers only
#   --                forward everything after this to scripts/install.sh
#                     (or scripts/update.sh on a --upgrade)
#   -h, --help        print this help and exit
#
# Environment overrides:
#   HEALTH_INSTALL_DIR       same as --dir
#   HEALTH_REF               same as --ref
#   HEALTH_BUNDLE            same as --offline
#   HEALTH_EXPECTED_SHA256   pin a known-good bundle SHA-256
#   HEALTH_IMAGE             same as --image
#
# Requires: bash >= 4, curl, tar, sha256sum (or 'shasum -a 256'), Docker.
# This script deliberately installs nothing for you; when a tool is
# missing it prints the official install page and exits.
#
# Exit codes: 0 ok · 1 usage/prerequisite/root refusal · 2 download/verify.
# Docs: https://health-assistant.io/docs

set -euo pipefail

# ── generated product config (do not edit; re-render from dev) ──────────────
readonly PRODUCT="health"
readonly TITLE="Health Assistant"
readonly REPO="health-assistant-io/health-assistant"
readonly BUNDLE_PREFIX="health-compose"
readonly ENV_PREFIX="HEALTH"
readonly CONTRACT_VERSION="2"
# Compatibility window: this bootstrap renders for contract 2 and still
# accepts a v1 bundle/manifest (contractVersion 1) so old releases keep
# installing and upgrading. A future v3 must bump this list deliberately.
readonly SUPPORTED_CONTRACT_VERSIONS="1 2"
# shellcheck disable=SC2088
# rendered as ~/<dir> on purpose; the code expands it explicitly via ${DIR/#\~/$HOME}
readonly DEFAULT_DIR="~/health-assistant"
readonly DOCS_URL="https://health-assistant.io/docs"
readonly MIN_RAM_GB="8"
readonly IMAGE_KEYS="backend frontend"
readonly SENSITIVE_BACKUPS="1"
# Empty in the stable alias; the release staging step writes the tag into the
# exact-tag asset (<product>-bootstrap-vX.Y.Z.sh). It cannot live in the
# filename alone: `curl ... | bash` sets $0 to `bash`, so the asset must know
# its release from its own content.
readonly REF_DEFAULT=""

if [ "${BASH_VERSINFO[0]}" -lt 4 ]; then
  printf 'error: bash >= 4 is required (this is bash %s).\n' "$BASH_VERSION" >&2
  exit 1
fi

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
else
  GREEN=''; YELLOW=''; NC=''
fi

info() { printf "${GREEN}==>${NC} %s\n" "$*"; }
warn() { printf "${YELLOW}warning:${NC} %s\n" "$*"; }
die()  { # die CODE MESSAGE
  printf 'error: %s\n' "$2" >&2
  exit "$1"
}
usage_error() { # usage_error MESSAGE
  printf 'error: %s\n' "$1" >&2
  printf 'Run with --help for usage.\n' >&2
  exit 1
}

print_help() {
  cat <<EOF
$TITLE bootstrap — installer contract $CONTRACT_VERSION

Resolves a stable release, downloads the source-free runtime bundle,
verifies its SHA-256 against SHA256SUMS, extracts it, and hands off to
the bundle's own scripts/install.sh. Never builds, never generates
secrets, never starts Compose, installs no packages, refuses to run as
root, and never overwrites an existing install's .env. A re-run on an
existing install offers the upgrade (asks first, backs up first) and
still re-runs that install's own installer when you decline.

Usage:
  curl -fsSL https://neuronection.com/install/$PRODUCT.sh | bash
  curl -fsSL https://neuronection.com/install/$PRODUCT.sh | bash -s -- --dry-run
  curl -fsSL https://neuronection.com/install/$PRODUCT.sh | bash -s -- --upgrade
  curl -fsSL https://neuronection.com/install/$PRODUCT.sh | bash -s -- --dir /srv/$PRODUCT -- --http-port 8090

Flags:
  --dir DIR         install directory (default: $DEFAULT_DIR)
  --ref REF         release tag (default: latest stable release; never a branch)
  --upgrade         update an existing install to the resolved release: take a
                    backup, move the pin, run the new release's update.sh
  --no-backup       skip the pre-upgrade backup (only with --upgrade)
  --allow-downgrade allow an explicit --ref/--upgrade to move to an older release
                    (an intentional rollback; refused otherwise)
  --dry-run         resolve + fetch + verify, print the hand-off, write nothing
  --version         print the bootstrap contract version + resolved release
  --check           print the install dir, installed/latest release and snapshot (read-only)
  --rollback        swap back to the previous tree kept by the last upgrade
  --offline BUNDLE  install from a local bundle (SHA256SUMS beside it)
  --image REF       override the image pin (advanced; KEY=REF names one image)
  --edge            reserved: the explicit branch path — refused, loudly
  --allow-root      escape hatch for CI/disposable containers only
  --                forward everything after this to scripts/install.sh
                    (or scripts/update.sh on a --upgrade)
  -h, --help        print this help and exit

Environment overrides:
  ${ENV_PREFIX}_INSTALL_DIR       same as --dir
  ${ENV_PREFIX}_REF               same as --ref
  ${ENV_PREFIX}_BUNDLE            same as --offline
  ${ENV_PREFIX}_EXPECTED_SHA256   pin a known-good bundle SHA-256
  ${ENV_PREFIX}_IMAGE             same as --image
  ${ENV_PREFIX}_UPGRADE           same as --upgrade (1/true/yes)
  ${ENV_PREFIX}_ALLOW_DOWNGRADE   same as --allow-downgrade (1/true/yes)

Exit codes: 0 ok · 1 usage/prerequisite/root refusal · 2 download/verify
Docs: $DOCS_URL
EOF
  exit 0
}

# env_opt SUFFIX -> value of ${ENV_PREFIX}_SUFFIX, or empty when unset
env_opt() {
  local name="${ENV_PREFIX}_${1}"
  printf '%s' "${!name:-}"
}

# legacy_env_rel -> the legacy env path relative to an install root, or empty.
# Health never reads, migrates or copies docker/.env (PHI isolation); career
# and study keep the read-only compatibility fallback.
legacy_env_rel() {
  case "$PRODUCT" in
    health) printf '' ;;
    *) printf 'docker/.env' ;;
  esac
}

need_cmd() { command -v "$1" >/dev/null 2>&1; }

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d' ' -f1
  else
    shasum -a 256 "$1" | cut -d' ' -f1
  fi
}

# state_install_dir FILE -> the install directory recorded in install.json.
# Schema v2 names `installDir`; an unversioned/older file names `dir`. The
# compatibility read is deliberate: --check must never rewrite old state.
state_install_dir() {
  local file="$1" dir=""
  if command -v python3 >/dev/null 2>&1; then
    dir="$(python3 -c '
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
print(data.get("installDir") or data.get("dir") or "")
' "$file" 2>/dev/null || true)"
  fi
  if [ -z "$dir" ]; then
    dir="$(sed -n 's/.*"installDir"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$file" 2>/dev/null | head -n1)"
  fi
  if [ -z "$dir" ]; then
    dir="$(sed -n 's/.*"dir"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$file" 2>/dev/null | head -n1)"
  fi
  printf '%s' "$dir"
}

# host_of URL -> hostname (scheme, path, query and port stripped)
host_of() {
  local h="$1"
  h="${h#*://}"
  h="${h%%/*}"
  h="${h%%\?*}"
  h="${h%%:*}"
  printf '%s' "$h"
}

# assert_host HOST ALLOWLIST LABEL -> die 2 on a host outside the allowlist
assert_host() {
  case ",$2," in
    *",$1,"*) return 0 ;;
  esac
  die 2 "unexpected host '$1' for $3 — aborting (allowed: $2); nothing was extracted."
}

# fetch URL DEST ALLOWLIST LABEL TIMEOUT -> 0 ok, 2 failed (one retry, then fail)
fetch() {
  local url="$1" dest="$2" allowed="$3" label="$4" timeout="$5" attempt effective
  for attempt in 1 2; do
    if effective="$(curl -fsSL --max-time "$timeout" -w '%{url_effective}' -o "$dest" "$url" 2>/dev/null)"; then
      assert_host "$(host_of "$effective")" "$allowed" "$label"
      return 0
    fi
    if [ "$attempt" -eq 1 ]; then
      warn "fetch of $label failed — retrying once ..."
      sleep 2
    fi
  done
  return 2
}

# api_latest_tag -> the latest stable tag on stdout, or failure. Prints
# the tag ONLY (nothing else) so callers may capture it.
api_latest_tag() {
  local effective tag
  effective="$(curl -fsSL --max-time 20 -w '%{url_effective}' -o "$TMP_DIR/api.json" \
    "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null)" || return 1
  [ "$(host_of "$effective")" = "api.github.com" ] || return 1
  tag="$(sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$TMP_DIR/api.json")"
  tag="${tag%%$'\n'*}"
  [ -n "$tag" ] || return 1
  case "$tag" in latest|main|master) return 1 ;; esac
  printf '%s' "$tag"
}

# filename_tag -> the tag encoded in this file's own name, or empty.
# The exact-tag asset (<product>-bootstrap-vX.Y.Z.sh) knows its release.
filename_tag() {
  local base
  base="$(basename "$0")"
  case "$base" in
    "$PRODUCT-bootstrap-v"[0-9]*.[0-9]*.[0-9]*.sh)
      local tag="v${base#"$PRODUCT-bootstrap-v"}"
      printf '%s' "${tag%.sh}"
      ;;
  esac
}

# resolve_ref -> sets REF from --ref, this file's own name, or the GitHub
# API; never falls back to a branch.
REF=""
RESOLVED_REF=""
resolve_ref() {
  if [ "$EDGE_MODE" -eq 1 ]; then
    die 2 "--edge selects a branch, which is not a release — a branch has no release assets to verify. This bootstrap installs releases only; pass --ref vX.Y.Z."
  fi
  if [ -n "$RESOLVED_REF" ]; then
    REF="$RESOLVED_REF"
    info "Updating to release: $REF"
    return 0
  fi
  if [ -n "$REF_FLAG" ]; then
    case "$REF_FLAG" in
      latest|main|master)
        die 1 "refusing mutable ref '$REF_FLAG' — pass an explicit release tag (e.g. vX.Y.Z). The release alias resolves a stable tag itself."
        ;;
    esac
    REF="$REF_FLAG"
    info "Installing release: $REF (explicit)"
    return 0
  fi
  if [ -n "$REF_DEFAULT" ]; then
    REF="$REF_DEFAULT"
    info "Installing release: $REF (pinned by this asset)"
    return 0
  fi
  REF="$(filename_tag)"
  if [ -n "$REF" ]; then
    info "resolving the tag $REF from this file's name (no API call)."
    return 0
  fi
  info "Resolving the latest stable release ..."
  REF="$(api_latest_tag)" || die 2 "could not resolve the latest release of $REPO (GitHub API unreachable). This bootstrap never falls back to a branch — pass --ref vX.Y.Z or use --offline BUNDLE."
  info "Latest stable release: $REF"
}

# join_args ARGS... -> space-joined, for printing the hand-off command
join_args() {
  local out="" a
  for a in "$@"; do
    out="${out:+$out }$a"
  done
  printf '%s' "$out"
}

# version_cmp A B -> prints -1 (A older), 0 (equal) or 1 (A newer).
# Numeric components plus semver prerelease precedence: a stable release
# beats any prerelease of the same core, and prerelease identifiers compare
# field by field (numeric before alphanumeric; a shorter identifier list is
# older when it is a prefix of the longer one) — rc.4 > rc.1, rc.10 > rc.9.
# No `sort -V` because BSD/macOS sort lacks it.
version_cmp() {
  local LC_COLLATE=C
  local a="${1#v}" b="${2#v}" i x y a_pre="" b_pre=""
  case "$a" in *-*) a_pre="${a#*-}"; a="${a%%-*}" ;; esac
  case "$b" in *-*) b_pre="${b#*-}"; b="${b%%-*}" ;; esac
  local IFS=.
  # shellcheck disable=SC2206
  local A=($a) B=($b)
  for i in 0 1 2 3; do
    x="${A[$i]:-0}"; y="${B[$i]:-0}"
    case "$x$y" in *[!0-9]*) printf '%s' '0'; return 0 ;; esac
    if [ "$((10#$x))" -gt "$((10#$y))" ]; then printf '%s' '1'; return 0; fi
    if [ "$((10#$x))" -lt "$((10#$y))" ]; then printf '%s' '-1'; return 0; fi
  done
  [ -n "$a_pre" ] || [ -n "$b_pre" ] || { printf '%s' '0'; return 0; }
  [ -n "$a_pre" ] || { printf '%s' '1'; return 0; }
  [ -n "$b_pre" ] || { printf '%s' '-1'; return 0; }
  [ "$a_pre" = "$b_pre" ] && { printf '%s' '0'; return 0; }
  # shellcheck disable=SC2206
  local PA=($a_pre) PB=($b_pre)
  local n=${#PA[@]}
  [ "${#PB[@]}" -gt "$n" ] && n="${#PB[@]}"
  local p q pnum qnum
  for ((i = 0; i < n; i++)); do
    p="${PA[$i]:-}"; q="${PB[$i]:-}"
    [ -z "$p" ] && { printf '%s' '-1'; return 0; }
    [ -z "$q" ] && { printf '%s' '1'; return 0; }
    [ "$p" = "$q" ] && continue
    case "$p" in *[!0-9]*) pnum=0 ;; *) pnum=1 ;; esac
    case "$q" in *[!0-9]*) qnum=0 ;; *) qnum=1 ;; esac
    if [ "$pnum" -eq 1 ] && [ "$qnum" -eq 0 ]; then printf '%s' '-1'; return 0; fi
    if [ "$pnum" -eq 0 ] && [ "$qnum" -eq 1 ]; then printf '%s' '1'; return 0; fi
    if [ "$pnum" -eq 1 ]; then
      if [ "$((10#$p))" -lt "$((10#$q))" ]; then printf '%s' '-1'; else printf '%s' '1'; fi
      return 0
    fi
    if [ "$p" \< "$q" ]; then printf '%s' '-1'; else printf '%s' '1'; fi
    return 0
  done
  printf '%s' '0'
}

# has_terminal -> an interactive terminal exists even when stdin is the
# piped script. Decided on stdout/stderr, never on stdin: `curl | bash`
# always has a pipe on fd 0 (reading it would consume the script body),
# while a CI/command-substitution run has pipes on all three.
has_terminal() {
  [ -t 1 ] || [ -t 2 ]
}

# ask_yes_no PROMPT -> 0 on y/yes. Reads /dev/tty when stdin is the piped
# script; a missing terminal reads as "no".
ask_yes_no() {
  local ans=""
  printf '%s' "$1" >&2
  if [ -t 0 ]; then
    read -r ans || ans=""
  else
    read -r ans < /dev/tty || ans=""
  fi
  case "$ans" in y|Y|yes|YES) return 0 ;; *) return 1 ;; esac
}

# hand_off SCRIPT ARGS... -> run a bundle script from the install directory,
# reattaching the tty when this script was piped. Runs as a child (not exec)
# so the EXIT trap cleans the staging dir and the exit code is preserved.
hand_off() {
  local script="$1"; shift
  if [ ! -t 0 ] && { : < /dev/tty; } 2>/dev/null; then
    bash "$script" "$@" < /dev/tty
  else
    # Never let a child read the remaining bootstrap text from a `curl | bash`
    # pipe; without a tty it gets EOF instead of consuming the script.
    bash "$script" "$@" < /dev/null
  fi
  exit $?
}

# snapshot_backup_env -> set the explicit local-snapshot posture before the
# pre-upgrade backup: when no key/age and no remote are configured, the
# snapshot is allowed unencrypted (mode 600) with a warning; when a remote
# is configured without encryption the upgrade is refused.
SNAPSHOT_NEEDS_CRYPTO=0
snapshot_backup_env() {
  local envf="" has_crypto=0 has_remote=0 legacy
  legacy="$(legacy_env_rel)"
  if [ -f "$DIR/.env" ]; then
    envf="$DIR/.env"
  elif [ -n "$legacy" ] && [ -f "$DIR/$legacy" ]; then
    envf="$DIR/$legacy"
  fi
  [ -n "$envf" ] || return 0
  grep -qE '^(BACKUP_ENCRYPTION_KEY|BACKUP_AGE_RECIPIENT|SA_BACKUP_AGE_RECIPIENT)=' "$envf" && has_crypto=1
  grep -qE '^(BACKUP_REMOTE|BACKUP_DESTINATION|SA_BACKUP_RCLONE_REMOTE|SA_BACKUP_S3_URI|SA_BACKUP_AZURE_URL)=' "$envf" && has_remote=1
  if [ "$has_crypto" -eq 0 ] && [ "$has_remote" -eq 0 ]; then
    if [ "$SENSITIVE_BACKUPS" -eq 1 ]; then
      # PHI policy: encryption is the default, so an unencrypted snapshot is
      # an explicit, informed choice — asked BEFORE the upgrade prompt so the
      # operator never agrees to an upgrade whose snapshot cannot be trusted.
      warn "no backup encryption configured — this instance holds sensitive data and the local pre-upgrade snapshot would be UNENCRYPTED (mode 600)."
      printf '    Set BACKUP_AGE_RECIPIENT (or BACKUP_ENCRYPTION_KEY) to encrypt it.\n' >&2
      if [ "${BACKUP_ALLOW_UNENCRYPTED:-0}" = "1" ]; then
        # Explicit non-interactive consent (CI/drill): local-only, never off-host.
        warn "unencrypted snapshot explicitly allowed via BACKUP_ALLOW_UNENCRYPTED=1 (local only)."
      elif [ "$NO_BACKUP" -eq 1 ]; then
        warn "--no-backup: this upgrade will run with NO snapshot of sensitive data."
      elif ! has_terminal; then
        die 1 "refusing an unencrypted snapshot of sensitive data without explicit consent. Set BACKUP_AGE_RECIPIENT, or re-run interactively. Nothing was downloaded or changed."
      elif ! ask_yes_no "    Continue with an UNENCRYPTED local snapshot anyway? [y/N] "; then
        die 1 "aborted — configure backup encryption (BACKUP_AGE_RECIPIENT) or pass --no-backup explicitly. Nothing was downloaded or changed."
      else
        export BACKUP_ALLOW_UNENCRYPTED="${BACKUP_ALLOW_UNENCRYPTED:-1}"
      fi
    else
      warn "no backup encryption configured — the local pre-upgrade snapshot is unencrypted (mode 600). Set BACKUP_AGE_RECIPIENT if you want it encrypted."
      export BACKUP_ALLOW_UNENCRYPTED="${BACKUP_ALLOW_UNENCRYPTED:-1}"
    fi
  elif [ "$has_crypto" -eq 0 ] && [ "$has_remote" -eq 1 ]; then
    SNAPSHOT_NEEDS_CRYPTO=1
  fi
}

# backup_check -> ask the current tree's backup script whether the snapshot
# can run (new releases support --check; older ones are warned and left to
# fail loudly at backup time).
backup_check() {
  local script="$DIR/scripts/backup.sh"
  [ -f "$script" ] || { warn "no scripts/backup.sh — the pre-upgrade snapshot cannot be verified."; return 0; }
  if grep -q -- '--check' "$script" 2>/dev/null; then
    # The backup runs Docker/Compose; a piped bootstrap's stdin is the rest
    # of this script. Give the child /dev/null so `docker compose exec` can
    # never drain the script (which otherwise exits silently after backup).
    ( cd "$DIR" && bash scripts/backup.sh --check </dev/null )
  else
    warn "this release's backup script has no --check; the snapshot runs after the download and may fail."
    return 0
  fi
}


# lock_install -> one install/upgrade per directory at a time. flock is
# Linux util-linux; macOS lacks it (warn and continue). The lock file lives in
# the install dir; the kernel releases it on exit.
lock_install() {
  command -v flock >/dev/null 2>&1 || { warn "flock not available — skipping the concurrent-run lock."; return 0; }
  # One lock per install tree, shared with install/update/backup/restore.
  # It lives BESIDE the install dir (<dir>.installer.lock) so the path is the
  # same before the dir exists (fresh install) and afterwards; every child
  # script reuses it via the exported NEURONECTION_LOCK_FILE.
  local lockfile="${DIR%/}.installer.lock"
  exec 9>"$lockfile" || { warn "could not create $lockfile — skipping the lock."; return 0; }
  if ! flock -n 9; then
    die 1 "another install or upgrade is already running for $DIR — wait for it to finish."
  fi
  # The child installer/updater/backup must not take the same lock again
  # (flock is per open file description; a second open would deadlock).
  export NEURONECTION_LOCK_HELD=1
  export NEURONECTION_LOCK_FILE="$lockfile"
}

# ── parse flags ──────────────────────────────────────────────────────────────
DIR_FLAG=""; REF_FLAG=""; OFFLINE_FLAG=""
USER_IMAGES=(); FORWARD_ARGS=()
DRY_RUN=0; VERSION_MODE=0; CHECK_MODE=0; ALLOW_ROOT=0; EDGE_MODE=0; UPGRADE=0; NO_BACKUP=0; ALLOW_DOWNGRADE=0; ROLLBACK=0
case "$(env_opt UPGRADE)" in
  1|true|TRUE|yes|YES) UPGRADE=1 ;;
esac
case "$(env_opt ALLOW_DOWNGRADE)" in
  1|true|TRUE|yes|YES) ALLOW_DOWNGRADE=1 ;;
esac

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help) print_help ;;
    --dir) [ "$#" -ge 2 ] || usage_error "--dir needs a value"; DIR_FLAG="$2"; shift ;;
    --ref) [ "$#" -ge 2 ] || usage_error "--ref needs a value"; REF_FLAG="$2"; shift ;;
    --offline) [ "$#" -ge 2 ] || usage_error "--offline needs a bundle path"; OFFLINE_FLAG="$2"; shift ;;
    --image) [ "$#" -ge 2 ] || usage_error "--image needs a value"; USER_IMAGES+=("$2"); shift ;;
    --upgrade) UPGRADE=1 ;;
    --no-backup) NO_BACKUP=1 ;;
    --allow-downgrade) ALLOW_DOWNGRADE=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --version) VERSION_MODE=1 ;;
    --check) CHECK_MODE=1 ;;
    --rollback) ROLLBACK=1 ;;
    --edge) EDGE_MODE=1 ;;
    --allow-root) ALLOW_ROOT=1 ;;
    --) shift; FORWARD_ARGS=("$@"); break ;;
    -*) usage_error "unknown flag: $1" ;;
    *) usage_error "unexpected argument: $1 (flags only before --)" ;;
  esac
  shift
done

# flags win over the environment; the environment over the rendered default
DIR_FLAG="${DIR_FLAG:-$(env_opt INSTALL_DIR)}"
REF_FLAG="${REF_FLAG:-$(env_opt REF)}"
OFFLINE_FLAG="${OFFLINE_FLAG:-$(env_opt BUNDLE)}"
env_image="$(env_opt IMAGE)"
[ -z "$env_image" ] || USER_IMAGES+=("$env_image")
[ -z "$REF_FLAG" ] || [ "$EDGE_MODE" -eq 0 ] || usage_error "--ref and --edge are mutually exclusive"
case "${REF_FLAG:-}" in
  latest|main|master)
    usage_error "refusing mutable ref '$REF_FLAG' — pass an explicit release tag (e.g. vX.Y.Z). The release alias resolves a stable tag itself."
    ;;
esac
if [ "$EDGE_MODE" -eq 1 ]; then
  die 2 "--edge selects a branch, which is not a release — a branch has no release assets to verify. This bootstrap installs releases only; pass --ref vX.Y.Z."
fi
[ "$ROLLBACK" -eq 0 ] || [ "$UPGRADE" -eq 0 ] || usage_error "--rollback and --upgrade are mutually exclusive"
[ "$ROLLBACK" -eq 0 ] || [ -z "$REF_FLAG" ] || usage_error "--rollback does not take --ref"

# ── root refusal ─────────────────────────────────────────────────────────────
# --version may probe as root (it installs nothing); everything else may not.
if [ "${EUID:-$(id -u)}" -eq 0 ] && [ "$ALLOW_ROOT" -ne 1 ] && [ "$VERSION_MODE" -ne 1 ] && [ "$CHECK_MODE" -ne 1 ]; then
  die 1 "refusing to run as root — re-run as a normal user. --allow-root exists for CI/disposable containers only."
fi
# The bundle's install.sh/update.sh re-check root; carry the explicit escape
# hatch into the hand-off so --allow-root does not die one layer down.
if [ "$ALLOW_ROOT" -eq 1 ]; then export ALLOW_ROOT=1; fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

# ── --version: the contract line first, then a best-effort release ───────────
if [ "$VERSION_MODE" -eq 1 ]; then
  printf 'bootstrap contract: %s\n' "$CONTRACT_VERSION"
  printf 'product: %s (%s)\n' "$PRODUCT" "$TITLE"
  if [ -n "$REF_FLAG" ]; then
    printf 'resolved release: %s (explicit)\n' "$REF_FLAG"
  elif [ -n "$REF_DEFAULT" ]; then
    printf 'resolved release: %s (pinned by this asset)\n' "$REF_DEFAULT"
  elif [ -n "$OFFLINE_FLAG" ]; then
    printf 'resolved release: offline bundle %s\n' "$(basename "$OFFLINE_FLAG")"
  else
    pinned="$(filename_tag)"
    if [ -n "$pinned" ]; then
      printf 'resolved release: %s (pinned by this file'\''s name)\n' "$pinned"
    elif need_cmd curl && resolved="$(api_latest_tag)"; then
      printf 'resolved release: %s (latest stable)\n' "$resolved"
    else
      printf 'resolved release: unresolved (GitHub API unreachable; pass --ref)\n'
    fi
  fi
  exit 0
fi

# ── --check: read-only status (no Docker, no writes) ─────────────────────────
if [ "$CHECK_MODE" -eq 1 ]; then
  CHECK_DIR="${DIR_FLAG:-$DEFAULT_DIR}"
  CHECK_DIR="${CHECK_DIR/#\~/$HOME}"
  CHECK_DIR="${CHECK_DIR%/}"
  if [ -z "$DIR_FLAG" ] && [ ! -d "$CHECK_DIR" ]; then
    state_file="${NEURONECTION_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/neuronection}/$PRODUCT/install.json"
    if [ -f "$state_file" ]; then
      state_dir="$(state_install_dir "$state_file")"
      [ -n "$state_dir" ] && [ -d "$state_dir" ] && CHECK_DIR="$state_dir"
    fi
  fi
  # BACKUP_DIR may be configured only in the install's env file; the product
  # backup scripts read it there, and --check must report the same snapshot.
  if [ -z "${BACKUP_DIR:-}" ]; then
    check_env=""
    if [ -f "$CHECK_DIR/.env" ]; then
      check_env="$CHECK_DIR/.env"
    else
      legacy="$(legacy_env_rel)"
      if [ -n "$legacy" ] && [ -f "$CHECK_DIR/$legacy" ]; then
        check_env="$CHECK_DIR/$legacy"
      fi
    fi
    if [ -n "$check_env" ]; then
      BACKUP_DIR="$(sed -n 's/^[[:space:]]*BACKUP_DIR[[:space:]]*=[[:space:]]*//p' "$check_env" | tail -n1)"
      BACKUP_DIR="${BACKUP_DIR%\"}"; BACKUP_DIR="${BACKUP_DIR#\"}"
      BACKUP_DIR="${BACKUP_DIR%\'}"; BACKUP_DIR="${BACKUP_DIR#\'}"
    fi
  fi
  installed=""
  [ -f "$CHECK_DIR/manifest.json" ] && installed="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$CHECK_DIR/manifest.json" | head -n1)"
  latest=""
  if [ -n "$OFFLINE_FLAG" ] && [ -f "$(dirname "$OFFLINE_FLAG")/manifest.json" ]; then
    latest="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$(dirname "$OFFLINE_FLAG")/manifest.json" | head -n1)"
  elif need_cmd curl; then
    latest="$(api_latest_tag 2>/dev/null || true)"
  fi
  # shellcheck disable=SC2012  # backup names are product-controlled
  snapshot="$(ls -1t "$CHECK_DIR"/backups/*.tar.gz* ${BACKUP_DIR:+"$BACKUP_DIR"/*.tar.gz*} "${XDG_DATA_HOME:-$HOME/.local/share}/neuronection/$PRODUCT/backups"/*.tar.gz* 2>/dev/null | head -n1 || true)"
  printf 'install dir: %s\n' "$CHECK_DIR"
  printf 'installed release: %s\n' "${installed:-unknown}"
  printf 'latest stable: %s\n' "${latest:-unresolved}"
  printf 'latest snapshot: %s\n' "${snapshot:-none}"
  exit 0
fi

# ── prerequisites: this script installs nothing, ever ────────────────────────
for cmd in curl tar; do
  need_cmd "$cmd" || die 1 "'$cmd' is required but not installed."
done
if ! need_cmd sha256sum && ! need_cmd shasum; then
  die 1 "sha256sum (or 'shasum -a 256') is required but not installed."
fi
if ! need_cmd docker; then
  die 1 "Docker is required before this bootstrap can continue.
  Install it for your platform: https://docs.docker.com/engine/install/
  (This script deliberately installs no system packages for you.)"
fi

# RAM hint (never a hard fail; containers may not expose meminfo)
if [ -r /proc/meminfo ]; then
  RAM_MB="$(awk '/^MemTotal:/ {printf "%d", $2 / 1024; exit}' /proc/meminfo)"
  if [ -n "${RAM_MB:-}" ] && [ "$RAM_MB" -lt $((MIN_RAM_GB * 1024)) ]; then
    warn "host RAM is ~${RAM_MB}MB; $TITLE wants ${MIN_RAM_GB}GB — the stack may struggle."
  fi
fi

if [ -f "$0" ] && [ -r "$0" ]; then
  info "This bootstrap: $(basename "$0") (SHA-256 $(sha256_of "$0"))"
else
  info "Piped bootstrap — to verify it, download it first and compare its SHA-256 against the release's SHA256SUMS."
fi

# ── target directory ─────────────────────────────────────────────────────────
DIR="${DIR_FLAG:-$DEFAULT_DIR}"
DIR="${DIR/#\~/$HOME}"
DIR="${DIR%/}"
# A previous --dir install records its location in XDG state; a bare re-run
# without --dir should find it instead of creating a second tree.
if [ -z "$DIR_FLAG" ] && [ -z "$(env_opt INSTALL_DIR)" ] && [ ! -d "$DIR" ]; then
  state_file="${NEURONECTION_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/neuronection}/$PRODUCT/install.json"
  if [ -f "$state_file" ]; then
    state_dir="$(state_install_dir "$state_file")"
    if [ -n "$state_dir" ] && [ -d "$state_dir" ]; then
      info "Using the recorded install directory: $state_dir"
      DIR="$state_dir"
    fi
  fi
fi

# ── --rollback: swap the previous tree back ──────────────────────────────────
if [ "$ROLLBACK" -eq 1 ]; then
  [ -d "${DIR}.old" ] || die 1 "no previous tree at ${DIR}.old — nothing to roll back to."
  if [ "$DRY_RUN" -eq 1 ]; then
    info "Dry run OK — would restore ${DIR}.old over $DIR (current tree kept as ${DIR}.failed)."
    exit 0
  fi
  lock_install
  rm -rf "${DIR}.failed"
  [ -d "$DIR" ] && mv "$DIR" "${DIR}.failed" || true
  mv "${DIR}.old" "$DIR" || die 1 "could not restore ${DIR}.old over ${DIR}."
  info "Restored the previous tree; the replaced tree is at ${DIR}.failed."
  info "Start the previous release: cd $DIR && bash scripts/update.sh --no-pull"
  info "If the failed release migrated the schema, restore the pre-upgrade snapshot."
  exit 0
fi

# ── existing install: offer the upgrade, never a silent one ──────────────────
# A re-run stays the repair primitive: decline, no terminal, or already-latest
# hands off to the existing installer exactly as before. `--upgrade` (or an
# interactive yes) is the only path that falls through to the bundle swap and
# the new release's scripts/update.sh — never a new manifest's pins onto an
# old tree, never a silent migration.
UPGRADE_MODE=0
EXISTING_FOUND=0
installed_version=""; candidate_version=""; vcmp=0; behind=0; ahead=0
if [ -d "$DIR" ] && [ -f "$DIR/scripts/install.sh" ]; then
  EXISTING_FOUND=1
  [ "$DRY_RUN" -eq 1 ] || lock_install
  if [ -f "$DIR/installer.json" ]; then
    installed_product="$(sed -n 's/.*"product"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$DIR/installer.json" | head -n1)"
    if [ -n "$installed_product" ] && [ "$installed_product" != "$PRODUCT" ]; then
      die 1 "target directory '$DIR' holds '$installed_product', not $PRODUCT — refusing to touch it. Choose another --dir."
    fi
  fi
  installed_version=""
  if [ -f "$DIR/manifest.json" ]; then
    installed_version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$DIR/manifest.json" | head -n1)"
  else
    warn "the installed release has no readable manifest.json — the upgrade check is skipped; pass --ref vX.Y.Z to force a release."
  fi
  candidate_version=""
  if [ -n "$REF_FLAG" ]; then
    candidate_version="${REF_FLAG#v}"
  elif [ -n "$REF_DEFAULT" ]; then
    candidate_version="${REF_DEFAULT#v}"
  elif [ -z "$OFFLINE_FLAG" ]; then
    candidate_version="$(filename_tag)"
    candidate_version="${candidate_version#v}"
    if [ -z "$candidate_version" ] && { [ -n "$installed_version" ] || [ "$UPGRADE" -eq 1 ]; }; then
      candidate_version="$(api_latest_tag 2>/dev/null || true)"
      candidate_version="${candidate_version#v}"
    fi
  elif [ -f "$(dirname "$OFFLINE_FLAG")/manifest.json" ]; then
    candidate_version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$(dirname "$OFFLINE_FLAG")/manifest.json" | head -n1)"
  fi
  vcmp=0
  if [ -n "$candidate_version" ] && [ -n "$installed_version" ]; then
    vcmp="$(version_cmp "$candidate_version" "$installed_version")"
  fi
  behind=0; ahead=0
  [ "$vcmp" = "1" ] && behind=1
  [ "$vcmp" = "-1" ] && ahead=1
  # A same-version --upgrade is the repair primitive, not a release change:
  # it hands off to the existing installer and extracts nothing, so it must
  # not demand a pre-upgrade snapshot (PHI consent included). The gate below
  # still applies to a real upgrade/downgrade and to an explicit --ref.
  same_version_repair=0
  if [ -n "$installed_version" ] && [ -n "$candidate_version" ] \
      && [ "$vcmp" -eq 0 ] && [ -z "$REF_FLAG" ]; then
    same_version_repair=1
  fi

  # Backup posture BEFORE the upgrade prompt: the operator must not agree to
  # an upgrade whose snapshot cannot be taken (or, for PHI, cannot be
  # trusted). Every check here is read-only; the real snapshot still happens
  # after the bundle has been downloaded and verified.
  if [ "$NO_BACKUP" -eq 0 ] && [ "$DRY_RUN" -eq 0 ] \
      && [ "$same_version_repair" -eq 0 ] \
      && { [ "$UPGRADE" -eq 1 ] || [ "$behind" -eq 1 ] || [ "$ahead" -eq 1 ]; }; then
    snapshot_backup_env
    if [ "$SNAPSHOT_NEEDS_CRYPTO" -eq 1 ]; then
      die 1 "a backup destination is configured without encryption — refusing to upload the pre-upgrade snapshot unencrypted. Set BACKUP_AGE_RECIPIENT (or a key), or re-run with --no-backup explicitly. Nothing was downloaded."
    fi
    if ! backup_check; then
      die 1 "the pre-upgrade backup is not ready (see above). Fix it, or re-run with --no-backup to skip the snapshot explicitly. Nothing was downloaded or changed."
    fi
  fi

  if [ "$UPGRADE" -eq 1 ]; then
    if [ -z "$REF_FLAG" ] && [ -z "$OFFLINE_FLAG" ] && [ -z "$candidate_version" ]; then
      die 2 "could not resolve the release to upgrade to (GitHub API unreachable). Pass --ref vX.Y.Z, or use --offline BUNDLE."
    fi
    if [ "$ahead" -eq 1 ] && [ "$ALLOW_DOWNGRADE" -ne 1 ]; then
      die 1 "installed v${installed_version} is ahead of the requested release v${candidate_version} — refusing a downgrade. Pass --allow-downgrade for an intentional rollback."
    fi
    if [ "$same_version_repair" -eq 1 ]; then
      info "Already on the latest stable release (v${installed_version}) — re-running the installer to repair, nothing to upgrade."
    else
      UPGRADE_MODE=1
    fi
  elif [ "$behind" -eq 1 ]; then
    if [ -n "$REF_FLAG" ] || [ -n "$REF_DEFAULT" ]; then
      info "Existing install found in $DIR — v${installed_version} (requested release: v${candidate_version})."
    else
      info "Existing install found in $DIR — v${installed_version} (latest stable: v${candidate_version})."
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
      info "Dry run — the upgrade would download v${candidate_version}, take a backup, then run the new release's update.sh."
      UPGRADE_MODE=1
    elif has_terminal; then
      if ask_yes_no "    Upgrade to v${candidate_version} now? A local snapshot is taken first (encrypted when a backup key is configured), then the image pin moves, migrations run and health is checked; the previous pin is kept for rollback. [y/N] "; then
        UPGRADE_MODE=1
      else
        info "Not upgrading. To update later:"
        if [ -n "$REF_FLAG" ]; then
          printf '    curl -fsSL https://neuronection.com/install/%s.sh | bash -s -- --upgrade --ref %s\n' "$PRODUCT" "$REF_FLAG"
        else
          printf '    curl -fsSL https://neuronection.com/install/%s.sh | bash -s -- --upgrade\n' "$PRODUCT"
        fi
      fi
    else
      info "No terminal to ask: nothing was upgraded. Re-run with --upgrade:"
      if [ -n "$REF_FLAG" ]; then
        printf '    curl -fsSL https://neuronection.com/install/%s.sh | bash -s -- --upgrade --ref %s\n' "$PRODUCT" "$REF_FLAG"
      else
        printf '    curl -fsSL https://neuronection.com/install/%s.sh | bash -s -- --upgrade\n' "$PRODUCT"
      fi
    fi
  elif [ "$ahead" -eq 1 ]; then
    if [ -n "$REF_FLAG" ] || [ -n "$REF_DEFAULT" ]; then
      info "Existing install found in $DIR — v${installed_version} is newer than the requested release v${candidate_version}; nothing to upgrade. Re-run with --upgrade --allow-downgrade for an intentional rollback."
    else
      info "Existing install found in $DIR — v${installed_version} is ahead of the latest stable (v${candidate_version}); nothing to upgrade."
    fi
  else
    info "Existing install found in $DIR — re-running its own installer (nothing downloaded, .env untouched)."
  fi

  if [ "$UPGRADE_MODE" -eq 1 ] && [ -z "$REF_FLAG" ] && [ -n "$candidate_version" ]; then
    RESOLVED_REF="v${candidate_version}"
  fi
  if [ "$UPGRADE_MODE" -eq 1 ]; then
    if [ "$behind" -eq 1 ]; then
      info "Upgrading v${installed_version} → v${candidate_version} ..."
    elif [ "$ahead" -eq 1 ]; then
      info "Downgrading v${installed_version} → v${candidate_version} (--allow-downgrade) ..."
    elif [ -n "$candidate_version" ]; then
      info "Updating to v${candidate_version} ..."
    elif [ -n "$OFFLINE_FLAG" ] && [ -f "$(dirname "$OFFLINE_FLAG")/manifest.json" ]; then
      offline_version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$(dirname "$OFFLINE_FLAG")/manifest.json" | head -n1)"
      info "Updating to v${offline_version:-unknown} (offline) ..."
    else
      info "Running the release's updater ..."
    fi
  fi

  if [ "$UPGRADE_MODE" -eq 0 ]; then
    # A user --image and forwarded flags go to the existing installer too: an
    # old tree that does not understand them fails loudly, never silently.
    EXISTING_ARGS=()
    for img in ${USER_IMAGES[@]+"${USER_IMAGES[@]}"}; do
      case "$img" in
        *=*) pin="$img" ;;
        *)
          case "$IMAGE_KEYS" in
            *" "*) die 1 "this product has multiple images — pass --image KEY=REF for each (keys: $IMAGE_KEYS)" ;;
          esac
          pin="${IMAGE_KEYS%% *}=$img"
          ;;
      esac
      EXISTING_ARGS+=(--image "$pin")
    done
    EXISTING_ARGS+=(${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"})
    if [ "$DRY_RUN" -eq 1 ]; then
      info "Dry run OK — the existing installer would run next:"
      printf '  Hand-off:   cd %s && bash scripts/install.sh %s\n' \
        "$DIR" "$(join_args ${EXISTING_ARGS[@]+"${EXISTING_ARGS[@]}"})"
      exit 0
    fi
    cd "$DIR"
    info "Handing off to the existing install's own installer (interactive questions go to your terminal)."
    hand_off scripts/install.sh ${EXISTING_ARGS[@]+"${EXISTING_ARGS[@]}"}
  fi
fi
if [ "$UPGRADE" -eq 1 ] && [ "$EXISTING_FOUND" -eq 0 ]; then
  die 1 "--upgrade found no install in $DIR — check --dir, or run without --upgrade to install a fresh copy."
fi
if [ "$NO_BACKUP" -eq 1 ] && [ "$UPGRADE_MODE" -eq 0 ]; then
  warn "--no-backup only applies with an upgrade; nothing to skip."
fi
if [ "$ALLOW_DOWNGRADE" -eq 1 ] && [ "$UPGRADE" -eq 0 ]; then
  warn "--allow-downgrade only applies with --upgrade/--ref; nothing to allow."
fi

# A non-empty directory without an installer is user data — refuse, do not touch.
if [ "$UPGRADE_MODE" -eq 0 ] && [ -d "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ]; then
  die 1 "target directory '$DIR' already exists and is not empty, and holds no installer to re-run.
    Move it aside, then re-run this command:  mv '$DIR' '${DIR}.bak'
    Or choose another location:              --dir /new/path"
fi

if [ "$EXISTING_FOUND" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then lock_install; fi

# ── resolve the release and locate the bundle ────────────────────────────────
BUNDLE_FILE=""; BUNDLE_NAME=""; SUMS_FILE=""; MANIFEST_FILE=""
RELEASE_DESC=""; BUNDLE_DESC=""

if [ -n "$OFFLINE_FLAG" ]; then
  [ -f "$OFFLINE_FLAG" ] || die 2 "--offline bundle not found: $OFFLINE_FLAG"
  info "Offline mode: using $OFFLINE_FLAG (SHA256SUMS beside it)."
  BUNDLE_FILE="$OFFLINE_FLAG"
  BUNDLE_NAME="$(basename "$OFFLINE_FLAG")"
  SUMS_FILE="$(dirname "$OFFLINE_FLAG")/SHA256SUMS"
  MANIFEST_FILE="$(dirname "$OFFLINE_FLAG")/manifest.json"
  RELEASE_DESC="offline bundle"
  BUNDLE_DESC="$OFFLINE_FLAG"
  if [ ! -f "$MANIFEST_FILE" ]; then
    if [ "$UPGRADE_MODE" -eq 1 ] && [ "${#USER_IMAGES[@]}" -eq 0 ]; then
      die 2 "an offline upgrade needs manifest.json beside the bundle (or --image) — without a new pin the updater would keep the current release. Nothing was extracted."
    fi
    warn "no manifest.json beside the offline bundle — no image pins will be forwarded."
    MANIFEST_FILE=""
  fi
  [ -z "$REF_FLAG" ] || warn "--ref is ignored in --offline mode."
else
  resolve_ref
  info "Fetching the release assets of $REF ..."
  base_url="https://github.com/$REPO/releases/download/$REF"
  BUNDLE_NAME="${BUNDLE_PREFIX}-${REF}.tar.gz"
  RELEASE_DESC="$REF"
  BUNDLE_DESC="$base_url/$BUNDLE_NAME"
  fetch "$base_url/$BUNDLE_NAME" "$TMP_DIR/$BUNDLE_NAME" \
      "github.com,objects.githubusercontent.com,release-assets.githubusercontent.com" "the runtime bundle" 180 \
    || die 2 "fetch failed: $BUNDLE_DESC — check the ref '$REF' and your network."
  fetch "$base_url/manifest.json" "$TMP_DIR/manifest.json" \
      "github.com,objects.githubusercontent.com,release-assets.githubusercontent.com" "the release manifest" 60 \
    || die 2 "fetch failed: $base_url/manifest.json — check the ref '$REF' and your network."
  fetch "$base_url/SHA256SUMS" "$TMP_DIR/SHA256SUMS" \
      "github.com,objects.githubusercontent.com,release-assets.githubusercontent.com" "SHA256SUMS" 60 \
    || die 2 "fetch failed: $base_url/SHA256SUMS — check the ref '$REF' and your network."
  BUNDLE_FILE="$TMP_DIR/$BUNDLE_NAME"
  MANIFEST_FILE="$TMP_DIR/manifest.json"
  SUMS_FILE="$TMP_DIR/SHA256SUMS"
fi

# ── verify BEFORE extraction: fail closed ────────────────────────────────────
EXPECTED_SHA="$(env_opt EXPECTED_SHA256)"
if [ ! -f "$SUMS_FILE" ] && [ -z "$EXPECTED_SHA" ]; then
  die 2 "no SHA256SUMS beside '$BUNDLE_NAME' and ${ENV_PREFIX}_EXPECTED_SHA256 is unset — refusing to install an unverified bundle."
fi

ACTUAL_SHA="$(sha256_of "$BUNDLE_FILE")"
info "Bundle SHA-256: $ACTUAL_SHA"

if [ -f "$SUMS_FILE" ]; then
  sums_bundle_sha="$(awk -v f="$BUNDLE_NAME" '$2 == f || $2 == "./" f {print $1; exit}' "$SUMS_FILE")"
  [ -n "$sums_bundle_sha" ] \
    || die 2 "SHA256SUMS has no entry for '$BUNDLE_NAME' — refusing to install an unverified bundle."
  [ "$ACTUAL_SHA" = "$sums_bundle_sha" ] \
    || die 2 "SHA-256 mismatch for '$BUNDLE_NAME' (SHA256SUMS says $sums_bundle_sha) — aborting; nothing was extracted."
  if [ -n "$MANIFEST_FILE" ]; then
    awk '$2 == "manifest.json" || $2 == "./manifest.json" {found = 1} END {exit !found}' "$SUMS_FILE" \
      || die 2 "SHA256SUMS has no entry for manifest.json — refusing an unverified manifest; nothing was extracted."
    sums_manifest_sha="$(awk '$2 == "manifest.json" || $2 == "./manifest.json" {print $1; exit}' "$SUMS_FILE")"
    [ "$(sha256_of "$MANIFEST_FILE")" = "$sums_manifest_sha" ] \
      || die 2 "SHA-256 mismatch for manifest.json — aborting; nothing was extracted."
  fi
fi
if [ -n "$EXPECTED_SHA" ]; then
  [ "$ACTUAL_SHA" = "$EXPECTED_SHA" ] \
    || die 2 "SHA-256 mismatch (expected $EXPECTED_SHA via ${ENV_PREFIX}_EXPECTED_SHA256) — aborting; nothing was extracted."
fi

# ── manifest: product, version and image pins to hand off ───────────────────
MANIFEST_PINS=()
if [ -n "$MANIFEST_FILE" ]; then
  manifest_product="$(sed -n 's/.*"product"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$MANIFEST_FILE")"
  manifest_product="${manifest_product%%$'\n'*}"
  if [ -n "$manifest_product" ] && [ "$manifest_product" != "$PRODUCT" ]; then
    die 2 "manifest product '$manifest_product' does not match this bootstrap (expected '$PRODUCT') — aborting; nothing was extracted."
  fi
  manifest_version="$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$MANIFEST_FILE" | head -n1)"
  [ -z "$manifest_version" ] || RELEASE_DESC="$RELEASE_DESC (manifest version $manifest_version)"
  manifest_tag="$(sed -n 's/.*"tag"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$MANIFEST_FILE" | head -n1)"
  [ -n "$manifest_tag" ] || die 2 "manifest is missing its tag — refusing an unverifiable manifest; nothing was extracted."
  if [ -n "$manifest_tag" ] && [ -n "$REF" ] && [ "$manifest_tag" != "$REF" ]; then
    die 2 "manifest tag '$manifest_tag' does not match the requested release '$REF' — aborting; nothing was extracted."
  fi
  manifest_contract="$(sed -n 's/.*"contractVersion"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$MANIFEST_FILE" | head -n1)"
  [ -n "$manifest_contract" ] || die 2 "manifest is missing its contractVersion — refusing an unverifiable manifest; nothing was extracted."
  case " $SUPPORTED_CONTRACT_VERSIONS " in
    *" $manifest_contract "*)
      if [ "$manifest_contract" != "$CONTRACT_VERSION" ]; then
        warn "manifest contractVersion '$manifest_contract' is older than this bootstrap ($CONTRACT_VERSION) — accepting the v1 compatibility window."
      fi
      ;;
    *)
      die 2 "manifest contractVersion '$manifest_contract' is not supported (accepted: $SUPPORTED_CONTRACT_VERSIONS; this bootstrap is $CONTRACT_VERSION) — aborting; nothing was extracted."
      ;;
  esac
  manifest_min="$(sed -n '/"upgrade"[[:space:]]*:[[:space:]]*{/,/}/p' "$MANIFEST_FILE" | sed -n 's/.*"minUpgradeFrom"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"
  manifest_reason="$(sed -n '/"upgrade"[[:space:]]*:[[:space:]]*{/,/}/p' "$MANIFEST_FILE" | sed -n 's/.*"unsupportedReason"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"
  if [ -n "$manifest_min" ] && [ -n "$installed_version" ] && [ "$UPGRADE_MODE" -eq 1 ]; then
    if [ "$(version_cmp "$installed_version" "$manifest_min")" = "-1" ]; then
      die 2 "this release cannot upgrade from v${installed_version} (minimum v${manifest_min})${manifest_reason:+ — $manifest_reason}. Nothing was extracted."
    fi
  fi
  manifest_bundle_sha="$(sed -n '/"bundle"[[:space:]]*:[[:space:]]*{/,/}/p' "$MANIFEST_FILE" | sed -n 's/.*"sha256"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1)"
  [ -n "$manifest_bundle_sha" ] || die 2 "manifest is missing bundle.sha256 — refusing an unverifiable manifest; nothing was extracted."
  if [ -n "$manifest_bundle_sha" ] && [ "$manifest_bundle_sha" != "$ACTUAL_SHA" ]; then
    die 2 "manifest bundle.sha256 does not match the downloaded bundle — aborting; nothing was extracted."
  fi
  while IFS= read -r pair; do
    [ -n "$pair" ] || continue
    pin_key="${pair%%=*}"
    pin_ref="${pair#*=}"
    case " $IMAGE_KEYS " in
      *" $pin_key "*) ;;
      *) die 2 "manifest image key '$pin_key' is not one of this product's image keys ($IMAGE_KEYS) — aborting; nothing was extracted." ;;
    esac
    case "$pin_ref" in
      *":latest"|*":main")
        die 2 "manifest image '$pin_key' is not pinned ('$pin_ref') — refusing; nothing was extracted."
        ;;
    esac
    MANIFEST_PINS+=("$pair")
  done < <(sed -n '/"images"[[:space:]]*:[[:space:]]*{/,/}/p' "$MANIFEST_FILE" \
    | sed -n 's/^[[:space:]]*"\([^"]*\)"[[:space:]]*:[[:space:]]*"\([^"]*\)".*$/\1=\2/p')
fi

# ── the bundle must be a contract bundle before anything is extracted ───────
LISTING="$(tar -tzf "$BUNDLE_FILE")" \
  || die 2 "could not list the bundle (corrupt or incomplete archive?) — aborting."
grep -Eq '^(\./)?scripts/install\.sh$' <<<"$LISTING" \
  || die 2 "the bundle does not contain scripts/install.sh — not a contract bundle; aborting."
if [ "$UPGRADE_MODE" -eq 1 ]; then
  grep -Eq '^(\./)?scripts/update\.sh$' <<<"$LISTING" \
    || die 2 "the bundle does not contain scripts/update.sh — cannot upgrade to it; aborting."
fi
grep -Eq '^(\./)?installer\.json$' <<<"$LISTING" \
  || die 2 "the bundle does not contain installer.json — not a contract bundle; aborting."
if grep -Eq '(^|/)\.env$' <<<"$LISTING"; then
  die 2 "the bundle contains a live .env — refusing to extract it (it would overwrite secrets); nothing was extracted."
fi
# Never extract a traversing, absolute, device or link member: the bundle is
# untrusted input until verified. List first, refuse, then extract. A link
# member is refused because tar could follow it and write outside NEW_DIR.
while IFS= read -r member; do
  [ -n "$member" ] || continue
  case "$member" in
    /*) die 2 "the bundle contains an absolute path '$member' — refusing to extract; nothing was extracted." ;;
  esac
  case "/$member/" in
    */../*) die 2 "the bundle contains a parent-directory component in '$member' — refusing to extract; nothing was extracted." ;;
  esac
done <<<"$LISTING"
TYPE_LISTING="$(tar -tvzf "$BUNDLE_FILE")" \
  || die 2 "could not inspect the bundle member types (corrupt or incomplete archive?) — aborting."
while IFS= read -r line; do
  case "$line" in
    b*|c*) die 2 "the bundle contains a device member — refusing to extract; nothing was extracted." ;;
    l*) die 2 "the bundle contains a symlink member — refusing to extract; nothing was extracted." ;;
    h*) die 2 "the bundle contains a hardlink member — refusing to extract; nothing was extracted." ;;
  esac
done <<<"$TYPE_LISTING"

# ── the hand-off argument list: manifest pins, then user overrides, then -- ──
INSTALL_ARGS=()
for pin in ${MANIFEST_PINS[@]+"${MANIFEST_PINS[@]}"}; do
  INSTALL_ARGS+=(--image "$pin")
done
for img in ${USER_IMAGES[@]+"${USER_IMAGES[@]}"}; do
  case "$img" in
    *=*) pin="$img" ;;
    *)
      case "$IMAGE_KEYS" in
        *" "*) die 1 "this product has multiple images — pass --image KEY=REF for each (keys: $IMAGE_KEYS)" ;;
      esac
      pin="${IMAGE_KEYS%% *}=$img"
      ;;
  esac
  INSTALL_ARGS+=(--image "$pin")
done
INSTALL_ARGS+=(${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"})

# ── dry run: everything above is verified; write nothing outside TMP_DIR ────
if [ "$DRY_RUN" -eq 1 ]; then
  printf '  Release:    %s\n' "$RELEASE_DESC"
  printf '  Bundle:     %s\n' "$BUNDLE_DESC"
  printf '  SHA-256:    %s\n' "$ACTUAL_SHA"
  printf '  Images:     %s\n' "$(join_args ${MANIFEST_PINS[@]+"${MANIFEST_PINS[@]}"})"
  printf '  Target dir: %s\n' "$DIR"
  info "Dry run OK — nothing was written to the target directory."
  if [ "$UPGRADE_MODE" -eq 1 ]; then
    printf '  Hand-off:   cd %s && bash scripts/update.sh %s\n' \
      "$DIR" "$(join_args ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"})"
  else
    printf '  Hand-off:   cd %s && bash scripts/install.sh %s\n' \
      "$DIR" "$(join_args ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"})"
  fi
  exit 0
fi

# ── upgrade: back up the current tree before anything is replaced ───────────
# The backup script is the current release's (the new one is not extracted
# yet); a failed backup aborts with nothing written unless --no-backup.
if [ "$UPGRADE_MODE" -eq 1 ] && [ "$NO_BACKUP" -eq 1 ]; then
  warn "--no-backup: this upgrade runs WITHOUT a pre-upgrade snapshot. If it fails after the migrations run, there is no data rollback point."
fi
if [ "$UPGRADE_MODE" -eq 1 ] && [ "$NO_BACKUP" -eq 0 ]; then
  # Health's older .env templates shipped `KEY=value # note`; the value is
  # exported with the note, which makes Compose reject the worker command and
  # the pre-upgrade snapshot fail. Export the clean value for this run so the
  # first upgrade from such a tree can still back up.
  if [ "$PRODUCT" = "health" ] && [ -f "$DIR/.env" ]; then
    for key in HA_APP_ENV DEBUG CELERY_WORKER_CONCURRENCY CELERY_MAX_TASKS_PER_CHILD; do
      legacy="$(sed -n "s/^${key}=//p" "$DIR/.env" | tail -n1)"
      case "$legacy" in
        *" #"*)
          legacy="${legacy%% #*}"
          legacy="$(printf '%s' "$legacy" | sed 's/[[:space:]]*$//')"
          export "${key}=${legacy}"
          ;;
      esac
    done
  fi
  info "Backing up the current install before the upgrade ..."
  # /dev/null is essential for `curl | bash`: the backup's compose exec
  # otherwise consumes the remaining bootstrap script, and the parent exits
  # silently after the backup (the observed "no error, no upgrade" case).
  ( cd "$DIR" && bash scripts/backup.sh </dev/null ) \
    || die 1 "backup failed — nothing was extracted or changed. Fix the backup (.env / BACKUP_REMOTE) and re-run, or pass --no-backup explicitly."
fi

# ── extract into a staging tree, verify, then swap ──────────────────────────
NEW_DIR="${DIR}.new"
OLD_DIR="${DIR}.old"
rm -rf "$NEW_DIR"
mkdir -p "$NEW_DIR"
info "Extracting into $NEW_DIR ..."
TAR_EXTRACT=( -xzf "$BUNDLE_FILE" -C "$NEW_DIR" )
if tar --help 2>&1 | grep -q -- '--no-same-owner'; then
  TAR_EXTRACT+=(--no-same-owner)
fi
if ! tar "${TAR_EXTRACT[@]}"; then
  rm -rf "$NEW_DIR"
  die 2 "extraction failed — the bundle may be corrupt or incomplete (nothing was swapped)."
fi
if [ ! -f "$NEW_DIR/scripts/install.sh" ]; then
  rm -rf "$NEW_DIR"
  die 2 "extracted bundle is incomplete (scripts/install.sh missing) — nothing was swapped."
fi

# Per-file verification against the release manifest (defence in depth; the
# bundle SHA is already verified). python3 is optional here.
if [ -n "$MANIFEST_FILE" ] && command -v python3 >/dev/null 2>&1; then
  if ! python3 - "$MANIFEST_FILE" "$NEW_DIR" <<'PYVERIFY'
import hashlib, json, pathlib, sys
manifest, root = sys.argv[1], pathlib.Path(sys.argv[2])
try:
    sums = (json.load(open(manifest, encoding="utf-8")).get("sha256sums") or {})
except Exception:
    sys.exit(1)
bad = []
for rel, want in sums.items():
    p = root / rel
    if not p.is_file():
        bad.append(rel + " (missing)")
    elif hashlib.sha256(p.read_bytes()).hexdigest() != want:
        bad.append(rel)
if bad:
    print("manifest sha256 mismatch: " + ", ".join(bad), file=sys.stderr)
    sys.exit(1)
PYVERIFY
  then
    rm -rf "$NEW_DIR"
    die 2 "the extracted tree does not match the release manifest hashes — nothing was swapped."
  fi
fi

# Operator state the bundle does not carry. Health never copies docker/.env:
# it neither reads nor migrates the legacy path (PHI isolation), while
# career/study preserve it for --rollback.
STATE_PATHS=( .env
              docker/docker-compose.override.yml docker/docker-compose.override.yaml
              docker/docker-compose.integrations.yml
              docker/certs docker/nginx-TLS.conf )
LEGACY_ENV_REL="$(legacy_env_rel)"
[ -z "$LEGACY_ENV_REL" ] || STATE_PATHS=( "$LEGACY_ENV_REL" "${STATE_PATHS[@]}" )
for rel in "${STATE_PATHS[@]}"; do
  if [ -e "$DIR/$rel" ]; then
    if ! mkdir -p "$NEW_DIR/$(dirname "$rel")" || ! cp -a "$DIR/$rel" "$NEW_DIR/$rel"; then
      rm -rf "$NEW_DIR"
      die 2 "could not preserve $rel — nothing was swapped."
    fi
  fi
done
if [ -d "$DIR/backups" ]; then
  if ! cp -a "$DIR/backups" "$NEW_DIR/backups"; then
    rm -rf "$NEW_DIR"
    die 2 "could not preserve backups — nothing was swapped."
  fi
fi

# Swap only now; the previous tree is kept for --rollback.
rm -rf "$OLD_DIR"
if [ -d "$DIR" ]; then
  mv "$DIR" "$OLD_DIR" || { rm -rf "$NEW_DIR"; die 2 "could not move the current tree aside — nothing was swapped."; }
fi
if ! mv "$NEW_DIR" "$DIR"; then
  [ -d "$OLD_DIR" ] && mv "$OLD_DIR" "$DIR"
  rm -rf "$NEW_DIR"
  die 2 "could not move the new tree into place — the previous tree was restored."
fi
info "Previous tree kept at $OLD_DIR (rollback: re-run with --rollback)."

# The bundle installer reads manifest.json for the release version and the
# image repo. It is a release asset (not inside the tarball), already
# verified above; place the verified copy beside the extracted bundle so the
# hand-off is self-contained.
if [ -n "$MANIFEST_FILE" ] && [ -f "$MANIFEST_FILE" ]; then
  cp "$MANIFEST_FILE" "$DIR/manifest.json" \
    || die 2 "could not place manifest.json in $DIR — aborting."
fi

if [ "${#MANIFEST_PINS[@]}" -gt 0 ]; then
  info "Images pinned from the manifest: $(join_args ${MANIFEST_PINS[@]+"${MANIFEST_PINS[@]}"})"
fi

cd "$DIR"
if [ "$UPGRADE_MODE" -eq 1 ]; then
  info "Handing off to the new release's updater (interactive questions go to your terminal)."
  export PREVIOUS_TREE="$OLD_DIR"
  rc=0
  if [ ! -t 0 ] && { : < /dev/tty; } 2>/dev/null; then
    bash scripts/update.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"} < /dev/tty || rc=$?
  else
    bash scripts/update.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"} || rc=$?
  fi
  if [ "$rc" -ne 0 ]; then
    # The updater persists the pin only after health, so .env is still the
    # previous release; restore the old manifest so a re-run offers the same
    # upgrade again instead of claiming the new version is installed.
    if [ -f "$OLD_DIR/manifest.json" ]; then
      cp "$OLD_DIR/manifest.json" "$DIR/manifest.json" 2>/dev/null || true
    fi
    printf '\n%s\n' "==> Upgrade did not complete (exit ${rc})."
    printf '%s\n' "    .env still has the previous image pin (the new pin is written only after health)."
    printf '%s\n' "    THE CURRENT TREE IS THE NEW RELEASE; the previous tree is at $OLD_DIR."
    printf '%s\n' "    Restore the previous tree:  curl -fsSL https://neuronection.com/install/$PRODUCT.sh | bash -s -- --rollback --dir $DIR"
    printf '%s\n' "    Containers may already run the new images; inspect with 'docker compose ps'."
    printf '%s\n' "    If the migration ran, restore the pre-upgrade snapshot:"
    case "$PRODUCT" in
      health)
        printf '%s\n' "      bash scripts/restore.sh <snapshot> --target ${PRODUCT}_restored --yes   # throwaway DB; never the live one"
        ;;
      study)
        printf '%s\n' "      bash scripts/restore.sh <snapshot> --yes   # add --with-env to place the archived env beside the live one"
        ;;
      *)
        printf '%s\n' "      bash scripts/restore.sh <snapshot>   # add --with-env to place the archived env beside the live one"
        ;;
    esac
    printf '%s\n' "    Encryption: restore.sh decrypts .age/.enc archives; keep the key available."
  fi
  exit "$rc"
fi
info "Handing off to the bundle's own installer (interactive questions go to your terminal)."
hand_off scripts/install.sh ${INSTALL_ARGS[@]+"${INSTALL_ARGS[@]}"}
