"""CGM-family telemetry guard + migration backstop tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope, CodingSystem, Role
from app.models.fhir.patient import Observation, Patient
from app.schemas.biomarker import BiomarkerCreate, CatalogImportPayload
from app.services.catalog.catalog_import_service import CatalogImportService
from app.services.imports.service import ImportService
from tests._auth_helpers import auth_headers, create_tenant, create_user


async def _admin_headers() -> tuple[uuid.UUID, dict[str, str]]:
    tenant_id = await create_tenant("CGM guard")
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    return tenant_id, await auth_headers(admin)


@pytest.mark.asyncio
async def test_create_cgm_family_telemetry_is_rejected_both_doors(async_client: AsyncClient):
    _tenant_id, headers = await _admin_headers()
    suffix = uuid.uuid4().hex[:8]

    domain = await async_client.post(
        "/api/v1/biomarkers/",
        json={"slug": "glucose", "name": "Blood Glucose", "is_telemetry": True},
        headers=headers,
    )
    assert domain.status_code == 400, domain.text
    assert domain.json()["code"] == "cgm_telemetry_not_supported"
    assert "fhir_observations" in domain.json()["detail"]

    generic = await async_client.post(
        "/api/v1/catalogs/biomarker",
        json={
            "slug": f"cgm-code-{suffix}",
            "code": "2339-0",
            "name": "Blood Glucose",
            "is_telemetry": True,
        },
        headers=headers,
    )
    assert generic.status_code == 400, generic.text
    assert generic.json()["code"] == "cgm_telemetry_not_supported"

    # The canonical non-telemetry CGM definition is still allowed.
    allowed = await async_client.post(
        "/api/v1/biomarkers/",
        json={"slug": "continuous-glucose", "name": "Continuous Glucose"},
        headers=headers,
    )
    assert allowed.status_code == 201, allowed.text
    assert allowed.json()["is_telemetry"] is False
    assert allowed.json()["available_reports"] == ["cgm"]


@pytest.mark.asyncio
async def test_update_cgm_family_to_telemetry_is_rejected_and_non_cgm_allowed(
    async_client: AsyncClient, monkeypatch
):
    _tenant_id, headers = await _admin_headers()
    suffix = uuid.uuid4().hex[:8]

    created = await async_client.post(
        "/api/v1/biomarkers/",
        json={"slug": "glucose", "name": "Blood Glucose"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    bio_id = created.json()["id"]

    for method, path in (
        ("patch", f"/api/v1/biomarkers/{bio_id}"),
        ("put", f"/api/v1/catalogs/biomarker/{bio_id}"),
    ):
        response = await getattr(async_client, method)(
            path, json={"is_telemetry": True}, headers=headers
        )
        assert response.status_code == 400, (method, response.text)
        assert response.json()["code"] == "cgm_telemetry_not_supported"

    # Keeping the definition non-telemetry (including unrelated edits) works.
    kept = await async_client.patch(
        f"/api/v1/biomarkers/{bio_id}",
        json={"name": "Blood Glucose Updated", "is_telemetry": False},
        headers=headers,
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["is_telemetry"] is False

    async with AsyncSessionLocal() as session:
        row = (
            await session.execute(
                select(BiomarkerDefinition).where(BiomarkerDefinition.id == uuid.UUID(bio_id))
            )
        ).scalar_one()
        assert row.is_telemetry is False

    heart = await async_client.post(
        "/api/v1/biomarkers/",
        json={"slug": f"heart-rate-{suffix}", "name": "Heart Rate"},
        headers=headers,
    )
    assert heart.status_code == 201, heart.text
    from app.workers import tasks as worker_tasks

    monkeypatch.setattr(worker_tasks.migrate_biomarker_data, "delay", lambda *a, **k: None)
    telemetry = await async_client.patch(
        f"/api/v1/biomarkers/{heart.json()['id']}",
        json={"is_telemetry": True},
        headers=headers,
    )
    assert telemetry.status_code == 200, telemetry.text
    assert telemetry.json()["is_telemetry"] is True


@pytest.mark.asyncio
async def test_update_existing_telemetry_to_cgm_code_is_rejected_when_omitted(
    async_client: AsyncClient, monkeypatch
):
    _tenant_id, headers = await _admin_headers()
    suffix = uuid.uuid4().hex[:8]
    created = await async_client.post(
        "/api/v1/biomarkers/",
        json={
            "slug": f"heart-rate-{suffix}",
            "name": "Heart Rate",
            "is_telemetry": True,
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    bio_id = created.json()["id"]

    for method, path, body in (
        ("patch", f"/api/v1/biomarkers/{bio_id}", {"code": "2339-0"}),
        ("put", f"/api/v1/catalogs/biomarker/{bio_id}", {"code": "2345-7"}),
    ):
        response = await getattr(async_client, method)(path, json=body, headers=headers)
        assert response.status_code == 400, (method, response.text)
        assert response.json()["code"] == "cgm_telemetry_not_supported"

    # An effective non-family code change keeps the telemetry row valid.
    non_family = await async_client.patch(
        f"/api/v1/biomarkers/{bio_id}",
        json={"code": f"9999-{suffix[:4]}"},
        headers=headers,
    )
    assert non_family.status_code == 200, non_family.text
    assert non_family.json()["is_telemetry"] is True

    # Explicitly turning telemetry off while becoming CGM-family is allowed.
    from app.workers import tasks as worker_tasks

    monkeypatch.setattr(worker_tasks.migrate_biomarker_data, "delay", lambda *a, **k: None)
    disabled = await async_client.patch(
        f"/api/v1/biomarkers/{bio_id}",
        json={"code": "2339-0", "is_telemetry": False},
        headers=headers,
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["is_telemetry"] is False
    assert disabled.json()["available_reports"] == ["cgm"]


@pytest.mark.asyncio
async def test_migrate_biomarker_data_refuses_legacy_cgm_telemetry_row_without_data_loss():
    tenant_id = await create_tenant("CGM legacy migration")
    patient_id = uuid.uuid4()
    bio_id = uuid.uuid4()
    obs_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Legacy", "given": ["CGM"]},
                gender="UNKNOWN",
            )
        )
        session.add(
            BiomarkerDefinition(
                id=bio_id,
                scope=CatalogScope.TENANT,
                tenant_id=tenant_id,
                slug=f"legacy-cgm-{bio_id.hex[:8]}",
                coding_system=CodingSystem.LOINC,
                code="2339-0",
                name="Blood Glucose",
                aliases=[],
                is_telemetry=True,
            )
        )
        await session.flush()
        session.add(
            Observation(
                id=obs_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={
                    "coding": [{"system": "http://loinc.org", "code": "2339-0"}],
                    "text": "Blood Glucose",
                },
                subject={"reference": f"Patient/{patient_id}"},
                value_quantity={"value": 100, "unit": "mg/dL"},
                effective_datetime=datetime(2026, 1, 1, tzinfo=UTC),
                biomarker_id=bio_id,
            )
        )
        await session.commit()

    from app.workers import tasks as worker_tasks

    raw_fn = worker_tasks.migrate_biomarker_data.__wrapped__.__wrapped__
    result = await raw_fn(None, str(bio_id), str(tenant_id), True)
    assert result["status"] == "failed"
    assert "CGM-family" in result["error"]

    async with AsyncSessionLocal() as session:
        meta = (
            await session.execute(
                select(BiomarkerDefinition.meta_data).where(BiomarkerDefinition.id == bio_id)
            )
        ).scalar_one()
        assert meta["migration_status"] == "failed"
        assert "fhir_observations" in meta["migration_error"]
        observation = await session.get(Observation, obs_id)
        assert observation is not None
        assert observation.value_quantity == {"value": 100, "unit": "mg/dL"}


@pytest.mark.asyncio
async def test_catalog_import_relabel_of_telemetry_row_to_cgm_code_is_rejected():
    tenant_id = await create_tenant("CGM import guard")
    slug = f"hr-import-{uuid.uuid4().hex[:8]}"
    bio_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            BiomarkerDefinition(
                id=bio_id,
                scope=CatalogScope.TENANT,
                tenant_id=tenant_id,
                slug=slug,
                coding_system=CodingSystem.LOINC,
                code="8867-4",
                name="Heart Rate",
                aliases=[],
                is_telemetry=True,
            )
        )
        await session.commit()

    rejected_payload = CatalogImportPayload(
        metadata=None,
        units=[],
        biomarkers=[
            BiomarkerCreate(
                slug=slug,
                name="Relabelled Heart Rate",
                coding_system="loinc",
                code="2339-0",
            )
        ],
    )
    async with AsyncSessionLocal() as db:
        result = await CatalogImportService(db, tenant_id=tenant_id).import_catalog(
            rejected_payload
        )
        await db.commit()
    assert result.stats["errors"] == 1
    assert result.stats["biomarkers_updated"] == 0
    failure = result.failures[0]
    assert failure.reference == slug
    assert "cgm_telemetry_not_supported" in (failure.error or "")

    async with AsyncSessionLocal() as session:
        row = await session.get(BiomarkerDefinition, bio_id)
        assert row.code == "8867-4"
        assert row.name == "Heart Rate"
        assert row.is_telemetry is True

    allowed_payload = CatalogImportPayload(
        metadata=None,
        units=[],
        biomarkers=[
            BiomarkerCreate(
                slug=slug,
                name="Relabelled Heart Rate",
                coding_system="loinc",
                code="2524-7",
            )
        ],
    )
    async with AsyncSessionLocal() as db:
        allowed = await CatalogImportService(db, tenant_id=tenant_id).import_catalog(
            allowed_payload
        )
        await db.commit()
    assert allowed.failures == ()
    assert allowed.stats["biomarkers_updated"] == 1
    async with AsyncSessionLocal() as session:
        row = await session.get(BiomarkerDefinition, bio_id)
        assert row.code == "2524-7"
        assert row.name == "Relabelled Heart Rate"
        assert row.is_telemetry is True


@pytest.mark.asyncio
async def test_sidecar_restore_reports_rejected_cgm_telemetry_relabel():
    tenant_id = await create_tenant("CGM sidecar guard")
    slug = f"hr-sidecar-{uuid.uuid4().hex[:8]}"
    bio_id = uuid.uuid4()
    async with AsyncSessionLocal() as session:
        session.add(
            BiomarkerDefinition(
                id=bio_id,
                scope=CatalogScope.TENANT,
                tenant_id=tenant_id,
                slug=slug,
                coding_system=CodingSystem.LOINC,
                code="8867-4",
                name="Heart Rate",
                aliases=[],
                is_telemetry=True,
            )
        )
        await session.commit()

    async with AsyncSessionLocal() as db:
        count, errors = await ImportService(db)._restore_biomarker_catalog(
            {
                "units": [],
                "biomarkers": [
                    {
                        "slug": slug,
                        "name": "Relabelled Heart Rate",
                        "coding_system": "loinc",
                        "code": "2339-0",
                        "tenant_id": str(tenant_id),
                    }
                ],
            },
            tenant_id,
        )
    assert count == 0
    assert any("cgm_telemetry_not_supported" in error for error in errors)
    async with AsyncSessionLocal() as session:
        row = await session.get(BiomarkerDefinition, bio_id)
        assert row.code == "8867-4"
        assert row.name == "Heart Rate"
