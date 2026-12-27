"""``GET /examinations?doctor_id=`` against the real database."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient

from app.core.database import AsyncSessionLocal
from app.models.doctor_model import DoctorModel
from app.models.enums import Role
from app.models.examination_model import ExaminationModel
from app.models.fhir.patient import Patient
from tests._auth_helpers import auth_headers, create_tenant, create_user


async def _seed(tenant_id, *, patient_user_id=None, doctor_visits=2, newer_visits=0):
    doctor = DoctorModel(id=uuid.uuid4(), tenant_id=tenant_id, name="Filter Doctor")
    patient = Patient(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        user_id=patient_user_id,
        name={"family": "Filter", "given": ["Case"]},
        gender="UNKNOWN",
    )
    old = datetime(2020, 1, 1, tzinfo=UTC)
    linked = [
        ExaminationModel(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            patient_id=patient.id,
            examination_date=old,
            doctors=[doctor],
        )
        for _ in range(doctor_visits)
    ]
    others = [
        ExaminationModel(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            patient_id=patient.id,
            examination_date=old + timedelta(days=i + 1),
        )
        for i in range(newer_visits)
    ]
    ids = {str(e.id) for e in linked}
    doctor_id = doctor.id
    async with AsyncSessionLocal() as session:
        session.add(patient)
        await session.flush()
        session.add_all([doctor, *linked, *others])
        await session.commit()
    return doctor_id, ids


async def _list(client: AsyncClient, headers, **params):
    response = await client.get("/api/v1/examinations", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return [e["id"] for e in response.json()]


@pytest.mark.asyncio
async def test_doctor_filter_finds_visits_older_than_the_first_page(async_client: AsyncClient):
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin, step_up=True)
    doctor_id, ids = await _seed(tenant_id, newer_visits=60)

    assert not ids & set(await _list(async_client, headers))
    assert set(await _list(async_client, headers, doctor_id=str(doctor_id))) == ids
    assert await _list(async_client, headers, doctor_id=str(uuid.uuid4())) == []


@pytest.mark.asyncio
async def test_doctor_filter_pages_same_day_visits_without_gaps(async_client: AsyncClient):
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin, step_up=True)
    doctor_id, ids = await _seed(tenant_id, doctor_visits=7)

    seen = []
    for offset in range(0, 8, 2):
        seen += await _list(async_client, headers, doctor_id=str(doctor_id), limit=2, offset=offset)
    assert len(seen) == 7
    assert set(seen) == ids


@pytest.mark.asyncio
async def test_doctor_filter_keeps_patient_and_tenant_scope(async_client: AsyncClient):
    tenant_id = await create_tenant()
    owner = await create_user(role=Role.USER, tenant_id=tenant_id)
    stranger = await create_user(role=Role.USER, tenant_id=tenant_id)
    outsider = await create_user(role=Role.ADMIN, tenant_id=await create_tenant())
    doctor_id, ids = await _seed(tenant_id, patient_user_id=owner.id)

    params = {"doctor_id": str(doctor_id)}
    assert set(await _list(async_client, await auth_headers(owner, step_up=True), **params)) == ids
    assert await _list(async_client, await auth_headers(stranger, step_up=True), **params) == []
    assert await _list(async_client, await auth_headers(outsider, step_up=True), **params) == []
