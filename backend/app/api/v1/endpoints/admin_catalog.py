"""Catalog admin surface: the empty-catalog gate + baked-bundle pickers.

The gate dependency (:func:`app.services.seed.catalog_admin_service.require_catalog`)
is registered on the versioned API router in
``app.api.v1.__init__`` so every catalog-dependent write door answers 409
``CATALOG_REQUIRED`` when no catalog is active (plan 80 §5.12/P2.9).

The picker endpoints read the **baked bundle** (``load_baked_pack``), never the
catalog tables, so the setup wizard can show the OMB lists and specialties
before an admin applies a catalog. ``GET /admin/catalogs/status`` exposes the
same fact for the *Continue without a catalog* banner.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import RoleChecker
from app.models.user_model import Role
from app.schemas.user import TokenData
from app.services.seed import catalog_admin_service

router = APIRouter()

require_catalog = catalog_admin_service.require_catalog
"""Re-exported for the API router's dependency registration."""


@router.get("/status")
async def catalog_status(
    current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.SYSTEM_ADMIN])),  # noqa: B008
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Whether an active catalog exists and which one (the banner's data)."""
    from sqlalchemy import select

    from app.models.seed_source_model import SeedSource, SeedSourceVersion

    rows = (
        await db.execute(
            select(SeedSource, SeedSourceVersion)
            .join(SeedSourceVersion, SeedSourceVersion.id == SeedSource.current_version_id)
            .where(
                SeedSource.enabled.is_(True),
                SeedSource.scope == "system",
                SeedSourceVersion.status == "approved",
            )
        )
    ).all()
    catalogs = [
        {
            "source_id": str(source.id),
            "pack_id": (version.manifest or {}).get("id"),
            "pack_version": (version.manifest or {}).get("version"),
            "role": (version.manifest or {}).get("role", "catalog"),
            "digest": version.digest,
        }
        for source, version in rows
    ]
    return {
        "empty": not any(c["role"] == "catalog" for c in catalogs),
        "catalogs": catalogs,
    }


@router.get("/pickers")
async def catalog_pickers(
    current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.SYSTEM_ADMIN])),  # noqa: B008
) -> dict[str, Any]:
    """OMB + specialty picker rows from the baked bundle (no catalog write)."""
    return await catalog_admin_service.catalog_picker_data()
