"""The image-baked default catalog source (ADR-0078 §1; plan 80 P2.0+2.1).

The image build fetches the pinned repository tag, verifies the baseline
lock and bakes the **derived** pack at ``HA_SEED_BUNDLE_DIR`` (default
``/app/seed_bundle``). The pack is *available, not applied*: this module only
reads it. An admin installs the ``default`` source, syncs (registering the
baked bundle's derived digest as ``pending`` — no network), then approves and
applies through the normal lane.

The bundle reader is deliberately small: the manifest and item files were
written by ``vendor_seed_bundle.py`` after the lock check, and
:func:`load_baked_pack` re-validates them through the same pack contract as
every other source. Boot never calls it.
"""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.seed_pack.bundled import SeedPackInvalid
from app.core.seed_pack.manifest import (
    MANIFEST_NAME,
    PackError,
    load_pack_dir,
    parse_pack,
    validate_pack,
)
from app.models.enums import SeedSourceKind, SeedSourceScope
from app.models.seed_source_model import SeedSource

logger = logging.getLogger(__name__)

DEFAULT_SOURCE_URI = "app://default/seed-bundle"
"""The stable identity of the image-baked source (one row per install)."""

DEFAULT_BUNDLE_DIR = "/app/seed_bundle"
"""Where the image bakes the verified pack (``HA_SEED_BUNDLE_DIR`` overrides)."""


def bundle_dir() -> Path:
    """The baked bundle directory (``HA_SEED_BUNDLE_DIR`` or the image path).

    The live environment value wins so a per-invocation CLI override (a test
    fixture bundle) applies even though ``Settings`` is constructed once at
    import; the declared Settings field carries the same name for the config
    contract and the ``.env`` path.
    """
    return Path(
        os.environ.get("HA_SEED_BUNDLE_DIR") or settings.HA_SEED_BUNDLE_DIR or DEFAULT_BUNDLE_DIR
    )


def load_baked_pack(directory: Path | None = None):
    """Load + validate the image-baked derived pack; raises ``SeedPackInvalid``.

    The baked ``manifest.json`` is the **derived** manifest
    (``scope=system``, ``priority=0``), so its whole-pack digest is the
    derived digest the lock and the version row carry.
    """
    resolved = (directory or bundle_dir()).resolve()
    try:
        manifest, files, load_errors = load_pack_dir(resolved)
    except FileNotFoundError as exc:
        raise SeedPackInvalid(
            [PackError("ITEM_FILE_MISSING", MANIFEST_NAME, f"no baked bundle at {resolved}")]
        ) from exc
    errors = [*load_errors, *validate_pack(manifest, files)]
    if errors:
        raise SeedPackInvalid(errors)
    parsed, errors = parse_pack(manifest, files)
    if errors or parsed is None:
        raise SeedPackInvalid(errors)
    return parsed


async def ensure_default_source(session: AsyncSession) -> SeedSource:
    """The ``default`` source row (idempotent; system, priority 0, enabled)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:k)"),
        {
            "k": int.from_bytes(hashlib.sha256(b"seed-default-ensure").digest()[:8], "big")
            & 0x7FFF_FFFF_FFFF_FFFF
        },
    )
    source = (
        await session.execute(
            select(SeedSource).where(
                SeedSource.kind == SeedSourceKind.DEFAULT,
                SeedSource.uri == DEFAULT_SOURCE_URI,
            )
        )
    ).scalar_one_or_none()
    if source is not None:
        return source
    source = SeedSource(
        kind=SeedSourceKind.DEFAULT,
        uri=DEFAULT_SOURCE_URI,
        priority=0,
        scope=SeedSourceScope.SYSTEM,
        enabled=True,
    )
    session.add(source)
    await session.flush()
    return source
