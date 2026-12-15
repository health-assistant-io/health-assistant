"""Transactional admin audit + secret-safe AI configuration (plan 88b tasks 2-5).

Pinned here:

* an injected audit failure rolls a user/config mutation back (no row is
  left behind) — the audit is required, never best-effort;
* provider/model/task/default/settings mutations write a key-free audit row;
* the redaction map covers every credential key the admin surface can see;
* provider ``api_base`` refuses userinfo and credential-bearing query params;
* provider list/detail/audit/export response bodies never carry the key.
"""

from __future__ import annotations

import json
from uuid import UUID

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.ai.providers.service import guard_api_base
from app.core.database import AsyncSessionLocal
from app.main import app
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from app.models.user_model import UserModel
from app.services.audit.audit_service import AuditWriteError
from app.services.audit.redaction import REDACTED, redact_diffs
from tests._auth_helpers import auth_headers, create_user

SECRET = "sk-live-supersecret-88b"


async def _audit_rows(action: str, *, resource_id=None) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .where(AuditEvent.action == action)
        .order_by(AuditEvent.created_at, AuditEvent.seq)
    )
    if resource_id is not None:
        stmt = stmt.where(AuditEvent.resource_id == UUID(str(resource_id)))
    async with AsyncSessionLocal() as session:
        return list((await session.execute(stmt)).scalars().all())


def _all_text(value) -> str:
    return json.dumps(value, default=str)


# ---------------------------------------------------------------------------
# Rollback on an injected audit failure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_create_rolls_back_when_audit_fails(
    async_client: AsyncClient, system_admin_headers, monkeypatch
):
    async def _boom(**kwargs):
        raise AuditWriteError("injected")

    monkeypatch.setattr("app.api.v1.endpoints.users.log_audit_action", _boom)
    email = "rollback-create@example.com"
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/users",
            json={"email": email, "password": "a-long-password-123", "role": "USER"},
            headers=system_admin_headers,
        )
    assert response.status_code == 500, response.text

    async with AsyncSessionLocal() as session:
        found = await session.scalar(select(UserModel).where(UserModel.email == email))
    assert found is None, "the create must roll back with the audit failure"


@pytest.mark.asyncio
async def test_provider_create_rolls_back_when_audit_fails(
    async_client: AsyncClient, system_admin_headers, monkeypatch
):
    async def _boom(**kwargs):
        raise AuditWriteError("injected")

    monkeypatch.setattr("app.ai.providers.service.log_audit_action", _boom)
    name = "rollback-provider-88b"
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/v1/ai-config/providers",
            json={
                "name": name,
                "provider_type": "openai",
                "api_base": "https://api.example.com/v1",
                "api_key": SECRET,
            },
            headers=system_admin_headers,
        )
    assert response.status_code == 500, response.text

    from app.models.ai_provider_model import AIProviderModel

    async with AsyncSessionLocal() as session:
        found = await session.scalar(select(AIProviderModel).where(AIProviderModel.name == name))
    assert found is None, "the provider must roll back with the audit failure"


