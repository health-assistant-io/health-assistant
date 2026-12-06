"""The one seed-catalog authoring home (ADR-0078; plan 80 P2.3).

The catalog content has a single authoring home: the published seeds
repository (or, in development, a checked-out pack). The app keeps only the
lock and the image-baked bundle; it does not ship a second copy of the
catalog. Every reader — the seeder, the exporter, the CLIs and demo mode —
resolves that home through :func:`seed_content_home`:

1. ``HA_SEEDS_DIR`` — a pack directory (``manifest.json`` + ``items/``) or a
   legacy loose directory of ``*.json`` files. Development-only: a
   production boot refuses it.
2. ``HA_SEED_BUNDLE_DIR`` — when it holds a manifest (the image-baked,
   lock-verified default catalog).
3. a dev-only sibling checkout ``health-assistant-seeds`` (the authoring
   repository) when one is present.
4. otherwise a typed, actionable error naming both settings.

A home is either a **pack** (validated through the same contract as every
other pack) or a **loose** tree (wrapped as a pack in memory; the legacy
authoring shape). Determinism: the synthetic loose manifest carries no
timestamps and the builder emits byte-identical item files (raw copies — the
digests pin exact bytes), so the same seeds always produce the same manifest
and digest.

The image-baked **default** catalog is a different reader
(``app.services.seed.default_source``): it consumes the lock-verified derived
pack under ``HA_SEED_BUNDLE_DIR`` and is never applied at boot. Binary
anatomy figures are static app assets (``backend/data/anatomy_figures``),
not pack items.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.core.seed_pack.items import REGISTRY, ParsedPack
from app.core.seed_pack.manifest import (
    MANIFEST_NAME,
    PACK_SCHEMA_VERSION,
    PackError,
    content_digest,
    load_pack_dir,
    parse_pack,
    validate_pack,
)

logger = logging.getLogger(__name__)

BUNDLED_PACK_ID = "health-bundled-seeds"
BUNDLED_PACK_VERSION = "1.0.0"
BUNDLED_LICENSE = "CC-BY-SA-4.0"
BUNDLED_DESCRIPTION = (
    "Bundled curated seed catalog (concepts, diseases, medications, vaccines, "
    "allergies, clinical event types, anatomy structures, biomarker states, "
    "default catalog, edges, panels, OMB picklist). Anatomy figures ship as "
    "bundled WebP assets outside the pack (CC BY-SA 3.0, see NOTICE)."
)

#: The bundled item files, in manifest order (the coverage matrix's file set).
BUNDLED_ITEM_FILES: tuple[str, ...] = tuple(item.filename for item in REGISTRY)

_SEED_REPO_RELATIVE = (
    Path("health-assistant-seeds") / "packs" / "neuronection" / "health-core-catalog"
)
"""The dev sibling checkout of the authoring repository, relative to the
repository's parent directories (main checkout or a git worktree)."""

HomeKind = Literal["pack", "loose"]

_PRODUCTION_ENVS = frozenset({"production", "prod"})


class SeedPackInvalid(RuntimeError):
    """A pack failed validation — carries the typed :class:`PackError` list."""

    def __init__(self, errors: list[PackError]) -> None:
        rendered = "; ".join(str(error) for error in errors)
        super().__init__(f"seed pack invalid: {rendered}")
        self.errors = errors


class SeedContentHomeError(RuntimeError):
    """No usable catalog home was found (or a production override was refused)."""


@dataclass(frozen=True)
class SeedContentHome:
    """The resolved catalog home: its path, shape and where it came from."""

    path: Path
    kind: HomeKind
    source: str


def _live_setting(name: str) -> str:
    """The live environment value.

    Read from the process environment (not ``Settings``) so this module stays
    stdlib-only and the pack CLIs run without the backend dependency set. The
    image/launchers export these; tests and the CLIs set them directly.
    """
    return (os.environ.get(name) or "").strip()


def _classify_home(path: Path) -> HomeKind | None:
    """Classify a directory as a pack, a loose seed tree, or unusable."""
    if (path / MANIFEST_NAME).is_file() and (path / "items").is_dir():
        return "pack"
    if path.is_dir() and any(path.glob("*.json")):
        return "loose"
    return None


