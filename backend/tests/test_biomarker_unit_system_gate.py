"""POST /biomarkers/units is a SYSTEM_ADMIN-only global catalog write."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import Unit
from app.models.enums import Role
from app.models.seed_source_model import SeedItemProvenance
from tests._auth_helpers import make_user_headers


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [Role.ADMIN, Role.MANAGER, Role.USER])
async def test_create_unit_rejects_non_system_callers(async_client, role):
    symbol = f"gate-{uuid.uuid4().hex[:10]}"
    _user, headers = await make_user_headers(role=role)
    response = await async_client.post(
        "/api/v1/biomarkers/units",
        headers=headers,
        json={
            "symbol": symbol,
            "name": "Denied Unit",
            "quantity_type": "OTHER",
        },
    )
    assert response.status_code == 403, response.text
    assert "Request could not be completed" not in response.text
    async with AsyncSessionLocal() as session:
        unit = (
            await session.execute(select(Unit).where(Unit.symbol == symbol))
        ).scalar_one_or_none()
        assert unit is None


@pytest.mark.asyncio
async def test_create_unit_allows_system_admin_and_writes_provenance(
    async_client, system_admin_headers
):
    symbol = f"gate-sys-{uuid.uuid4().hex[:10]}"
    try:
        response = await async_client.post(
            "/api/v1/biomarkers/units",
            headers=system_admin_headers,
            json={
                "symbol": symbol,
                "name": "System Unit",
                "quantity_type": "OTHER",
            },
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["symbol"] == symbol
        unit_id = uuid.UUID(data["id"])

        async with AsyncSessionLocal() as session:
            unit = await session.get(Unit, unit_id)
            assert unit is not None and unit.symbol == symbol
            provenance = (
                await session.execute(
                    select(SeedItemProvenance).where(
                        SeedItemProvenance.entity_type == "unit",
                        SeedItemProvenance.entity_id == unit_id,
                    )
                )
            ).scalar_one_or_none()
            assert provenance is not None
            assert provenance.user_modified is True
            assert provenance.source_version_id is None
    finally:
        async with AsyncSessionLocal() as session:
            unit_ids = (
                (await session.execute(select(Unit.id).where(Unit.symbol == symbol)))
                .scalars()
                .all()
            )
            if unit_ids:
                await session.execute(
                    delete(SeedItemProvenance).where(
                        SeedItemProvenance.entity_type == "unit",
                        SeedItemProvenance.entity_id.in_(unit_ids),
                    )
                )
                await session.execute(delete(Unit).where(Unit.id.in_(unit_ids)))
            await session.commit()