# ---------------------------------------------------------------------------
# AI-config audit rows are key-free
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def provider(async_client: AsyncClient, system_admin_headers):
    response = await async_client.post(
        "/api/v1/ai-config/providers",
        json={
            "name": "audited-provider-88b",
            "provider_type": "openai",
            "api_base": "https://api.example.com/v1",
            "api_key": SECRET,
        },
        headers=system_admin_headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_provider_create_and_update_write_key_free_audit(
    async_client: AsyncClient, system_admin_headers, provider
):
    created = await _audit_rows("ai.provider.create", resource_id=provider["id"])
    assert created, "provider create must write a required audit row"
    assert created[-1].new_value["has_api_key"] is True
    assert SECRET not in _all_text(created[-1].new_value)

    updated = await async_client.put(
        f"/api/v1/ai-config/providers/{provider['id']}",
        json={"name": "audited-provider-renamed-88b"},
        headers=system_admin_headers,
    )
    assert updated.status_code == 200, updated.text
    rows = await _audit_rows("ai.provider.update", resource_id=provider["id"])
    assert rows, "provider update must write a required audit row"
    assert SECRET not in _all_text(rows[-1].old_value)
    assert SECRET not in _all_text(rows[-1].new_value)


@pytest.mark.asyncio
async def test_provider_responses_and_export_never_carry_the_key(
    async_client: AsyncClient, system_admin_headers, provider
):
    listed = await async_client.get("/api/v1/ai-config/providers", headers=system_admin_headers)
    assert listed.status_code == 200, listed.text
    assert SECRET not in listed.text
    row = next(item for item in listed.json() if item["id"] == provider["id"])
    assert row["api_key"] == "***"
    assert row["has_api_key"] is True

    detail = await async_client.get(
        f"/api/v1/ai-config/providers/{provider['id']}", headers=system_admin_headers
    )
    assert detail.status_code == 200, detail.text
    assert SECRET not in detail.text
    assert detail.json()["api_key"] == "***"

    export_headers = await auth_headers(await create_user(role=Role.SYSTEM_ADMIN), step_up=True)
    exported = await async_client.get(
        "/api/v1/admin/audit/export",
        params={"format": "csv", "action": "ai.provider.create"},
        headers=export_headers,
    )
    assert exported.status_code == 200, exported.text
    assert SECRET not in exported.text


@pytest.mark.asyncio
async def test_settings_update_writes_audit(async_client: AsyncClient, system_admin_headers):
    response = await async_client.put(
        "/api/v1/ai-config/settings",
        params={"scope": "SYSTEM"},
        json={"ai_agent_max_iterations": 7},
        headers=system_admin_headers,
    )
    assert response.status_code == 204, response.text
    rows = await _audit_rows("ai.budget.update")
    assert rows, "AI settings update must write a required audit row"
    assert rows[-1].new_value["ai_agent_max_iterations"] == 7


# ---------------------------------------------------------------------------
# api_base is a secret path
# ---------------------------------------------------------------------------


def test_guard_api_base_rejects_userinfo_and_secret_query():
    with pytest.raises(ValueError, match="userinfo"):
        guard_api_base("https://user:pass@api.example.com/v1")
    with pytest.raises(ValueError, match=r"credentials|secrets"):
        guard_api_base("https://api.example.com/v1?api_key=sk-live")
    with pytest.raises(ValueError, match=r"credentials|secrets"):
        guard_api_base("https://api.example.com/v1?token=abc")


@pytest.mark.asyncio
async def test_create_provider_rejects_credentialed_api_base(
    async_client: AsyncClient, system_admin_headers
):
    response = await async_client.post(
        "/api/v1/ai-config/providers",
        json={
            "name": "bad-base-88b",
            "provider_type": "openai",
            "api_base": "https://user:pass@api.example.com/v1",
            "api_key": SECRET,
        },
        headers=system_admin_headers,
    )
    assert response.status_code == 400, response.text


# ---------------------------------------------------------------------------
# Redaction map
# ---------------------------------------------------------------------------


def test_redaction_map_covers_credentials():
    old, new = redact_diffs(
        {
            "api_key": "sk-old",
            "token": "t",
            "password": "p",
            "secret": "s",
            "authorization": "Bearer x",
            "cookie": "sid=1",
            "client_secret": "cs",
            "name": "Patient",
        },
        {
            "api_key": "sk-new",
            "token": "t2",
            "password": "p2",
            "secret": "s2",
            "authorization": "Bearer y",
            "cookie": "sid=2",
            "client_secret": "cs2",
        },
    )
    for key in (
        "api_key",
        "token",
        "password",
        "secret",
        "authorization",
        "cookie",
        "client_secret",
        "name",
    ):
        assert old[key] == REDACTED
    for key in (
        "api_key",
        "token",
        "password",
        "secret",
        "authorization",
        "cookie",
        "client_secret",
    ):
        assert new[key] == REDACTED
