"""BUG-009: the export must carry immunizations through the FHIR bundle and the
restore path must bring them back (CVX code + dates preserved)."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.enums import ExportScope, ExportType, JobStatus
from app.models.export_import_job import ExportJobModel
from app.models.fhir.patient import Patient
from app.models.fhir.vaccine import PatientImmunization
from app.models.tenant_model import TenantModel
from app.services.export.export_service import ExportError, ExportService
from app.services.imports.service import ImportService

ADMINISTERED_AT = datetime(2026, 1, 15, 10, 0, tzinfo=UTC)
CVX = "03"


async def _seed_immunization() -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Create a tenant + patient + one CVX-coded immunization dose."""
    tenant_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Imm", slug=f"imm-{tenant_id}"))
        await db.flush()
        patient = Patient(
            tenant_id=tenant_id,
            name={"family": "Doe", "given": ["J"]},
            gender="FEMALE",
        )
        db.add(patient)
        await db.flush()
        immunization = PatientImmunization(
            tenant_id=tenant_id,
            patient_id=patient.id,
            vaccine_code={
                "text": "MMR",
                "coding": [{"system": "http://hl7.org/fhir/sid/cvx", "code": CVX}],
            },
            administered_at=ADMINISTERED_AT,
            dose_number="1",
            lot_number="L123",
            status="completed",
        )
        db.add(immunization)
        await db.commit()
        return tenant_id, patient.id, immunization.id


@pytest.mark.asyncio
async def test_gather_and_bundle_include_immunization():
    tenant_id, patient_id, immunization_id = await _seed_immunization()
    async with AsyncSessionLocal() as db:
        svc = ExportService(db)
        immunizations = await svc.gather_immunizations(tenant_id, [str(patient_id)])
        assert [i.id for i in immunizations] == [immunization_id]
        patients = await svc.gather_patients(tenant_id, [str(patient_id)])
        bundle, counts = svc.build_fhir_bundle(
            tenant_id,
            [str(patient_id)],
            patients,
            [],
            [],
            [],
            [],
            [],
            [],
            documents=[],
            immunizations=immunizations,
        )

    assert counts["Immunization"] == 1
    immunizations_in_bundle = [
        e["resource"]
        for e in bundle["entry"]
        if e["resource"]["resourceType"] == "Immunization"
    ]
    assert len(immunizations_in_bundle) == 1
    resource = immunizations_in_bundle[0]
    assert resource["vaccineCode"]["coding"][0]["code"] == CVX
    assert resource["occurrenceDateTime"].startswith("2026-01-15")


@pytest.mark.asyncio
async def test_gather_immunizations_fails_loud_when_filter_drops_rows(monkeypatch):
    tenant_id, patient_id, _ = await _seed_immunization()
    # Simulate a gather whose filter silently matches nothing even though rows
    # exist: the independent count guard must refuse the empty result.
    monkeypatch.setattr(
        "app.services.export.export_service._patient_filter_conditions",
        lambda *a, **k: PatientImmunization.id.is_(None),
    )
    async with AsyncSessionLocal() as db:
        svc = ExportService(db)
        with pytest.raises(ExportError, match="refusing a silent empty export"):
            await svc.gather_immunizations(tenant_id, [str(patient_id)])


@pytest.mark.asyncio
async def test_run_export_manifest_counts_include_immunization(monkeypatch):
    tenant_id, patient_id, _ = await _seed_immunization()
    job = ExportJobModel(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        user_id=uuid.uuid4(),
        scope=ExportScope.PATIENT,
        export_type=ExportType.FHIR_ONLY,
        status=JobStatus.PENDING,
        progress=0,
        patient_ids=[str(patient_id)],
    )
    captured: dict = {}

    async def fake_complete(_job_id, _path, _size, counts, manifest=None):
        captured["counts"] = counts
        captured["manifest"] = manifest
        job.status = JobStatus.COMPLETED

    async with AsyncSessionLocal() as db:
        svc = ExportService(db)
        monkeypatch.setattr(svc, "get_job", AsyncMock(return_value=job))
        monkeypatch.setattr(svc, "update_job_progress", AsyncMock())
        monkeypatch.setattr(svc, "complete_job", fake_complete)
        monkeypatch.setattr(svc, "fail_job", AsyncMock())
        for gather in (
            "gather_observations",
            "gather_medications",
            "gather_allergies",
            "gather_diagnostic_reports",
            "gather_organizations",
            "gather_practitioners",
            "gather_documents",
        ):
            monkeypatch.setattr(svc, gather, AsyncMock(return_value=[]))
        monkeypatch.setattr(
            "app.services.export.export_service.validate_bundle", lambda b: (True, [])
        )

        await svc.run_export(job.id)

    assert job.status == JobStatus.COMPLETED
    assert captured["counts"]["Patient"] == 1
    assert captured["counts"]["Immunization"] == 1
    assert captured["manifest"].counts["Immunization"] == 1


@pytest.mark.asyncio
async def test_immunization_survives_export_import_round_trip():
    tenant_id, patient_id, _ = await _seed_immunization()

    async with AsyncSessionLocal() as db:
        svc = ExportService(db)
        patients = await svc.gather_patients(tenant_id, [str(patient_id)])
        immunizations = await svc.gather_immunizations(tenant_id, [str(patient_id)])
        bundle, _counts = svc.build_fhir_bundle(
            tenant_id,
            [str(patient_id)],
            patients,
            [],
            [],
            [],
            [],
            [],
            [],
            documents=[],
            immunizations=immunizations,
        )

    # Restore into a fresh tenant: the patient id collides with the source
    # tenant, so the importer mints a new patient and remaps the reference.
    target_tenant_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=target_tenant_id, name="Dst", slug=f"dst-{target_tenant_id}"))
        await db.commit()

    async with AsyncSessionLocal() as db:
        result = await ImportService(db).restore_fhir_bundle(
            bundle, target_tenant_id, validate=True
        )
        await db.commit()
        assert result.errors == []
        assert result.created.get("Immunization") == 1
        rows = (
            (
                await db.execute(
                    select(PatientImmunization).where(
                        PatientImmunization.tenant_id == target_tenant_id
                    )
                )
            )
            .scalars()
            .all()
        )

    assert len(rows) == 1
    restored = rows[0]
    assert restored.vaccine_code["coding"][0]["code"] == CVX
    assert restored.administered_at == ADMINISTERED_AT
    assert restored.dose_number == "1"
    assert restored.lot_number == "L123"
    assert restored.status == "completed"