def _repo_root() -> Path:
    # bundled.py -> seed_pack -> core -> app -> backend -> <repo root>
    return Path(__file__).resolve().parents[4]


def _sibling_candidates(repo_root: Path | None = None) -> list[Path]:
    """The dev sibling checkout candidates for both main and worktree layouts."""
    root = repo_root or _repo_root()
    return [
        root.parent.parent / _SEED_REPO_RELATIVE,
        root.parent.parent.parent / _SEED_REPO_RELATIVE,
    ]


def _is_production() -> bool:
    return os.environ.get("HA_APP_ENV", "development").strip().lower() in _PRODUCTION_ENVS


def seed_content_home(
    *,
    repo_root: Path | None = None,
    allow_sibling: bool | None = None,
) -> SeedContentHome:
    """Resolve the one catalog authoring/home directory (precedence documented above).

    Raises:
        SeedContentHomeError: no home exists, an explicit ``HA_SEEDS_DIR`` is
            not a seed tree, or ``HA_SEEDS_DIR`` is set in production.
    """
    explicit = _live_setting("HA_SEEDS_DIR")
    if explicit:
        if _is_production():
            raise SeedContentHomeError(
                "HA_SEEDS_DIR is a development-only authoring override and is "
                "refused when HA_APP_ENV=production. Unset it; the image-baked "
                "HA_SEED_BUNDLE_DIR is the production catalog."
            )
        path = Path(explicit).expanduser()
        kind = _classify_home(path)
        if kind is None:
            raise SeedContentHomeError(
                f"HA_SEEDS_DIR={explicit!r} is not a seed catalog: expected a pack "
                "directory (manifest.json + items/) or a loose directory of *.json "
                "seed files. Fix HA_SEEDS_DIR or unset it."
            )
        return SeedContentHome(path.resolve(), kind, "HA_SEEDS_DIR")

    bundle = _live_setting("HA_SEED_BUNDLE_DIR")
    if bundle:
        path = Path(bundle).expanduser()
        if (path / MANIFEST_NAME).is_file() and (path / "items").is_dir():
            return SeedContentHome(path.resolve(), "pack", "HA_SEED_BUNDLE_DIR")

    if allow_sibling is None:
        allow_sibling = not _is_production()
    if allow_sibling:
        for candidate in _sibling_candidates(repo_root):
            if _classify_home(candidate) == "pack":
                return SeedContentHome(candidate.resolve(), "pack", "sibling checkout")

    raise SeedContentHomeError(
        "No seed catalog home found. Set HA_SEEDS_DIR to a pack directory "
        "(manifest.json + items/) or a loose directory of *.json seed files, or "
        "set HA_SEED_BUNDLE_DIR to the image-baked pack. For development, check "
        "out health-assistant-seeds next to this repository."
    )


def bundled_seeds_dir() -> Path:
    """The resolved catalog home path (compatibility alias for the resolver)."""
    return seed_content_home().path


def _arg_home(directory: Path | None) -> SeedContentHome:
    """Resolve an explicit directory argument, or fall back to the resolver."""
    if directory is None:
        return seed_content_home()
    path = Path(directory).expanduser()
    kind = _classify_home(path)
    if kind is None:
        # Preserve the historical missing-file error shape for an explicit dir.
        return SeedContentHome(path, "loose", "explicit")
    return SeedContentHome(path, kind, "explicit")


def _build_loose_pack(seeds_dir: Path) -> tuple[dict, dict[str, bytes]]:
    """Build the legacy loose-tree pack (one file per registered item type)."""
    item_files: list[dict[str, str]] = []
    files: dict[str, bytes] = {}
    for filename in BUNDLED_ITEM_FILES:
        path = seeds_dir / filename
        if not path.is_file():
            raise SeedPackInvalid(
                [PackError("ITEM_FILE_MISSING", f"items/{filename}", f"{path} not found")]
            )
        digest = content_digest(path.read_bytes())
        files[f"items/{filename}"] = path.read_bytes()
        item_files.append({"path": f"items/{filename}", "sha256": digest})
    for stray in sorted(seeds_dir.glob("*.json")):
        if stray.name not in BUNDLED_ITEM_FILES:
            raise SeedPackInvalid(
                [
                    PackError(
                        "ITEM_TYPE_UNKNOWN",
                        stray.name,
                        "a seeds-dir JSON file is not a registered pack item type",
                    )
                ]
            )
    manifest = {
        "id": BUNDLED_PACK_ID,
        "schema_version": PACK_SCHEMA_VERSION,
        "version": BUNDLED_PACK_VERSION,
        "license": BUNDLED_LICENSE,
        "scope": "system",
        "priority": 0,
        "description": BUNDLED_DESCRIPTION,
        "item_files": item_files,
    }
    return manifest, files


