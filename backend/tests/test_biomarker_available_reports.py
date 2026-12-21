"""Server-computed ``available_reports`` on biomarker responses."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem, Role
from tests._auth_helpers import auth_headers, create_tenant, create_user


async def _add_definition(
    tenant_id, *, slug: str, code: str | None, name: str, aliases: list[str] | None = None
) -> uuid.UUID:
    definition_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            BiomarkerDefinition(
                id=definition_id,
                scope=CatalogScope.TENANT,
                tenant_id=tenant_id,
                slug=slug,
                coding_system=CodingSystem.LOINC,
                code=code,
                name=name,
                aliases=aliases or [],
                is_telemetry=False,
            )
        )
        await session.commit()
    return definition_id


async def _cleanup(definition_ids: list[uuid.UUID]) -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(BiomarkerDefinition).where(BiomarkerDefinition.id.in_(definition_ids))
        )
        await session.commit()


@pytest.mark.asyncio
async def test_available_reports_on_list_id_and_slug_paths(async_client: AsyncClient):
    tenant_id = await create_tenant("Reports availability")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)
    suffix = uuid.uuid4().hex[:8]
    glucose_id = await _add_definition(tenant_id, slug="glucose", code=None, name="Blood Glucose")
    code_id = await _add_definition(
        tenant_id, slug=f"code-2339-{suffix}", code="2339-0", name="Glucose Lab"
    )
    fasting_code_id = await _add_definition(
        tenant_id, slug=f"code-2345-{suffix}", code="2345-7", name="Fasting Lab"
    )
    continuous_id = await _add_definition(
        tenant_id, slug="continuous-glucose", code=None, name="Continuous Glucose"
    )
    alias_id = await _add_definition(
        tenant_id,
        slug=f"alias-only-{suffix}",
        code=None,
        name="Glucose Alias",
        aliases=["Glucose"],
    )
    lactate_id = await _add_definition(
        tenant_id, slug=f"lactate-{suffix}", code="2524-7", name="Lactate"
    )
    expected = {
        glucose_id: ["cgm"],
        code_id: ["cgm"],
        fasting_code_id: ["cgm"],
        continuous_id: ["cgm"],
        alias_id: [],
        lactate_id: [],
    }
    ids = list(expected)
    try:
        listing = await async_client.get("/api/v1/biomarkers/", headers=headers)
        assert listing.status_code == 200, listing.text
        by_id = {row["id"]: row for row in listing.json()}
        for definition_id, reports in expected.items():
            row = by_id[str(definition_id)]
            assert row["available_reports"] == reports, row
            assert "available_reports" in row

        for definition_id, reports in expected.items():
            detail = await async_client.get(f"/api/v1/biomarkers/{definition_id}", headers=headers)
            assert detail.status_code == 200, detail.text
            assert detail.json()["available_reports"] == reports

        for slug, reports in (
            ("glucose", ["cgm"]),
            ("continuous-glucose", ["cgm"]),
            (f"alias-only-{suffix}", []),
            (f"lactate-{suffix}", []),
        ):
            by_slug = await async_client.get(f"/api/v1/biomarkers/slug/{slug}", headers=headers)
            assert by_slug.status_code == 200, by_slug.text
            assert by_slug.json()["available_reports"] == reports
            assert "available_reports" in by_slug.json()
    finally:
        await _cleanup(ids)
