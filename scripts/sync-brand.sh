#!/usr/bin/env bash
# Sync the tracked canonical brand assets under assets/brand/ into the
# frontend public directory.
#
# Canonical copies (byte-identical) -> frontend/public/:
#   icon.svg             -> icon.svg
#   icon-light.svg       -> icon-light.svg
#   favicon.ico          -> favicon.ico
#   apple-touch-icon.png -> apple-touch-icon.png
#   icon-512.png         -> icon.png, icon-light.png, pwa-512.png
#
# Deterministic raster derivations (Pillow required; see
# scripts/gen-brand-pwa.py) -> frontend/public/:
#   pwa-192.png, pwa-192-maskable.png, pwa-512-maskable.png
#
# Usage:
#   bash scripts/sync-brand.sh           # rewrite the derived frontend/public files
#   bash scripts/sync-brand.sh --check   # verify without rewriting (drift gate)
#
# Python: uses $PYTHON when set, else backend/.venv/bin/python when present,
# else python3. Pillow must be installed (backend's uv environment includes it).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CANONICAL_DIR="$ROOT/assets/brand"
PUBLIC_DIR="$ROOT/frontend/public"

CHECK=0
if [[ $# -gt 1 ]]; then
  echo "usage: bash scripts/sync-brand.sh [--check]" >&2
  exit 2
fi
if [[ $# -eq 1 ]]; then
  if [[ "$1" != "--check" ]]; then
    echo "usage: bash scripts/sync-brand.sh [--check]" >&2
    exit 2
  fi
  CHECK=1
fi

if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$ROOT/backend/.venv/bin/python" ]]; then
  PY="$ROOT/backend/.venv/bin/python"
else
  PY="python3"
fi

CANONICAL_FILES=(icon.svg icon-light.svg favicon.ico apple-touch-icon.png icon-512.png)
for file in "${CANONICAL_FILES[@]}"; do
  if [[ ! -f "$CANONICAL_DIR/$file" ]]; then
    echo "sync-brand: missing canonical asset assets/brand/$file" >&2
    exit 1
  fi
done

# src:dst pairs copied byte-identically.
PAIRS=(
  "icon.svg:icon.svg"
  "icon-light.svg:icon-light.svg"
  "favicon.ico:favicon.ico"
  "apple-touch-icon.png:apple-touch-icon.png"
  "icon-512.png:icon.png"
  "icon-512.png:icon-light.png"
  "icon-512.png:pwa-512.png"
)

if [[ "$CHECK" -eq 1 ]]; then
  status=0
  for pair in "${PAIRS[@]}"; do
    src="$CANONICAL_DIR/${pair%%:*}"
    dst="$PUBLIC_DIR/${pair##*:}"
    if [[ ! -f "$dst" ]]; then
      echo "sync-brand: missing derived asset frontend/public/${pair##*:}" >&2
      status=1
    elif ! cmp -s "$src" "$dst"; then
      echo "sync-brand: frontend/public/${pair##*:} differs from assets/brand/${pair%%:*}" >&2
      status=1
    fi
  done
  if ! "$PY" "$ROOT/scripts/gen-brand-pwa.py" --check; then
    status=1
  fi
  if [[ "$status" -eq 0 ]]; then
    echo "sync-brand: canonical and derived brand assets are in sync"
  fi
  exit "$status"
fi

mkdir -p "$PUBLIC_DIR"
for pair in "${PAIRS[@]}"; do
  src="$CANONICAL_DIR/${pair%%:*}"
  dst="$PUBLIC_DIR/${pair##*:}"
  cp "$src" "$dst"
  echo "sync-brand: copied assets/brand/${pair%%:*} -> frontend/public/${pair##*:}"
done

"$PY" "$ROOT/scripts/gen-brand-pwa.py"
echo "sync-brand: brand assets synced"
