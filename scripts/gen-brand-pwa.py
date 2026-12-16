#!/usr/bin/env python3
"""Derive the raster brand assets from the canonically approved health PNG.

Canonical source: ``assets/brand/icon-512.png`` (the approved health-assistant
512 px matte 3D render; transparent RGBA). The approved mark's palette dark
navy is ``#142e50``, used as the opaque maskable-icon background.

Deterministic outputs under ``assets/brand/`` (canonical derivatives):

- ``icon-16.png``, ``icon-32.png``: LANCZOS 16x16 / 32x32 resizes of the
  approved 512 px render (transparent like the approved mark).
- ``icon-192.png``: LANCZOS 192x192 resize of the approved 512 px render.

Deterministic outputs under ``frontend/public/``:

- ``pwa-192.png``: LANCZOS 192x192 resize of the approved 512 px render
  (transparent like the approved mark).
- ``pwa-192-maskable.png`` and ``pwa-512-maskable.png``: opaque RGB PNGs with
  the approved mark (including its original clear space) scaled to 64% of the
  canvas and centered on ``#142e50``, so all artwork stays inside the maskable
  safe circle.

Copied byte-identically by ``scripts/sync-brand.sh``:

- ``assets/brand/icon-192.png`` -> ``frontend/public/icon.png``
- ``assets/brand/icon-32.png`` -> ``frontend/public/icon-32.png``
- ``assets/brand/icon-16.png`` -> ``frontend/public/icon-16.png``
- ``assets/brand/icon-512.png`` -> ``frontend/public/pwa-512.png``
- ``assets/brand/favicon.ico`` -> ``frontend/public/favicon.ico``
- ``assets/brand/apple-touch-icon.png`` -> ``frontend/public/apple-touch-icon.png``

``--check`` recomputes the expected images and verifies the committed files
(dimensions, PNG mode, pixel equality, opaque maskable background) plus the
raster-only policy (no SVG logo/favicon files or legacy ``icon-light`` files
under ``assets/brand/`` or ``frontend/public/``) without rewriting them.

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

CANONICAL_DERIVED_SIZES = {
    "icon-16.png": 16,
    "icon-32.png": 32,
    "icon-192.png": 192,
}
LEGACY_PUBLIC_FILES = ("icon.svg", "icon-light.svg", "icon-light.png")
LEGACY_CANONICAL_FILES = ("icon.svg", "icon-light.svg")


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


def _resize(source, size: int):
    Image = _require_pillow()
    return source.resize((size, size), Image.Resampling.LANCZOS)


def _expected_maskable(source, size: int):
    Image = _require_pillow()
    inner = round(size * MASKABLE_MARK_SCALE)
    scaled = _resize(source, inner)
    canvas = Image.new("RGB", (size, size), MASKABLE_BG)
    offset = (size - inner) // 2
    canvas.paste(scaled, (offset, offset), scaled)
    return canvas


def _expected_canonical_outputs(source):
    return {
        name: _resize(source, size)
        for name, size in CANONICAL_DERIVED_SIZES.items()
    }


def _expected_public_outputs(source):
    return {
        "pwa-192.png": _resize(source, 192),
        "pwa-192-maskable.png": _expected_maskable(source, 192),
        "pwa-512-maskable.png": _expected_maskable(source, 512),
    }


def _save_deterministic(image, path: Path) -> None:
    # No timestamps/metadata are written; optimize=False keeps the encoder path
    # stable across runs on the same Pillow/zlib build.
    image.save(path, format="PNG", optimize=False)


def _remove_legacy_files() -> None:
    for directory, names in (
        (CANONICAL_DIR, LEGACY_CANONICAL_FILES),
        (PUBLIC_DIR, LEGACY_PUBLIC_FILES),
    ):
        for name in names:
            path = directory / name
            if path.is_file():
                path.unlink()
                print(f"gen-brand-pwa: removed legacy asset {path.relative_to(ROOT)}")


def _legacy_errors() -> list[str]:
    errors: list[str] = []
    for label, directory in (
        ("assets/brand", CANONICAL_DIR),
        ("frontend/public", PUBLIC_DIR),
    ):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.svg")):
            errors.append(
                f"{path.relative_to(ROOT)}: SVG logo/favicon files are not allowed "
                "(approved matte PNG renders only)"
            )
    for path in (
        CANONICAL_DIR / "icon-light.png",
        PUBLIC_DIR / "icon-light.png",
    ):
        if path.is_file():
            errors.append(f"{path.relative_to(ROOT)}: legacy flat light icon is not allowed")
    return errors


def _write() -> int:
    Image = _require_pillow()
    try:
        source = _load_source()
    except SystemExit as exc:
        return int(exc.code)
    CANONICAL_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_DIR.mkdir(parents=True, exist_ok=True)
    _remove_legacy_files()
    for directory, outputs in (
        (CANONICAL_DIR, _expected_canonical_outputs(source)),
        (PUBLIC_DIR, _expected_public_outputs(source)),
    ):
        for name, image in outputs.items():
            path = directory / name
            _save_deterministic(image, path)
            print(
                f"gen-brand-pwa: wrote {path.relative_to(ROOT)} "
                f"({image.width}x{image.height}, {image.mode})"
            )
    return 0


def _same_pixels(expected, actual) -> bool:
    if expected.mode != actual.mode or expected.size != actual.size:
        return False
    return expected.tobytes() == actual.tobytes()


def _check_directory(directory: Path, outputs: dict, label: str) -> list[str]:
    Image = _require_pillow()
    errors: list[str] = []
    for name, expected in outputs.items():
        path = directory / name
        if not path.is_file():
            errors.append(f"missing {label} asset {path.relative_to(ROOT)}")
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
            errors.append(
                f"{label}/{name}: pixels differ from deterministic derivation of "
                "assets/brand/icon-512.png"
            )
        if name.endswith("-maskable.png"):
            if "A" in actual.getbands():
                errors.append(f"{name}: maskable icon must not contain transparency")
            if actual.getpixel((0, 0)) != MASKABLE_BG:
                errors.append(f"{name}: maskable background corner is not #142e50")
    return errors


def _check() -> int:
    Image = _require_pillow()
    errors: list[str] = []
    try:
        source = _load_source()
    except SystemExit as exc:
        return int(exc.code)
    if source.size != (512, 512):
        errors.append(f"assets/brand/icon-512.png: expected 512x512, got {source.size}")
    errors.extend(
        _check_directory(
            CANONICAL_DIR, _expected_canonical_outputs(source), "canonical"
        )
    )
    errors.extend(
        _check_directory(PUBLIC_DIR, _expected_public_outputs(source), "derived")
    )
    errors.extend(_legacy_errors())
    if errors:
        for error in errors:
            print(f"gen-brand-pwa: {error}", file=sys.stderr)
        return 1
    print("gen-brand-pwa: derived brand assets match deterministic outputs")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify committed outputs without rewriting")
    args = parser.parse_args()
    return _check() if args.check else _write()


if __name__ == "__main__":
    raise SystemExit(main())
