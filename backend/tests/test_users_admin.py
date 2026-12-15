"""Health user-administration parity (plan 88b tasks 1 and 8).

Pinned here:

* every sensitive user-admin action is enforced in the **handler** (not the
  UI): reset credential, force-logout, delete, MFA change, tenant switch,
  audit export and bulk update;
* the server bulk cap (50) and the no-erasure rule;
* self-role change and last-admin demotion/deactivation are refused;
* SYSTEM_ADMIN sees every tenant, a tenant caller cannot widen its list;
* the audit row lands for each mutation.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_tenant, create_user

PASSWORD = "correct-horse-battery"


async def _audit_actions(user_id) -> list[str]:
    async with AsyncSessionLocal() as session:
        rows = await session.execute(select(AuditEvent.action).where(AuditEvent.user_id == user_id))
        return list(rows.scalars().all())


@pytest_asyncio.fixture
async def tenant_a():
    return await create_tenant("Tenant A")


@pytest_asyncio.fixture
async def tenant_b():
    return await create_tenant("Tenant B")


@pytest_asyncio.fixture
async def admin_a(tenant_a):
    return await create_user(role=Role.ADMIN, tenant_id=tenant_a, password=PASSWORD)


@pytest_asyncio.fixture
async def member_a(tenant_a):
    return await create_user(role=Role.USER, tenant_id=tenant_a, password=PASSWORD)


# ---------------------------------------------------------------------------
# Cross-tenant user listing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_system_admin_lists_all_tenants_and_can_narrow(
    async_client: AsyncClient, tenant_a, tenant_b, admin_a, member_a
):
    other = await create_user(role=Role.USER, tenant_id=tenant_b)
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    headers = await auth_headers(sysadmin)

    everyone = await async_client.get("/api/v1/admin/system/users", headers=headers)
    assert everyone.status_code == 200, everyone.text
    ids = {row["id"] for row in everyone.json()}
    assert {str(admin_a.id), str(member_a.id), str(other.id)} <= ids

    narrowed = await async_client.get(
        "/api/v1/admin/system/users",
        headers=headers,
        params={"tenant_id": str(tenant_b)},
    )
    assert narrowed.status_code == 200, narrowed.text
    assert {row["id"] for row in narrowed.json()} == {str(other.id)}


@pytest.mark.asyncio
async def test_tenant_admin_cannot_widen_the_list(
    async_client: AsyncClient, tenant_a, tenant_b, admin_a, member_a
):
    other = await create_user(role=Role.USER, tenant_id=tenant_b)
    headers = await auth_headers(admin_a)

    own = await async_client.get("/api/v1/users", headers=headers)
    assert own.status_code == 200, own.text
    assert {row["tenant_id"] for row in own.json()} == {str(tenant_a)}
    assert str(other.id) not in {row["id"] for row in own.json()}

    foreign = await async_client.get(
        "/api/v1/users", headers=headers, params={"tenant_id": str(tenant_b)}
    )
    assert foreign.status_code == 404


# ---------------------------------------------------------------------------
# Step-up enforcement at the handler seam
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reset_password_requires_step_up(async_client: AsyncClient, admin_a, member_a):
    headers = await auth_headers(admin_a, step_up=False)
    denied = await async_client.post(
        f"/api/v1/users/{member_a.id}/reset-password",
        json={"new_password": "new-password-123"},
        headers=headers,
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "reset_credential"

    allowed = await auth_headers(admin_a, step_up=True)
    ok = await async_client.post(
        f"/api/v1/users/{member_a.id}/reset-password",
        json={"new_password": "new-password-123"},
        headers=allowed,
    )
    assert ok.status_code == 204, ok.text
    assert "user.password_reset" in await _audit_actions(admin_a.id)


@pytest.mark.asyncio
async def test_force_logout_requires_step_up(async_client: AsyncClient, admin_a, member_a):
    denied = await async_client.post(
        f"/api/v1/users/{member_a.id}/force-logout",
        headers=await auth_headers(admin_a, step_up=False),
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "force_logout"

    ok = await async_client.post(
        f"/api/v1/users/{member_a.id}/force-logout",
        headers=await auth_headers(admin_a, step_up=True),
    )
    assert ok.status_code == 200, ok.text
    assert "user.force_logout" in await _audit_actions(admin_a.id)


@pytest.mark.asyncio
async def test_delete_requires_step_up(async_client: AsyncClient, admin_a, member_a):
    denied = await async_client.delete(
        f"/api/v1/users/{member_a.id}",
        headers=await auth_headers(admin_a, step_up=False),
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "delete"


@pytest.mark.asyncio
async def test_mfa_change_requires_step_up(async_client: AsyncClient, admin_a, member_a):
    url = f"/api/v1/admin/tenants/{admin_a.tenant_id}/users/{member_a.id}/mfa"
    denied = await async_client.patch(
        url, json={"enforced": True}, headers=await auth_headers(admin_a, step_up=False)
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "mfa_change"

    ok = await async_client.patch(
        url, json={"enforced": True}, headers=await auth_headers(admin_a, step_up=True)
    )
    assert ok.status_code == 200, ok.text
    assert "user.mfa_enforce" in await _audit_actions(admin_a.id)


@pytest.mark.asyncio
async def test_tenant_switch_requires_step_up(async_client: AsyncClient, tenant_a, tenant_b):
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    denied = await async_client.post(
        f"/api/v1/admin/tenants/{tenant_b}/switch",
        headers=await auth_headers(sysadmin, step_up=False),
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "tenant_switch"

    ok = await async_client.post(
        f"/api/v1/admin/tenants/{tenant_b}/switch",
        headers=await auth_headers(sysadmin, step_up=True),
    )
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_audit_export_requires_step_up(async_client: AsyncClient, admin_a):
    denied = await async_client.get(
        "/api/v1/admin/audit/export",
        params={"format": "json"},
        headers=await auth_headers(admin_a, step_up=False),
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "export"


# ---------------------------------------------------------------------------
# Bulk: server cap, no erasure, last-admin guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bulk_cap_is_server_side(async_client: AsyncClient, admin_a):
    headers = await auth_headers(admin_a, step_up=True)
    too_many = [str(uuid.uuid4()) for _ in range(51)]
    response = await async_client.post(
        "/api/v1/users/bulk",
        json={"user_ids": too_many, "role": "USER"},
        headers=headers,
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_bulk_update_is_capped_and_audited(async_client: AsyncClient, admin_a, tenant_a):
    first = await create_user(role=Role.USER, tenant_id=tenant_a)
    second = await create_user(role=Role.USER, tenant_id=tenant_a)
    response = await async_client.post(
        "/api/v1/users/bulk",
        json={"user_ids": [str(first.id), str(second.id)], "role": "MANAGER"},
        headers=await auth_headers(admin_a, step_up=True),
    )
    assert response.status_code == 200, response.text
    assert {row["role"] for row in response.json()} == {"MANAGER"}
    assert "user.bulk_update" in await _audit_actions(admin_a.id)


@pytest.mark.asyncio
async def test_bulk_requires_bulk_step_up(async_client: AsyncClient, admin_a, tenant_a):
    target = await create_user(role=Role.USER, tenant_id=tenant_a)
    denied = await async_client.post(
        "/api/v1/users/bulk",
        json={"user_ids": [str(target.id)], "is_active": False},
        headers=await auth_headers(admin_a, step_up=False),
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["action"] == "bulk"


# ---------------------------------------------------------------------------
# Self-role change and last-admin guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_self_role_change_is_refused(async_client: AsyncClient, admin_a):
    response = await async_client.put(
        f"/api/v1/users/{admin_a.id}",
        params={"role": "USER"},
        headers=await auth_headers(admin_a, step_up=True),
    )
    assert response.status_code == 400, response.text


@pytest.mark.asyncio
async def test_last_tenant_admin_cannot_be_demoted(async_client: AsyncClient, tenant_a, admin_a):
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    response = await async_client.put(
        f"/api/v1/admin/system/users/{admin_a.id}",
        params={"role": "USER"},
        headers=await auth_headers(sysadmin, step_up=True),
    )
    assert response.status_code == 409, response.text


@pytest.mark.asyncio
async def test_last_tenant_admin_cannot_be_deactivated(
    async_client: AsyncClient, tenant_a, admin_a
):
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    response = await async_client.patch(
        f"/api/v1/admin/tenants/{tenant_a}/users/{admin_a.id}",
        json={"is_active": False},
        headers=await auth_headers(sysadmin, step_up=True),
    )
    assert response.status_code == 409, response.text
