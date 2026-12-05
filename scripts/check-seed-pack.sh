#!/usr/bin/env bash
# check-seed-pack — the seed-pack format/determinism gate (ADR 0056 Phase 6).
#
# The catalog's authoring home is the published seeds repository; the app
# carries no second catalog copy. This gate proves the **format** properties
# against a committed fixture pack, because it runs offline and cannot fetch
# the published pack:
#
#   P1 the fixture catalog builds and validates against the pack contract
#      (contracts/seed-pack.schema.json via app.core.seed_pack) — an
#      unregistered JSON file, a missing item file or any contract error
#      fails here;
#   P2 two builds of the same tree are byte-identical (manifest + items),
#      and `seed_pack.py pack --check` against the first build is green —
#      the digest is stable, no timestamps anywhere;
#   P3 the canonical pack zip unpacks back into the exact same item bytes
#      (export → unpack round-trip, sha256-verified against the manifest);
#   P4 with SEED_PACK_CHECK_AGAINST set (or passed as arg 1): the given
#      pack directory (a checked-in or downloaded pack) is current —
#      `pack --check` exits non-zero on drift.
#
# Why the fixture: the **real** published catalog is covered elsewhere and
# offline — the lock gate (`vendor_seed_bundle --verify-lock --pack-dir`
# against the image-baked pack) and the official snapshot gate
# (`sync_official_index.py --check`). This script owns the pack-format,
# determinism and round-trip properties; keeping them on the fixture keeps
# the gate hermetic and independent of the published catalog's item counts.
#
# Self-test: none (the pytest suite covers the CLI + service surfaces; this
# script composes them against the fixture tree).
#
# Usage: check-seed-pack.sh [PACK_DIR]   (run from the repo root; a
#        PACK_DIR argument is equivalent to SEED_PACK_CHECK_AGAINST).
#        SEED_PACK_SOURCE=<loose dir> overrides the fixture source.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$REPO_ROOT/backend"
PYTHON="${PYTHON:-python3}"
# app.core.seed_pack is stdlib-only; PYTHONPATH covers the app package.
export PYTHONPATH="$BACKEND${PYTHONPATH:+:$PYTHONPATH}"

AGAINST="${1:-${SEED_PACK_CHECK_AGAINST:-}}"
SOURCE="${SEED_PACK_SOURCE:-$BACKEND/tests/fixtures/seed_catalog}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

cd "$BACKEND" || exit 2

if [[ ! -d "$SOURCE" ]]; then
  echo "FAIL: seed-pack source not found: $SOURCE" >&2
  exit 2
fi

echo "== seed-pack gate: building the fixture pack (P1: $SOURCE)"
if ! $PYTHON scripts/seed_pack.py pack --dir "$SOURCE" --out "$TMP/build-a" > "$TMP/digest-a.txt" 2> "$TMP/pack-a.err"; then
  echo "FAIL P1: the fixture pack does not build/validate" >&2
  cat "$TMP/pack-a.err" >&2
  exit 1
fi
echo "P1 OK — digest $(cat "$TMP/digest-a.txt")"

echo "== seed-pack gate: determinism across builds + pack --check (P2)"
if ! $PYTHON scripts/seed_pack.py pack --dir "$SOURCE" --out "$TMP/build-b" > "$TMP/digest-b.txt" 2>/dev/null; then
  echo "FAIL P2: second build failed" >&2
  exit 1
fi
if ! diff -r "$TMP/build-a" "$TMP/build-b" > /dev/null 2>&1; then
  echo "FAIL P2: two builds of the same tree differ (nondeterministic build)" >&2
  diff -rq "$TMP/build-a" "$TMP/build-b" | head -10 >&2
  exit 1
fi
if ! $PYTHON scripts/seed_pack.py pack --dir "$SOURCE" --out "$TMP/build-a" --check > /dev/null 2>&1; then
  echo "FAIL P2: pack --check flagged drift on a fresh build" >&2
  exit 1
fi
echo "P2 OK — builds byte-identical, --check green"

echo "== seed-pack gate: canonical zip round-trip (P3)"
PY_ROUNDTRIP=$(
  $PYTHON - "$TMP/build-a" "$TMP/unpacked" <<'PYEOF'
import io, sys, zipfile
from pathlib import Path

pack = Path(sys.argv[1])
out = Path(sys.argv[2])
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
    info = zipfile.ZipInfo("manifest.json", date_time=(1980, 1, 1, 0, 0, 0))
    zf.writestr(info, (pack / "manifest.json").read_text(encoding="utf-8"))
    for f in sorted((pack / "items").glob("*.json")):
        info = zipfile.ZipInfo(f"items/{f.name}", date_time=(1980, 1, 1, 0, 0, 0))
        zf.writestr(info, f.read_bytes())
zip_path = out.parent / "roundtrip.zip"
zip_path.write_bytes(buf.getvalue())

import subprocess
rc = subprocess.run(
    [sys.executable, "scripts/unpack_seeds_zip.py", str(zip_path), "--dir", str(out), "--no-backup"],
    capture_output=True, text=True,
)
if rc.returncode != 0:
    print(rc.stderr, end=""); sys.exit(1)

bad = [
    f.name
    for f in sorted((pack / "items").glob("*.json"))
    if f.read_bytes() != (out / f.name).read_bytes()
]
if bad:
    print("round-trip drifted: " + ", ".join(bad), end=""); sys.exit(1)
print("ok")
PYEOF
)
if [[ "$PY_ROUNDTRIP" != "ok" ]]; then
  echo "FAIL P3: canonical zip round-trip ($PY_ROUNDTRIP)" >&2
  exit 1
fi
echo "P3 OK — pack zip unpacks to the same item bytes"

if [[ -n "$AGAINST" ]]; then
  echo "== seed-pack gate: checked-in pack currency (P4: $AGAINST)"
  if ! $PYTHON scripts/seed_pack.py pack --dir "$SOURCE" --check --against "$AGAINST" > /dev/null 2> "$TMP/p4.err"; then
    echo "FAIL P4: checked-in pack has drifted from the fixture source" >&2
    cat "$TMP/p4.err" >&2
    exit 1
  fi
  echo "P4 OK — $AGAINST is current"
fi

echo "seed-pack gate: OK"
