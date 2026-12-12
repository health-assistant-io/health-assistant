"""Admin-driven catalog composition + the empty-catalog gate (plan 80 P2.9).

The image ships a **default catalog** but never applies it (plan 80 §5.10):
the admin installs it (or imports another catalog) through the normal
approve/apply lane. This module owns the two cross-pack rules that lane needs:

* **The synthetic available tile** — ``GET /admin/seed-sources`` merges a
  *default* tile synthesised from the baked bundle (``load_baked_pack``), with
  no DB row and no boot write. When the baked bundle is absent (the P1.8 lock
  is not published yet) there is no tile and installing is a typed
  ``PACK_NOT_FOUND``; nothing is fabricated.
* **Composition** — one active ``catalog`` per item type per scope. A second
  catalog covering the same item files is refused with
  ``COMPOSITION_CONFLICT`` at approval time (a read-only check *before* the
  status flip); dev warns, production blocks (plan 80 §5.12).
* **The empty-catalog gate** — catalog-dependent write routers answer 409
  ``CATALOG_REQUIRED`` when no catalog is active (dev warns, production
  blocks; demo mode is exempt, plan 80 §5.12).

The catalog picker data (OMB + specialty lists) is read from the same baked
bundle file, never from the still-empty catalog tables, so the setup wizard
works before any catalog apply. The authoring bundle is a development
fallback only; an absent baked bundle simply yields no packaged picker rows.

These are the app-side typed codes (distinct from the pack-validator
``ERROR_CODES``, which stay in ``app.core.seed_pack.manifest``).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings

logger = logging.getLogger(__name__)

CATALOG_REQUIRED = "CATALOG_REQUIRED"
"""The clinical write door with no active catalog (409)."""

COMPOSITION_CONFLICT = "COMPOSITION_CONFLICT"
"""A second catalog for an item type already owned in this scope (409)."""

APP_TYPED_ERROR_CODES = frozenset({CATALOG_REQUIRED, COMPOSITION_CONFLICT})
"""The app-side seed composition/lifecycle codes (test-pinned)."""

_DEV_ENVS = frozenset({"development", "test", "testing"})
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CATALOG_WRITE_PREFIXES = (
    "/api/v1/patients",
    "/api/v1/examinations",
    "/api/v1/observations",
    "/api/v1/medications",
    "/api/v1/allergies",
    "/api/v1/vaccines",
    "/api/v1/clinical-events",
)
_CATALOG_PROPOSAL_MARKERS = (
    # Plan 89-4a: canonical chat path + the deprecated alias both resolve
    # HITL cards, so both keep the empty-catalog write gate.
    ("/chat/", "/tasks/", "/resolve"),
    ("/ai-assistance/", "/tasks/", "/resolve"),
    ("/integrations/", "/proposals/", "/resolve"),
)


def is_development() -> bool:
    """Whether the running app is in a fail-soft (dev/test) mode."""
    return get_settings().HA_APP_ENV in _DEV_ENVS


def is_catalog_dependent_write(method: str, path: str) -> bool:
    """Whether ``method path`` is a catalog-dependent clinical write.

    The gate covers the routers the plan names (patients, examinations,
    biomarker readings, medications, allergies, vaccines, clinical events and
    proposal resolution); reads and admin/setup routes are always served.
    """
    if method.upper() not in _WRITE_METHODS:
        return False
    if path.startswith("/api/v1/patients"):
        # Patient *record* writes are clinical; access grants and layout
        # preferences are administration and must stay usable during setup
        # ("admin/setup still served", plan 80 §5.12).
        return "/access" not in path and "/layouts" not in path
    if any(path.startswith(prefix) for prefix in _CATALOG_WRITE_PREFIXES):
        return True
    for start, middle, end in _CATALOG_PROPOSAL_MARKERS:
        if path.startswith(f"/api/v1{start}") and middle in path and path.endswith(end):
            return True
    return False


async def catalog_is_empty(session: AsyncSession) -> bool:
    """Whether no active ``catalog`` pack is currently applied (system scope).

    A supplement or tenant overlay does not satisfy the clinical catalog gate;
    only an enabled system source whose current version is approved and whose
    manifest role is ``catalog`` (or absent, the default) counts.
    """
    row = (
        await session.execute(
            text(
                """
                SELECT 1
                FROM seed_sources s
                JOIN seed_source_versions v ON v.id = s.current_version_id
                WHERE s.enabled IS TRUE
                  AND s.scope = 'system'
                  AND v.status = 'approved'
                  AND (v.manifest->>'role' IS NULL OR v.manifest->>'role' = 'catalog')
                LIMIT 1
                """
            )
        )
    ).first()
    return row is None


async def require_catalog(request: Request) -> None:
    """FastAPI dependency: 409 ``CATALOG_REQUIRED`` on catalog-dependent writes.

    Only catalog-dependent write paths do any database work; every other
    request returns immediately without opening a session. Dev/test warn and
    continue (so the existing suite and a developer's instance stay usable);
    production refuses with the typed 409. Demo mode is exempt.
    """
    if not is_catalog_dependent_write(request.method, request.url.path):
        return

    from app.core import instance_state, tenant_context
    from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal

    if not DATABASE_AVAILABLE:
        return

    try:
        if await instance_state.demo_mode_enabled():
            return
    except Exception:  # pragma: no cover - demo fact best effort
        logger.debug("could not read demo mode for the catalog gate", exc_info=True)

    # The seed tables are RLS-protected: the gate opens its own session, so it
    # must plant the system scope or every query would read zero rows. The
    # scope is a GUC context on this short-lived session only.
    with tenant_context.system_scope("catalog-required-gate"):
        async with AsyncSessionLocal() as session:
            empty = await catalog_is_empty(session)
    if not empty:
        return
    if is_development():
        logger.warning(
            "no active catalog: %s %s would be refused in production (CATALOG_REQUIRED); "
            "install the default catalog or continue without one",
            request.method,
            request.url.path,
        )
        return

    from fastapi import HTTPException

    raise HTTPException(
        status_code=409,
        detail={
            "code": CATALOG_REQUIRED,
            "message": (
                "No catalog is installed. Install the default catalog (or an imported "
                "one) before writing clinical records."
            ),
        },
    )


def _baked_bundle_present() -> bool:
    """Whether the image baked a bundle manifest (not whether it is valid)."""
    from app.core.seed_pack.manifest import MANIFEST_NAME
    from app.services.seed.default_source import bundle_dir

    return (bundle_dir() / MANIFEST_NAME).is_file()


def _baked_pack():
    """Load the baked pack, turning corruption into a typed refusal.

    Absence is checked by :func:`_baked_bundle_present` before this is called;
    a present-but-corrupt bundle must never masquerade as "no bundle" and fall
    back to the snapshot (plan 80 P2.4 review).
    """
    from app.core.seed_pack.bundled import SeedPackInvalid
    from app.services.seed.default_source import load_baked_pack
    from app.services.seed.sources_service import SeedSourceError

    try:
        return load_baked_pack()
    except (SeedPackInvalid, OSError, ValueError) as exc:
        raise SeedSourceError("PACK_INVALID", str(exc)[:400]) from exc


def _tile_from_baked_pack(pack) -> dict[str, Any]:
    from app.services.seed.default_source import DEFAULT_SOURCE_URI

    manifest = pack.manifest
    return {
        "id": None,
        "tenant_id": None,
        "kind": "default",
        "uri": DEFAULT_SOURCE_URI,
        "ref_spec": None,
        "subpath": None,
        "priority": 0,
        "scope": "system",
        "enabled": False,
        "auth_secret_ref": None,
        "current_version_id": None,
        "last_check_at": None,
        "last_error": None,
        "created_at": None,
        "updated_at": None,
        "synthetic": True,
        "available": True,
        "snapshot": False,
        "installable": True,
        "install_endpoint": "/api/v1/admin/seed-sources/install-default",
        "pack_id": manifest.get("id"),
        "pack_version": manifest.get("version"),
        "digest": pack.digest,
        "pack_role": manifest.get("role", "catalog"),
        "notices": list(manifest.get("notices") or []),
        "third_party": list(manifest.get("third_party") or []),
        "versions": [],
    }


def _tile_from_baseline(baseline: dict[str, Any]) -> dict[str, Any]:
    """Build the baked tile from the already-read baseline fact (no second read)."""
    from app.services.seed.default_source import DEFAULT_SOURCE_URI

    return {
        "id": None,
        "tenant_id": None,
        "kind": "default",
        "uri": DEFAULT_SOURCE_URI,
        "ref_spec": None,
        "subpath": None,
        "priority": 0,
        "scope": "system",
        "enabled": False,
        "auth_secret_ref": None,
        "current_version_id": None,
        "last_check_at": None,
        "last_error": None,
        "created_at": None,
        "updated_at": None,
        "synthetic": True,
        "available": True,
        "snapshot": False,
        "installable": True,
        "install_endpoint": "/api/v1/admin/seed-sources/install-default",
        "pack_id": baseline.get("id"),
        "pack_version": baseline.get("version"),
        "digest": baseline.get("digest"),
        "pack_role": baseline.get("role", "catalog"),
        "notices": list(baseline.get("notices") or []),
        "third_party": list(baseline.get("third_party") or []),
        "versions": [],
    }


def _default_tile(baseline: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The synthetic *available* tile from the baked bundle or shipped snapshot.

    The baked bundle is authoritative when present; without one (the P1.8
    publication is not built into this image) the shipped official snapshot
    still offers the fetch-free discovery tile (plan 80 P2.4). Neither path
    creates a DB row or writes anything.

    ``baseline`` (from ``sources_service._baked_default_fact``) lets the Sources
    GET reuse the single baked-read it already performed instead of reading the
    bundle a second time synchronously.
    """
    from app.services.seed import official_index

    if baseline is not None:
        if baseline.get("baked"):
            return _tile_from_baseline(baseline)
        # A snapshot baseline (provisional or published) still yields the
        # discovery tile; only the baked bundle can be installed.
        return official_index.snapshot_tile()
    if not _baked_bundle_present():
        logger.info("default catalog tile unavailable (no baked bundle)")
        return official_index.snapshot_tile()
    return _tile_from_baked_pack(_baked_pack())


def available_default_tile(baseline: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Public alias for the synthetic tile (used by the Sources view + CLI)."""
    return _default_tile(baseline)


async def catalog_picker_data() -> dict[str, Any]:
    """OMB + specialty picker rows from the baked bundle, not the DB.

    The setup wizard uses these before any catalog apply, so they must not
    depend on ``biomarker_definitions``/``concepts`` rows. The baked bundle is
    authoritative; the authoring bundle is a development fallback only.
    """
    pack = None
    source = None
    if _baked_bundle_present():
        pack = _baked_pack()
        source = "baked"
    else:
        from app.core.seed_pack.bundled import SeedPackInvalid, load_bundled_pack

        try:
            pack = load_bundled_pack()
            source = "authoring"
        except SeedPackInvalid as exc:
            logger.warning("no catalog picker pack available: %s", exc)
            return {"source": None, "omb": {}, "specialties": []}
    omb = pack.stage_data("omb_picklist") if pack is not None else {}
    specialties = [
        {
            "seed_key": item.get("seed_key"),
            "name": item.get("name"),
            "slug": item.get("slug"),
        }
        for item in (pack.stage_items("concepts") if pack is not None else [])
        if item.get("kind") == "specialty"
    ]
    return {"source": source, "omb": omb, "specialties": specialties}


def _manifest_item_paths(manifest: dict[str, Any] | None) -> set[str]:
    rows = (manifest or {}).get("item_files") or []
    return {str(row.get("path")) for row in rows if isinstance(row, dict) and row.get("path")}


async def find_composition_conflict(session: AsyncSession, source, pack) -> dict[str, Any] | None:
    """The first other active catalog whose item types overlap this pack.

    ``None`` = no conflict. Only ``catalog`` packs are compared
    catalog-to-catalog: a supplement intentionally shares item files with the
    catalog (it adds new keys), and an overlay lives in the tenant scope.
    """
    role = (pack.manifest.get("role") or "catalog") if pack is not None else "catalog"
    if role != "catalog" or source is None:
        return None
    ours = _manifest_item_paths(pack.manifest)
    if not ours:
        return None
    scope = source.scope.value if source.scope else "system"
    params = {
        "source_id": str(source.id),
        "scope": scope,
        "tenant_id": str(source.tenant_id) if source.tenant_id else None,
    }
    rows = (
        await session.execute(
            text(
                """
                SELECT s.id AS source_id, v.manifest AS manifest
                FROM seed_sources s
                JOIN seed_source_versions v ON v.id = s.current_version_id
                WHERE s.enabled IS TRUE
                  AND s.id <> :source_id
                  AND s.scope = :scope
                  AND (
                        (:scope = 'system' AND s.tenant_id IS NULL)
                     OR (:scope = 'tenant' AND s.tenant_id = :tenant_id)
                  )
                  AND v.status = 'approved'
                  AND (v.manifest->>'role' IS NULL OR v.manifest->>'role' = 'catalog')
                """
            ),
            params,
        )
    ).mappings()
    for row in rows:
        other = _manifest_item_paths(row["manifest"])
        shared = sorted(ours & other)
        if shared:
            return {
                "code": COMPOSITION_CONFLICT,
                "other_source_id": str(row["source_id"]),
                "item_types": shared,
                "scope": scope,
            }
    return None


async def check_composition(session: AsyncSession, source, pack) -> None:
    """Enforce one active catalog per item type per scope (approve-time).

    Dev/test log the conflict and continue (the admin can still inspect it);
    production refuses before the approval status flips so nothing is
    approved that cannot be applied. Raises the caller's typed error.
    """
    conflict = await find_composition_conflict(session, source, pack)
    if conflict is None:
        return
    message = (
        f"another active catalog already provides {', '.join(conflict['item_types'])} "
        f"in the {conflict['scope']} scope (source {conflict['other_source_id']}) — "
        "disable or revoke it first, or import a supplement/overlay instead"
    )
    if is_development():
        logger.warning(
            "composition conflict (allowed in %s): %s", get_settings().HA_APP_ENV, message
        )
        return
    from app.services.seed.sources_service import SeedSourceError

    raise SeedSourceError(COMPOSITION_CONFLICT, message)


def pack_item_type_count(manifest: dict[str, Any] | None) -> int:
    """The number of declared item files (used by simple rollup views)."""
    return len(_manifest_item_paths(manifest))


def baked_bundle_path() -> Path:
    """The baked bundle directory (re-exported for the CLI/status view)."""
    from app.services.seed.default_source import bundle_dir

    return bundle_dir()
