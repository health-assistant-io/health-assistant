#!/usr/bin/env bash
# Self-test for backend/run-tests.sh path handling (C4.10).
#
# A stub `uv` records the argv instead of running pytest, so the cases prove
# only path resolution: the plain and prefixed forms must resolve to the same
# tests/ file, a nonexistent path must fail clearly without invoking pytest,
# and the no-arg/--coverage/--watch modes must survive.
#
# Usage: bash backend/scripts/run-tests.selftest.sh
# Exit: non-zero on any surprise; one `ok`/`FAIL` line per case.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNNER="$HERE/../run-tests.sh"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

PASS=0
FAIL=0
UV_LOG="$WORK/uv.log"
export UV_LOG

ok_case()   { PASS=$((PASS + 1)); echo "ok   $1"; }
fail_case() { FAIL=$((FAIL + 1)); echo "FAIL $1"; echo "$2" | sed 's/^/     /'; }

mkdir -p "$WORK/bin"
cat > "$WORK/bin/uv" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$UV_LOG"
exit 0
STUB
chmod +x "$WORK/bin/uv"

RUN_OUT=""
RUN_RC=0
RUN_CALLS=""

run_runner() {
    : > "$UV_LOG"
    RUN_OUT="$(PATH="$WORK/bin:$PATH" bash "$RUNNER" "$@" 2>&1)"
    RUN_RC=$?
    RUN_CALLS="$(cat "$UV_LOG")"
}

expect() { # NAME WANT_RC WANT_CALLS
    local bad=""
    [ "$RUN_RC" != "$2" ] && bad="rc=$RUN_RC want=$2"
    [ "$RUN_CALLS" != "$3" ] && bad="$bad; calls='$RUN_CALLS' want='$3'"
    if [ -n "$bad" ]; then fail_case "$1" "$bad"$'\n'"$RUN_OUT"; else ok_case "$1"; fi
}

expect_out() { # NAME WANT_SUBSTRING
    case "$RUN_OUT" in
        *"$2"*) ok_case "$1" ;;
        *) fail_case "$1" "missing '$2'"$'\n'"$RUN_OUT" ;;
    esac
}

FILE="test_prompt_guard_audit_log.py"
WANT="run pytest tests/$FILE"

run_runner "$FILE"
expect "plain form prefixes tests/" 0 "$WANT"

run_runner "tests/$FILE"
expect "prefixed form is not doubled" 0 "$WANT"

run_runner "tests/"
expect "tests/ directory passes through" 0 "run pytest tests/"

run_runner "fixtures"
expect "plain subdirectory resolves under tests/" 0 "run pytest tests/fixtures"

run_runner "test_does_not_exist.py"
expect "nonexistent path exits 2" 2 ""
expect_out "nonexistent path is named" "no such test file or directory: test_does_not_exist.py"

run_runner
expect "no argument runs the full suite" 0 "run pytest tests/"

run_runner --coverage
expect "--coverage keeps the coverage run" 0 "run pytest tests/ --cov=app --cov-report=term-missing --cov-report=html"

run_runner --watch
expect "--watch keeps pytest-watch" 0 "run --with pytest-watch ptw tests/"

echo "run-tests path self-test: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
