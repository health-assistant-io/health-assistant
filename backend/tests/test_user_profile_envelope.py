"""Family user-profile envelope — health's read-only projection (plan 85).

The contract files are vendored byte-identically from dev; this test proves the
GET route returns a schema-valid envelope without an ``X-Profile-Id`` header,
that ``details`` carries tenant/role only (no patient or clinical data), and
that a switched SYSTEM_ADMIN sees the **home** tenant, mirroring
``/users/me``.
"""

import json
import re
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.core.database import AsyncSessionLocal
from app.extensions.contract import validate as validate_contract
from app.models.enums import Role
from app.models.user_model import UserModel
from app.services.user_profile_service import envelope_timezone

from ._auth_helpers import auth_headers, create_tenant, create_user, make_user_headers

CONTRACT_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "user-profile.schema.json"
)
SCHEMA = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))

# A cheap tripwire, not a substitute for the health PHI review (plan §7.2).
FORBIDDEN_DETAIL_TOKENS = (
    "patient",
    "condition",
    "diagnosis",
    "medication",
    "prescription",
    "allerg",
    "vaccin",
    "doctor",
    "document",
    "clinical",
    "phi",
)

# The envelope timestamp is ISO 8601 UTC (schema pattern, plan §3.2).
UPDATED_AT_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$"
)


def _assert_schema_valid(envelope: dict) -> None:
    error = validate_contract(SCHEMA, envelope, SCHEMA)
    assert error is None, f"envelope violates the vendored contract: {error}"


def _parse_timestamp(value: str) -> datetime:
    assert UPDATED_AT_RE.match(value), value
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    return parsed


async def _store_raw_timezone(user_id, raw: str | None) -> None:
    """Store a raw account zone directly, bypassing the PATCH validator."""
    async with AsyncSessionLocal() as session:
        await session.execute(update(UserModel).where(UserModel.id == user_id).values(timezone=raw))
        await session.commit()


@pytest.mark.asyncio
async def test_get_profile_returns_schema_valid_envelope(async_client: AsyncClient):
    user, headers = await make_user_headers(role=Role.USER, full_name="Ada Lovelace")

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    assert response.headers.get("cache-control") == "private, no-store"
    envelope = response.json()
    _assert_schema_valid(envelope)

    assert envelope["schemaVersion"] == 1
    assert envelope["userId"] == str(user.id)
    assert envelope["displayName"] == "Ada Lovelace"
    assert envelope["fullName"] == "Ada Lovelace"
    assert envelope["email"] == user.email
    assert envelope["avatarUrl"] is None
    assert envelope["bio"] == ""
    assert envelope["timezone"] is None
    assert envelope["links"] == []
    assert envelope["details"]["schemaVersion"] == 1
    assert envelope["details"]["product"] == "health"
    assert envelope["details"]["tenantId"] == str(user.tenant_id)
    assert envelope["details"]["role"] == "USER"
    _parse_timestamp(envelope["updatedAt"])


@pytest.mark.asyncio
@pytest.mark.parametrize("timezone", ["UTC", "Europe/Athens"])
async def test_profile_maps_a_valid_user_timezone(async_client: AsyncClient, timezone: str):
    user, headers = await make_user_headers(role=Role.USER, full_name="Zone User")

    set_response = await async_client.patch(
        "/api/v1/me/timezone", headers=headers, json={"timezone": timezone}
    )
    assert set_response.status_code == 200, set_response.text
    assert set_response.json()["timezone"] == timezone

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    envelope = response.json()
    _assert_schema_valid(envelope)
    assert envelope["timezone"] == timezone
    assert envelope["fullName"] == "Zone User"
    assert envelope["email"] == user.email
    assert envelope["avatarUrl"] is None
    assert envelope["bio"] == ""
    assert envelope["links"] == []
    assert set(envelope["details"]) == {
        "schemaVersion",
        "product",
        "tenantId",
        "role",
    }
    assert envelope["details"]["tenantId"] == str(user.tenant_id)
    assert envelope["details"]["role"] == "USER"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_timezone",
    [None, "", "GMT", "EST", "CET", "Not/AZone", "UTC+2", "Europe/Athens/Invalid"],
)
async def test_profile_maps_unset_or_invalid_timezone_to_null(
    async_client: AsyncClient, raw_timezone: str | None
):
    user, headers = await make_user_headers(role=Role.USER, full_name="No Zone")
    await _store_raw_timezone(user.id, raw_timezone)

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    envelope = response.json()
    _assert_schema_valid(envelope)
    assert envelope["timezone"] is None
    blob = json.dumps(envelope).lower()
    for token in FORBIDDEN_DETAIL_TOKENS:
        assert token not in blob, f"envelope leaked {token!r}: {blob}"


