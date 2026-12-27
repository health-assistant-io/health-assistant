"""A scoped credential never creates system-scoped catalog rows.

A PAT carries its owner's role *name*. For a SYSTEM_ADMIN owner that name used to
land a create in the system scope (``tenant_id`` NULL), which the credential's
tenant-bound row-level-security context refuses: ``POST /biomarkers/`` answered 500
(``new row violates row-level security policy for table "biomarker_definitions"``).
Scoped credentials are capped at tenant reach, so such a create lands tenant-scoped,
like an ADMIN's. A human SYSTEM_ADMIN session still creates system rows.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from app.catalogs.policy import acting_role
from app.models.enums import Role
from tests._auth_helpers import create_tenant, create_user, make_user_headers
from tests.test_api_tokens import _create_pat, _headers

PERMISSIONS = ["catalog:read", "catalog:create"]


def test_acting_role_caps_a_scoped_system_admin_at_tenant_reach():
    session = SimpleNamespace(role="SYSTEM_ADMIN")
    pat = SimpleNamespace(role="SYSTEM_ADMIN", pat_id="p")
    principal = SimpleNamespace(role=Role.SYSTEM_ADMIN, integration_principal_id="i")
    manager_pat = SimpleNamespace(role="MANAGER", pat_id="p")
    assert acting_role(session) == "SYSTEM_ADMIN"
    assert acting_role(pat) is Role.ADMIN
    assert acting_role(principal) is Role.ADMIN
    assert acting_role(manager_pat) == "MANAGER"


async def _create_biomarker(client: AsyncClient, headers: dict, slug: str):
    return await client.post(
        "/api/v1/biomarkers/",
        headers=headers,
        json={
            "slug": slug,
            "name": slug,
            "code": f"ha-{slug}",
            "coding_system": "custom",
            "value_type": "quantity",
            "is_telemetry": False,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_role", [Role.SYSTEM_ADMIN, Role.ADMIN, Role.MANAGER])
async def test_a_pat_creates_a_tenant_scoped_biomarker(async_client: AsyncClient, owner_role):
    tenant_id = await create_tenant()
    owner = await create_user(role=owner_role, tenant_id=tenant_id)
    _row, plaintext = await _create_pat(owner, PERMISSIONS)

    slug = f"pat-bio-{uuid.uuid4().hex[:8]}"
    created = await _create_biomarker(async_client, _headers(plaintext), slug)

    assert created.status_code == 201, created.text
    assert created.json()["scope"] == "tenant"


@pytest.mark.asyncio
async def test_a_system_admin_session_still_creates_a_system_biomarker(
    async_client: AsyncClient,
):
    _user, headers = await make_user_headers(role=Role.SYSTEM_ADMIN)

    created = await _create_biomarker(async_client, headers, f"sys-bio-{uuid.uuid4().hex[:8]}")

    assert created.status_code == 201, created.text
    assert created.json()["scope"] == "system"


@pytest.mark.asyncio
async def test_a_pat_cannot_create_a_global_concept(async_client: AsyncClient):
    tenant_id = await create_tenant()
    owner = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_id)
    _row, plaintext = await _create_pat(owner, PERMISSIONS)

    created = await async_client.post(
        "/api/v1/concepts",
        headers=_headers(plaintext),
        json={
            "slug": f"pat-global-{uuid.uuid4().hex[:8]}",
            "name": "Scoped Global",
            "kinds": ["disease"],
            "tenant_scoped": False,
        },
    )

    assert created.status_code == 403, created.text
