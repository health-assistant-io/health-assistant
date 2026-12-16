#!/usr/bin/env python3
"""Derive the PWA/UI raster brand assets from the canonical health mark.

Canonical source: ``assets/brand/icon-512.png`` (the approved health-assistant
512 px render; transparent RGBA). The approved mark's palette dark navy is
``#142e50``, used as the opaque maskable-icon background.

Deterministic outputs under ``frontend/public/``:

- ``pwa-192.png``: LANCZOS 192x192 resize of the approved 512 px render
  (transparent like the approved mark).
- ``pwa-192-maskable.png`` and ``pwa-512-maskable.png``: opaque RGB PNGs with
  the approved mark (including its original clear space) scaled to 64% of the
  canvas and centered on ``#142e50``, so all artwork stays inside the maskable
  safe circle.
- ``pwa-512.png`` is copied byte-identically by ``scripts/sync-brand.sh``.

``--check`` recomputes the expected images and verifies the committed files
(dimensions, PNG mode, pixel equality, opaque maskable background, and SVG
sanity) without rewriting them.

Requires Python 3 with Pillow (``pillow``). Use the system Python when Pillow
is installed, or ``backend/.venv/bin/python`` (the backend dependency set
includes Pillow). Override the interpreter with ``PYTHON=/path/to/python``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CANONICAL_DIR = ROOT / "assets" / "brand"
PUBLIC_DIR = ROOT / "frontend" / "public"
SOURCE_512 = CANONICAL_DIR / "icon-512.png"

MASKABLE_BG = (0x14, 0x2E, 0x50)  # approved dark ink #142e50
MASKABLE_MARK_SCALE = 0.64


def _require_pillow():
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - environment guard
        print(
            "gen-brand-pwa: Pillow is required; use a Python with pillow installed "
            "(e.g. backend/.venv/bin/python or `pip install pillow`)",
            file=sys.stderr,
        )
        raise SystemExit(2) from exc
    return Image


def _load_source():
    Image = _require_pillow()
    if not SOURCE_512.is_file():
        print(f"gen-brand-pwa: missing canonical source {SOURCE_512}", file=sys.stderr)
        raise SystemExit(1)
    return Image.open(SOURCE_512).convert("RGBA")


def _expected_pwa_192(source):
    Image = _require_pillow()
    return source.resize((192, 192), Image.Resampling.LANCZOS)


def _expected_maskable(source, size: int):
    Image = _require_pillow()
    inner = round(size * MASKABLE_MARK_SCALE)
    scaled = source.resize((inner, inner), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), MASKABLE_BG)
    offset = (size - inner) // 2
    canvas.paste(scaled, (offset, offset), scaled)
    return canvas


def _expected_outputs(source):
    return {
        "pwa-192.png": _expected_pwa_192(source),
        "pwa-192-maskable.png": _expected_maskable(source, 192),
        "pwa-512-maskable.png": _expected_maskable(source, 512),
    }


def _save_deterministic(image, path: Path) -> None:
    # No timestamps/metadata are written; optimize=False keeps the encoder path
    # stable across runs on the same Pillow/zlib build.
    image.save(path, format="PNG", optimize=False)


def _svg_errors(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    lower = text.lower()
    errors: list[str] = []
    if "<!doctype" in lower or "<!entity" in lower:
        errors.append(f"{path}: doctype/entity declarations are not allowed")
    if "<script" in lower:
        errors.append(f"{path}: embedded script is not allowed")
    if "<foreignobject" in lower:
        errors.append(f"{path}: foreignObject is not allowed")
    if "javascript:" in lower:
        errors.append(f"{path}: javascript: URL is not allowed")
    for marker in ("href=", "src=", "url("):
        if marker in lower:
            for chunk in lower.split(marker)[1:]:
                value = chunk.lstrip(" \t\r\n\"'")
                if value.startswith("http:") or value.startswith("https:") or value.startswith("//"):
                    errors.append(f"{path}: external reference via {marker.strip()} is not allowed")
                    break
    if "on" in lower and any(f" on{evt}=" in lower for evt in ("load", "click", "error")):
        errors.append(f"{path}: inline event handler is not allowed")
    if not lower.lstrip().startswith("<svg"):
        errors.append(f"{path}: root element is not <svg>")
    if "xmlns=" not in lower:
        errors.append(f"{path}: missing xmlns")
    if "viewbox=" not in lower:
        errors.append(f"{path}: missing viewBox")
    return errors


def _check_svgs() -> list[str]:
    errors: list[str] = []
    for rel in ("icon.svg", "icon-light.svg"):
        canonical = CANONICAL_DIR / rel
        derived = PUBLIC_DIR / rel
        if not canonical.is_file():
            errors.append(f"missing canonical SVG {canonical}")
            continue
        if not derived.is_file():
            errors.append(f"missing derived SVG {derived}")
        elif derived.read_bytes() != canonical.read_bytes():
            errors.append(f"{derived} differs from canonical {canonical}")
        errors.extend(_svg_errors(canonical))
    return errors


def _write() -> int:
    Image = _require_pillow()
    try:
        source = _load_source()
    except SystemExit as exc:
        return int(exc.code)
    PUBLIC_DIR.mkdir(parents=True, exist_ok=True)
    for name, image in _expected_outputs(source).items():
        _save_deterministic(image, PUBLIC_DIR / name)
        print(f"gen-brand-pwa: wrote frontend/public/{name} ({image.width}x{image.height}, {image.mode})")
    errors = _check_svgs()
    for error in errors:
        print(f"gen-brand-pwa: {error}", file=sys.stderr)
    return 1 if errors else 0


def _same_pixels(expected, actual) -> bool:
    if expected.mode != actual.mode or expected.size != actual.size:
        return False
    return expected.tobytes() == actual.tobytes()


def _check() -> int:
    Image = _require_pillow()
    errors: list[str] = []
    try:
        source = _load_source()
    except SystemExit as exc:
        return int(exc.code)
    for name, expected in _expected_outputs(source).items():
        path = PUBLIC_DIR / name
        if not path.is_file():
            errors.append(f"missing derived asset frontend/public/{name}")
            continue
        try:
            with Image.open(path) as opened:
                opened.load()
                if opened.format != "PNG":
                    errors.append(f"{name}: expected PNG, got {opened.format}")
                    continue
                actual = opened.copy()
        except Exception as exc:  # pragma: no cover - corrupt file path
            errors.append(f"{name}: cannot read PNG ({exc})")
            continue
        if actual.size != expected.size:
            errors.append(f"{name}: expected {expected.size}, got {actual.size}")
            continue
        if actual.mode != expected.mode:
            errors.append(f"{name}: expected mode {expected.mode}, got {actual.mode}")
            continue
        if not _same_pixels(expected, actual):
            errors.append(f"{name}: pixels differ from deterministic derivation of assets/brand/icon-512.png")
        if name.endswith("-maskable.png"):
            if "A" in actual.getbands():
                errors.append(f"{name}: maskable icon must not contain transparency")
            if actual.getpixel((0, 0)) != MASKABLE_BG:
                errors.append(f"{name}: maskable background corner is not #142e50")
    errors.extend(_check_svgs())
    if errors:
        for error in errors:
            print(f"gen-brand-pwa: {error}", file=sys.stderr)
        return 1
    print("gen-brand-pwa: derived PWA assets match deterministic outputs")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify committed outputs without rewriting")
    args = parser.parse_args()
    return _check() if args.check else _write()


if __name__ == "__main__":
    raise SystemExit(main())
