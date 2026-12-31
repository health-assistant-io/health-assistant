"""``POST /import/fhir`` with a scoped credential (API token).

The route used to refuse every token ("Scoped credentials cannot satisfy a role
gate") even with ``import:fhir`` and the patient granted, so unattended sync
services had to keep a Manager's password. A token is authorized by its own
permission set (the central route gate); the endpoint now only has to keep the
bundle -- a tenant-wide write surface -- inside the one patient the token names.
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.models.api_token import PatientScope
from app.models.enums import Role
from tests._auth_helpers import create_tenant, create_user
from tests.test_api_tokens import _add_patient, _create_pat, _headers

PERMISSIONS = ["import:fhir", "patient:read", "patient:write", "clinical:read", "clinical:write"]
RESULT = {
    "job_id": "",
    "status": "COMPLETED",
    "total_records": 0,
    "processed_records": 0,
    "failed_records": 0,
}


def _bundle(*resources: dict) -> bytes:
    return json.dumps(
        {
            "resourceType": "Bundle",
            "type": "transaction",
            "entry": [{"resource": r, "request": {"method": "PUT"}} for r in resources],
        }
    ).encode()


def _condition(patient: uuid.UUID) -> dict:
    return {
        "resourceType": "Condition",
        "id": str(uuid.uuid4()),
        "subject": {"reference": f"Patient/{patient}"},
    }


async def _setup(role: Role = Role.MANAGER):
    tenant_id = await create_tenant()
    owner = await create_user(role=role, tenant_id=tenant_id)
    own = await _add_patient(tenant_id, owner.id, name="Own")
    other = await _add_patient(tenant_id, None, name="Other")
    _row, plaintext = await _create_pat(
        owner, PERMISSIONS, patient_scope=PatientScope.GRANTED.value, patient_ids=[own]
    )
    return own, other, _headers(plaintext)


async def _post(client: AsyncClient, headers, content: bytes, **form):
    with patch(
        "app.services.imports.service.ImportService.import_from_fhir",
        new=AsyncMock(return_value=RESULT),
    ) as importer:
        response = await client.post(
            "/api/v1/import/fhir",
            headers=headers,
            files={"file": ("b.json", content, "application/json")},
            data=form,
        )
    return response, importer


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [Role.MANAGER, Role.ADMIN])
async def test_a_token_imports_its_patients_resources(async_client: AsyncClient, role):
    own, _other, headers = await _setup(role)

    response, importer = await _post(
        async_client, headers, _bundle(_condition(own)), patient_id=str(own)
    )

    assert response.status_code == 200, response.text
    importer.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_token_must_name_the_patient(async_client: AsyncClient):
    own, _other, headers = await _setup()

    response, importer = await _post(async_client, headers, _bundle(_condition(own)))

    assert response.status_code == 403
    assert "patient_id" in response.json()["detail"]
    importer.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_token_cannot_import_into_a_patient_it_has_no_grant_on(
    async_client: AsyncClient,
):
    _own, other, headers = await _setup()

    response, importer = await _post(
        async_client, headers, _bundle(_condition(other)), patient_id=str(other)
    )

    assert response.status_code in (403, 404)
    importer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "offender",
    [
        lambda own, other: _condition(other),
        lambda own, other: {"resourceType": "Patient", "id": str(own)},
        lambda own, other: {"resourceType": "Condition", "id": str(uuid.uuid4())},
        lambda own, other: {
            "resourceType": "AllergyIntolerance",
            "id": str(uuid.uuid4()),
            "patient": {"reference": f"Patient/{other}"},
        },
    ],
    ids=["other-patient", "patient-resource", "no-patient-reference", "other-patient-element"],
)
async def test_a_token_cannot_write_outside_its_patient(async_client: AsyncClient, offender):
    own, other, headers = await _setup()

    response, importer = await _post(
        async_client,
        headers,
        _bundle(_condition(own), offender(own, other)),
        patient_id=str(own),
    )

    assert response.status_code == 403, response.text
    assert "Entry 1" in response.json()["detail"]
    importer.assert_not_awaited()


@pytest.mark.asyncio
async def test_shared_directories_may_ride_along(async_client: AsyncClient):
    own, _other, headers = await _setup()
    practitioner = {"resourceType": "Practitioner", "id": str(uuid.uuid4())}

    response, importer = await _post(
        async_client, headers, _bundle(practitioner, _condition(own)), patient_id=str(own)
    )

    assert response.status_code == 200, response.text
    importer.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_token_without_the_permission_is_still_refused(async_client: AsyncClient):
    tenant_id = await create_tenant()
    owner = await create_user(role=Role.MANAGER, tenant_id=tenant_id)
    own = await _add_patient(tenant_id, owner.id, name="Own")
    _row, plaintext = await _create_pat(owner, ["patient:read", "clinical:read"])

    response, importer = await _post(
        async_client, _headers(plaintext), _bundle(_condition(own)), patient_id=str(own)
    )

    assert response.status_code == 403
    importer.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_json_is_a_400_for_a_token(async_client: AsyncClient):
    own, _other, headers = await _setup()

    response, importer = await _post(async_client, headers, b"{not json", patient_id=str(own))

    assert response.status_code == 400
    importer.assert_not_awaited()
