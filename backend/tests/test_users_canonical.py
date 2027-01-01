"""Health identity/users canonical split (plan 89-4b).

Pins the tenant/system admin paths, the one-release ``/users`` and
``/users/me`` aliases, and the parity the family contract promises: the same
handler/dependency graph for the alias and canonical pair, identical
``RoutePolicy``, exact deprecation headers only on the alias, hidden-404 for a
foreign tenant, SYSTEM_ADMIN cross-tenant only on ``/admin/system/users``,
step-up, and the same-transaction audit.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.authz.policy import RouteClass
from app.core.authz.route_policy import resolve_route_policy
from app.core.database import AsyncSessionLocal
from app.main import app
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from app.models.user_model import UserModel
from tests._auth_helpers import auth_headers, create_tenant, create_user

PASSWORD = "correct-horse-battery"
DEPRECATION = "@1797033600"
SUNSET = "Wed, 30 Jun 2027 00:00:00 GMT"


@pytest_asyncio.fixture
async def tenant_a():
    return await create_tenant("Canonical Tenant A")


@pytest_asyncio.fixture
async def tenant_b():
    return await create_tenant("Canonical Tenant B")


@pytest_asyncio.fixture
async def admin_a(tenant_a):
    return await create_user(role=Role.ADMIN, tenant_id=tenant_a, password=PASSWORD)


@pytest_asyncio.fixture
async def member_a(tenant_a):
    return await create_user(role=Role.USER, tenant_id=tenant_a, password=PASSWORD)


async def _audit_actions(user_id) -> list[str]:
    async with AsyncSessionLocal() as session:
        rows = await session.execute(select(AuditEvent.action).where(AuditEvent.user_id == user_id))
        return list(rows.scalars().all())


def _assert_alias_headers(response) -> None:
    assert response.headers["Deprecation"] == DEPRECATION
    assert response.headers["Sunset"] == SUNSET


def _assert_no_alias_headers(response) -> None:
    assert "Deprecation" not in response.headers
    assert "Sunset" not in response.headers


# ---------------------------------------------------------------------------
# Identity: /me canonical, /users/me alias
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_canonical_and_users_me_alias_share_body(async_client: AsyncClient):
    user = await create_user(password=PASSWORD)
    headers = await auth_headers(user)

    canonical = await async_client.get("/api/v1/me", headers=headers)
    alias = await async_client.get("/api/v1/users/me", headers=headers)

    assert canonical.status_code == 200, canonical.text
    assert alias.status_code == 200, alias.text
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


@pytest.mark.asyncio
async def test_anonymous_identity_and_admin_routes_are_401(async_client: AsyncClient):
    for path in (
        "/api/v1/me",
        "/api/v1/users/me",
        "/api/v1/admin/users",
        "/api/v1/admin/system/users",
    ):
        response = await async_client.get(path)
        assert response.status_code == 401, (path, response.text)


@pytest.mark.asyncio
async def test_self_delete_alias_headers(async_client: AsyncClient):
    user = await create_user(password=PASSWORD)
    headers = await auth_headers(user)

    response = await async_client.request(
        "DELETE",
        "/api/v1/users/me",
        json={"password": PASSWORD},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["message"] == "Account erased"
    _assert_alias_headers(response)


# ---------------------------------------------------------------------------
# Tenant admin surface
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tenant_admin_lists_own_tenant_on_canonical_and_alias(
    async_client: AsyncClient, tenant_a, tenant_b, admin_a, member_a
):
    other = await create_user(role=Role.USER, tenant_id=tenant_b)
    headers = await auth_headers(admin_a)

    canonical = await async_client.get("/api/v1/admin/users", headers=headers)
    alias = await async_client.get("/api/v1/users", headers=headers)

    assert canonical.status_code == 200, canonical.text
    assert alias.status_code == 200, alias.text
    assert canonical.json() == alias.json()
    assert {row["tenant_id"] for row in canonical.json()} == {str(tenant_a)}
    assert str(other.id) not in {row["id"] for row in canonical.json()}
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)

    foreign = await async_client.get(
        "/api/v1/admin/users", headers=headers, params={"tenant_id": str(tenant_b)}
    )
    assert foreign.status_code == 404, foreign.text


@pytest.mark.asyncio
async def test_tenant_admin_creates_in_its_own_tenant(
    async_client: AsyncClient, tenant_a, admin_a
):
    email = f"canonical-create-{uuid.uuid4().hex[:8]}@example.com"
    response = await async_client.post(
        "/api/v1/admin/users",
        json={
            "email": email,
            "password": "a-long-password-123",
            "role": "USER",
        },
        headers=await auth_headers(admin_a),
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == email
    assert response.json()["tenant_id"] == str(tenant_a)
    assert "user.create" in await _audit_actions(admin_a.id)


@pytest.mark.asyncio
async def test_tenant_admin_cannot_create_into_a_foreign_tenant(
    async_client: AsyncClient, tenant_a, tenant_b, admin_a
):
    response = await async_client.post(
        "/api/v1/admin/users",
        json={
            "email": "foreign-create@example.com",
            "password": "a-long-password-123",
            "role": "USER",
            "tenant_id": str(tenant_b),
        },
        headers=await auth_headers(admin_a),
    )
    assert response.status_code == 404, response.text

    async with AsyncSessionLocal() as session:
        found = await session.scalar(
            select(UserModel).where(UserModel.email == "foreign-create@example.com")
        )
    assert found is None


@pytest.mark.asyncio
async def test_manager_is_denied_by_the_closed_catalog(
    async_client: AsyncClient, tenant_a
):
    manager = await create_user(role=Role.MANAGER, tenant_id=tenant_a)
    response = await async_client.get(
        "/api/v1/admin/users", headers=await auth_headers(manager)
    )
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "Access denied"


@pytest.mark.asyncio
async def test_non_admin_is_denied_on_both_admin_scopes(
    async_client: AsyncClient, tenant_a, member_a
):
    headers = await auth_headers(member_a)
    for path in ("/api/v1/admin/users", "/api/v1/admin/system/users"):
        response = await async_client.get(path, headers=headers)
        assert response.status_code == 403, (path, response.text)
        assert response.json()["detail"] == "Access denied"


# ---------------------------------------------------------------------------
# System admin surface and hidden-404s
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_system_admin_cross_tenant_lives_only_on_the_system_route(
    async_client: AsyncClient, tenant_a, tenant_b, admin_a, member_a
):
    other = await create_user(role=Role.USER, tenant_id=tenant_b)
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_a)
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

    # The tenant canonical path is not a cross-tenant door.
    tenant_path = await async_client.get("/api/v1/admin/users", headers=headers)
    assert tenant_path.status_code == 200, tenant_path.text
    assert {row["tenant_id"] for row in tenant_path.json()} == {str(tenant_a)}


@pytest.mark.asyncio
async def test_switched_system_admin_stays_in_its_target_tenant(
    async_client: AsyncClient, tenant_a, tenant_b, admin_a
):
    other = await create_user(role=Role.USER, tenant_id=tenant_b)
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_a)
    switched = await auth_headers(
        sysadmin,
        extra_claims={
            "tenant_id": str(tenant_a),
            "original_tenant_id": str(sysadmin.tenant_id),
            "original_user_id": str(sysadmin.id),
            "switched": True,
            "scoped_tenant_id": str(tenant_a),
        },
    )

    own = await async_client.get("/api/v1/admin/system/users", headers=switched)
    assert own.status_code == 200, own.text
    assert {row["tenant_id"] for row in own.json()} == {str(tenant_a)}
    assert str(other.id) not in {row["id"] for row in own.json()}

    foreign = await async_client.get(
        "/api/v1/admin/system/users",
        headers=switched,
        params={"tenant_id": str(tenant_b)},
    )
    assert foreign.status_code == 404, foreign.text


@pytest.mark.asyncio
async def test_tenant_admin_cannot_reach_the_system_route(
    async_client: AsyncClient, admin_a
):
    response = await async_client.get(
        "/api/v1/admin/system/users", headers=await auth_headers(admin_a)
    )
    assert response.status_code == 403, response.text


# ---------------------------------------------------------------------------
# Bulk, step-up and audit transaction on the canonical paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bulk_cap_on_canonical_path(async_client: AsyncClient, admin_a):
    headers = await auth_headers(admin_a, step_up=True)
    too_many = [str(uuid.uuid4()) for _ in range(51)]
    response = await async_client.post(
        "/api/v1/admin/users/bulk",
        json={"user_ids": too_many, "role": "USER"},
        headers=headers,
    )
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
async def test_bulk_update_is_audited_on_canonical_path(
    async_client: AsyncClient, admin_a, tenant_a
):
    first = await create_user(role=Role.USER, tenant_id=tenant_a)
    second = await create_user(role=Role.USER, tenant_id=tenant_a)
    response = await async_client.post(
        "/api/v1/admin/users/bulk",
        json={"user_ids": [str(first.id), str(second.id)], "role": "MANAGER"},
        headers=await auth_headers(admin_a, step_up=True),
    )
    assert response.status_code == 200, response.text
    assert {row["role"] for row in response.json()} == {"MANAGER"}
    assert "user.bulk_update" in await _audit_actions(admin_a.id)


@pytest.mark.asyncio
async def test_step_up_is_enforced_on_the_canonical_security_actions(
    async_client: AsyncClient, admin_a, member_a
):
    no_step_up = await auth_headers(admin_a, step_up=False)

    reset = await async_client.post(
        f"/api/v1/admin/users/{member_a.id}/reset-password",
        json={"new_password": "new-password-123"},
        headers=no_step_up,
    )
    assert reset.status_code == 403, reset.text
    assert reset.json()["detail"]["action"] == "reset_credential"

    force = await async_client.post(
        f"/api/v1/admin/users/{member_a.id}/force-logout", headers=no_step_up
    )
    assert force.status_code == 403, force.text
    assert force.json()["detail"]["action"] == "force_logout"

    delete = await async_client.delete(
        f"/api/v1/admin/users/{member_a.id}", headers=no_step_up
    )
    assert delete.status_code == 403, delete.text
    assert delete.json()["detail"]["action"] == "delete"


@pytest.mark.asyncio
async def test_canonical_create_rolls_back_when_audit_fails(
    async_client: AsyncClient, tenant_a, monkeypatch
):
    async def _boom(**kwargs):
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr("app.api.v1.endpoints.users.log_audit_action", _boom)
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_a)
    headers = await auth_headers(sysadmin)
    email = "canonical-rollback@example.com"

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/admin/system/users",
            json={"email": email, "password": "a-long-password-123", "role": "USER"},
            headers=headers,
        )
    assert response.status_code == 500, response.text

    async with AsyncSessionLocal() as session:
        found = await session.scalar(select(UserModel).where(UserModel.email == email))
    assert found is None


# ---------------------------------------------------------------------------
# Alias/canonical dependency and route-policy parity
# ---------------------------------------------------------------------------


def test_alias_and_canonical_resolve_to_the_same_policy():
    pairs = [
        ("GET", "/api/v1/admin/users", "/api/v1/users"),
        ("POST", "/api/v1/admin/users", "/api/v1/users"),
        ("POST", "/api/v1/admin/users/bulk", "/api/v1/users/bulk"),
        ("GET", "/api/v1/admin/users/{user_id}", "/api/v1/users/{user_id}"),
        ("PUT", "/api/v1/admin/users/{user_id}", "/api/v1/users/{user_id}"),
        ("DELETE", "/api/v1/admin/users/{user_id}", "/api/v1/users/{user_id}"),
        (
            "POST",
            "/api/v1/admin/users/{user_id}/reset-password",
            "/api/v1/users/{user_id}/reset-password",
        ),
        (
            "POST",
            "/api/v1/admin/users/{user_id}/force-logout",
            "/api/v1/users/{user_id}/force-logout",
        ),
    ]
    for method, canonical, alias in pairs:
        canonical_policy = resolve_route_policy(method, canonical, RouteClass.SESSION)
        alias_policy = resolve_route_policy(method, alias, RouteClass.SESSION)
        assert canonical_policy is not None, (method, canonical)
        assert alias_policy is not None, (method, alias)
        assert (canonical_policy.permission, canonical_policy.scope) == (
            alias_policy.permission,
            alias_policy.scope,
        ), (method, canonical, alias)

    system = resolve_route_policy("GET", "/api/v1/admin/system/users", RouteClass.SESSION)
    assert system is not None
    assert system.scope.value == "system"


def test_openapi_marks_aliases_deprecated_with_unique_operation_ids():
    paths = app.openapi()["paths"]
    assert paths["/api/v1/users/me"]["get"]["deprecated"] is True
    assert paths["/api/v1/users/me"]["delete"]["deprecated"] is True
    assert "deprecated" not in paths["/api/v1/me"]["get"]
    assert paths["/api/v1/users"]["get"]["deprecated"] is True
    assert "deprecated" not in paths["/api/v1/admin/users"]["get"]
    assert "deprecated" not in paths["/api/v1/admin/system/users"]["get"]

    operation_ids: list[Any] = []
    for path, item in paths.items():
        if "users" not in path and path != "/api/v1/me":
            continue
        for operation in item.values():
            if isinstance(operation, dict) and operation.get("operationId"):
                operation_ids.append(operation["operationId"])
    assert len(operation_ids) == len(set(operation_ids))


@pytest.mark.asyncio
async def test_system_admin_grants_role_from_json_body_and_revokes_sessions(
    async_client: AsyncClient, tenant_a, tenant_b
):
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_a)
    member = await create_user(role=Role.USER, tenant_id=tenant_b)
    prior_headers = await auth_headers(member)
    prior_check = await async_client.get("/api/v1/me", headers=prior_headers)
    assert prior_check.status_code == 200, prior_check.text

    response = await async_client.put(
        f"/api/v1/admin/system/users/{member.id}",
        json={"role": "SYSTEM_ADMIN"},
        headers=await auth_headers(sysadmin, step_up=True),
    )
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "SYSTEM_ADMIN"

    async with AsyncSessionLocal() as session:
        row = await session.get(UserModel, member.id)
        assert row is not None
        assert row.role == Role.SYSTEM_ADMIN
        assert row.settings.get("role") is None
        assert int(row.token_version) > 1
    assert "user.role_change" in await _audit_actions(sysadmin.id)

    stale = await async_client.get("/api/v1/me", headers=prior_headers)
    assert stale.status_code == 401, stale.text


@pytest.mark.asyncio
async def test_tenant_admin_updates_role_from_json_body(
    async_client: AsyncClient, tenant_a, admin_a, member_a
):
    response = await async_client.put(
        f"/api/v1/admin/users/{member_a.id}",
        json={"role": "MANAGER"},
        headers=await auth_headers(admin_a, step_up=True),
    )
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "MANAGER"

    async with AsyncSessionLocal() as session:
        row = await session.get(UserModel, member_a.id)
        assert row is not None
        assert row.role == Role.MANAGER
        assert row.settings.get("role") is None


@pytest.mark.asyncio
async def test_tenant_admin_cannot_grant_system_admin_from_json_body(
    async_client: AsyncClient, tenant_a, admin_a, member_a
):
    response = await async_client.put(
        f"/api/v1/admin/users/{member_a.id}",
        json={"role": "SYSTEM_ADMIN"},
        headers=await auth_headers(admin_a, step_up=True),
    )
    assert response.status_code == 403, response.text

    async with AsyncSessionLocal() as session:
        row = await session.get(UserModel, member_a.id)
        assert row is not None
        assert row.role == Role.USER
        assert row.settings.get("role") is None