@pytest.mark.parametrize("raw_timezone", [None, "", "   ", "GMT", "EST", "CET", "UTC+2", "A" * 65])
def test_envelope_timezone_guard_rejects_non_contract_values(
    raw_timezone: str | None,
):
    assert envelope_timezone(raw_timezone) is None


@pytest.mark.asyncio
async def test_display_name_falls_back_to_email_local_part(async_client: AsyncClient):
    user, headers = await make_user_headers(role=Role.USER, full_name="")

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    envelope = response.json()
    _assert_schema_valid(envelope)
    assert envelope["fullName"] == ""
    assert envelope["displayName"] == user.email.split("@", 1)[0][:160]


@pytest.mark.asyncio
async def test_display_name_truncates_the_full_name_to_160(async_client: AsyncClient):
    long_name = "N" * 200
    _user, headers = await make_user_headers(role=Role.USER, full_name=long_name)

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    envelope = response.json()
    _assert_schema_valid(envelope)
    assert envelope["fullName"] == long_name
    assert envelope["displayName"] == "N" * 160


@pytest.mark.asyncio
async def test_details_carries_tenant_and_role_only(async_client: AsyncClient):
    user, headers = await make_user_headers(role=Role.MANAGER, full_name="Detail Owner")

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    envelope = response.json()
    _assert_schema_valid(envelope)

    details = envelope["details"]
    assert set(details) == {"schemaVersion", "product", "tenantId", "role"}
    assert details["tenantId"] == str(user.tenant_id)
    assert details["role"] == "MANAGER"

    blob = json.dumps(envelope).lower()
    for token in FORBIDDEN_DETAIL_TOKENS:
        assert token not in blob, f"envelope leaked {token!r}: {blob}"


@pytest.mark.asyncio
async def test_no_x_profile_id_header_is_needed_or_read(async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER, full_name="Header Test")

    without_header = await async_client.get("/api/v1/me/profile", headers=headers)
    with_own_header = await async_client.get(
        "/api/v1/me/profile",
        headers={**headers, "X-Profile-Id": str(uuid4())},
    )
    with_foreign_header = await async_client.get(
        "/api/v1/me/profile",
        headers={**headers, "X-Profile-Id": str(uuid4())},
    )

    assert without_header.status_code == 200, without_header.text
    assert with_own_header.status_code == 200, with_own_header.text
    assert with_foreign_header.status_code == 200, with_foreign_header.text
    assert without_header.json() == with_own_header.json() == with_foreign_header.json()


@pytest.mark.asyncio
async def test_switched_system_admin_gets_the_home_tenant(async_client: AsyncClient):
    home_tenant = await create_tenant("Home Tenant")
    target_tenant = await create_tenant("Target Tenant")
    admin = await create_user(
        role=Role.SYSTEM_ADMIN,
        tenant_id=home_tenant,
        full_name="Switch Admin",
    )
    headers = await auth_headers(
        admin,
        extra_claims={
            "tenant_id": str(target_tenant),
            "original_tenant_id": str(home_tenant),
            "original_user_id": str(admin.id),
            "switched": True,
        },
    )

    response = await async_client.get("/api/v1/me/profile", headers=headers)

    assert response.status_code == 200, response.text
    envelope = response.json()
    _assert_schema_valid(envelope)
    assert envelope["userId"] == str(admin.id)
    assert envelope["details"]["tenantId"] == str(home_tenant)
    assert envelope["details"]["tenantId"] != str(target_tenant)
    assert envelope["details"]["role"] == "SYSTEM_ADMIN"


@pytest.mark.asyncio
async def test_get_profile_requires_a_session(async_client: AsyncClient):
    response = await async_client.get("/api/v1/me/profile")

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_profile_is_read_only(async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)

    response = await async_client.patch(
        "/api/v1/me/profile", headers=headers, json={"bio": "not allowed"}
    )

    assert response.status_code == 405
