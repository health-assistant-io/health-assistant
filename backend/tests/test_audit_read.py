"""Audit read/export surface (plan 88b task 7, ADR-0044 A8).

Pinned here:

* one debounced ``admin.audit_view`` row per actor/surface/tenant window;
* the read row is best-effort + alarmed, never fail-closed (an audit-lane
  outage must not lock operators out of the outage surface);
* CSV export neutralizes spreadsheet formulas;
* the deep link's filters (action/resource_type) are honoured server-side;
* the existing cap/header pair stays the contract pair.
"""

from __future__ import annotations

import csv
import io
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from app.services.audit.audit_service import log_audit_action
from tests._auth_helpers import auth_headers, create_tenant, create_user


class FakeRedis:
    """Minimal dict-backed store for the debounce key."""

    def __init__(self):
        self.store: dict[str, str] = {}

    async def set(self, key, value, ex=None, nx=False):
        if nx and key in self.store:
            return None
        self.store[key] = str(value)
        return True

    async def get(self, key):
        return self.store.get(key)

    async def delete(self, *keys):
        return sum(1 for key in keys if self.store.pop(key, None) is not None)

    async def exists(self, *keys):
        return sum(1 for key in keys if key in self.store)

    async def scan_iter(self, pattern):
        import fnmatch

        for key in list(self.store):
            if fnmatch.fnmatch(key, pattern):
                yield key


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.core.redis.redis_client", fake)
    return fake


async def _seed(tenant_id, user_id, action: str, *, resource_type="viewer_read"):
    await log_audit_action(
        required=True,
        tenant_id=tenant_id,
        user_id=user_id,
        action=action,
        resource_type=resource_type,
        resource_id=uuid.uuid4(),
        outcome="ok",
        new_value={"probe": True},
    )


async def _view_rows(tenant_id) -> list[AuditEvent]:
    async with AsyncSessionLocal() as session:
        return list(
            (
                await session.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "admin.audit_view",
                        AuditEvent.tenant_id == tenant_id,
                        AuditEvent.outcome == "ok",
                    )
                )
            )
            .scalars()
            .all()
        )


# ---------------------------------------------------------------------------
# Debounced read row
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_viewer_open_writes_one_debounced_read_row(async_client: AsyncClient):
    tenant = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant)
    await _seed(tenant, admin.id, "read88b.probe")
    headers = await auth_headers(admin)

    first = await async_client.get(
        "/api/v1/admin/audit", headers=headers, params={"resource_type": "viewer_read"}
    )
    second = await async_client.get(
        "/api/v1/admin/audit", headers=headers, params={"resource_type": "viewer_read"}
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text

    opens = await _view_rows(tenant)
    assert len(opens) == 1, "the reader open is debounced to one row per window"
    assert opens[0].new_value["surface"] == "admin.audit"


@pytest.mark.asyncio
async def test_read_row_failure_does_not_break_the_surface(async_client: AsyncClient, monkeypatch):
    tenant = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant)
    headers = await auth_headers(admin)

    async def _boom(**kwargs):
        raise RuntimeError("audit lane down")

    monkeypatch.setattr("app.api.v1.endpoints.admin.log_audit_action", _boom)
    response = await async_client.get("/api/v1/admin/audit", headers=headers)
    assert response.status_code == 200, response.text


# ---------------------------------------------------------------------------
# CSV neutralization
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_csv_export_neutralizes_formula_cells(async_client: AsyncClient):
    dangerous = "=cmd|' /C calc'!A0"
    await log_audit_action(
        required=True,
        tenant_id=None,
        user_id=None,
        action=dangerous,
        resource_type="formula_probe",
        outcome="ok",
    )
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    response = await async_client.get(
        "/api/v1/admin/audit/export",
        params={"format": "csv", "action": dangerous},
        headers=await auth_headers(sysadmin, step_up=True),
    )
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows and rows[0][8] == "action"
    assert rows[1][8].startswith("'="), rows[1]
    assert not rows[1][8].startswith("=")


@pytest.mark.asyncio
async def test_export_keeps_the_contract_cap_headers(async_client: AsyncClient):
    import app.api.v1.endpoints.admin as admin_endpoint

    await _seed(None, None, "read88b.cap")
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    response = await async_client.get(
        "/api/v1/admin/audit/export",
        params={"format": "json", "action": "read88b.cap"},
        headers=await auth_headers(sysadmin, step_up=True),
    )
    assert response.status_code == 200, response.text
    assert response.headers["x-audit-export-truncated"] == "false"
    assert int(response.headers["x-audit-export-total"]) >= 1
    assert admin_endpoint.AUDIT_EXPORT_MAX_ROWS == 10000


# ---------------------------------------------------------------------------
# Deep-linked filters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deep_linked_filters_are_honoured(async_client: AsyncClient):
    tenant = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant)
    await _seed(tenant, admin.id, "read88b.link.a", resource_type="patient")
    await _seed(tenant, admin.id, "read88b.link.b", resource_type="tenant")
    headers = await auth_headers(admin)

    response = await async_client.get(
        "/api/v1/admin/audit",
        headers=headers,
        params={"action": "read88b.link.a", "resource_type": "patient"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["action"] == "read88b.link.a"
    assert body["items"][0]["resource_type"] == "patient"