def build_bundled_pack(seeds_dir: Path | None = None) -> tuple[dict, dict[str, bytes]]:
    """Build/load the catalog pack (manifest + raw files) from a home.

    A pack home is loaded and validated as-is; a loose tree is wrapped with a
    synthetic manifest. An explicit ``seeds_dir`` bypasses the resolver. Item
    paths are the manifest's paths; the manifest pins each file's exact bytes.
    Every ``*.json`` file in a loose tree must be a registered pack item — an
    unregistered JSON file is a loud error, not a silent skip.
    """
    home = _arg_home(seeds_dir)
    if home.kind == "pack":
        manifest, files, load_errors = load_pack_dir(home.path)
        errors = [*load_errors, *validate_pack(manifest, files)]
        if errors:
            raise SeedPackInvalid(errors)
        return manifest, files
    return _build_loose_pack(home.path)


def write_bundled_pack(out_dir: Path, seeds_dir: Path | None = None) -> str:
    """Write the catalog pack (``manifest.json`` + item files) to disk.

    Returns the whole-pack digest. The written files are raw copies, so the
    digests in the manifest pin the exact bytes on disk.
    """
    manifest, files = build_bundled_pack(seeds_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "items").mkdir(exist_ok=True)
    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    for path, content in files.items():
        target = out_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    from app.core.seed_pack.canonical import pack_digest

    return pack_digest(manifest, files)


def load_bundled_pack(seeds_dir: Path | None = None) -> ParsedPack:
    """Load + validate the catalog pack (cached per resolved home).

    Raises:
        SeedPackInvalid: when the content fails the pack contract.
        SeedContentHomeError: when no home can be resolved.
    """
    home = _arg_home(seeds_dir)
    resolved = home.path.resolve()
    key = f"{home.kind}:{resolved}"
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    manifest, files = build_bundled_pack(resolved)
    parsed, errors = parse_pack(manifest, files)
    if errors or parsed is None:
        raise SeedPackInvalid(errors)
    _CACHE[key] = parsed
    return parsed


def bundled_stage_items(stage: str, seeds_dir: Path | None = None) -> list[dict]:
    """A pack stage's parsed entity items (the seeders' default input)."""
    return load_bundled_pack(seeds_dir).stage_items(stage)


def bundled_stage_data(stage: str, seeds_dir: Path | None = None) -> dict[str, list[dict]]:
    """A pack stage's normalized collections (``default_catalog`` etc.)."""
    return load_bundled_pack(seeds_dir).stage_data(stage)


def omb_picklist(seeds_dir: Path | None = None) -> dict[str, list[dict]]:
    """The OMB race/ethnicity/language picklist (consumers read it through the
    pack path — validated with everything else, never raw)."""
    data = bundled_stage_data("omb_picklist", seeds_dir)
    return data if data else {}


def seed_item_bytes(filename: str, seeds_dir: Path | None = None) -> bytes | None:
    """The raw bytes of one item file from the resolved home (or ``None``).

    Used by readers that need the original envelope metadata (the OMB
    pass-through export) without keeping a second path of their own.
    """
    home = _arg_home(seeds_dir)
    if home.kind == "loose":
        path = home.path / filename
        return path.read_bytes() if path.is_file() else None
    manifest, files, load_errors = load_pack_dir(home.path)
    if load_errors:
        return None
    for entry in manifest.get("item_files", []):
        entry_path = entry.get("path") if isinstance(entry, dict) else None
        if isinstance(entry_path, str) and entry_path.rsplit("/", 1)[-1] == filename:
            return files.get(entry_path)
    return None


_CACHE: dict[str, ParsedPack] = {}
