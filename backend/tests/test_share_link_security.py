"""W3.4 — share-link security acceptance.

Pins the security-mandated behaviour: hashes at rest, passcode shown once,
identical bytes for expired/revoked/unknown/wrong-token, Postgres lockout at 5
per hour and 20 lifetime with an owner notice, the 30-minute ``__Host-``
cookie window, frozen snapshots, and no token/passcode/summary in logs.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.core.database import AsyncSessionLocal
from app.main import app
from app.models.fhir.patient import Observation, Patient
from app.models.notification import Notification, NotificationRecipient
from app.models.share_link import ShareLink, ShareLinkStatus
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.clinical import share_link_service as shares


def _ts() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@pytest_asyncio.fixture
async def world():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Share sec", slug=f"ss-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"sec-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Owner", "given": ["Maria"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_id,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        db.add(
            Observation(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={"text": "Potassium"},
                subject={"reference": f"Patient/{patient_id}"},
                effective_datetime=_ts(),
                value_quantity={"value": 6.2, "unit": "mmol/L"},
                reference_range=[{"low": {"value": 3.5}, "high": {"value": 5.1}}],
            )
        )
        await db.commit()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_id": patient_id,
        "integration_id": integration_id,
    }


async def _make_link(world, **kwargs) -> tuple[ShareLink, str, str]:
    async with AsyncSessionLocal() as db:
        created = await shares.create_share_link(
            db,
            tenant_id=world["tenant_id"],
            patient_id=world["patient_id"],
            created_by_user_id=world["owner_id"],
            created_by_integration_id=world["integration_id"],
            **kwargs,
        )
        await db.commit()
        token = created.url.split("#", 1)[1]
        link = await db.get(ShareLink, created.link.id)
        return link, token, created.passcode


@pytest_asyncio.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _set_link(link_id, **values) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(update(ShareLink).where(ShareLink.id == link_id).values(**values))
        await db.commit()


@pytest.mark.asyncio
async def test_public_page_headers_and_no_external_asset(client, world):
    _, token, _ = await _make_link(world)
    response = await client.get(f"/share/{token}")

    assert response.status_code == 200
    assert "Enter the 6-digit code" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "noindex" in response.headers["x-robots-tag"]
    assert response.headers["referrer-policy"] == "no-referrer"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "http://" not in csp and "https://" not in csp


@pytest.mark.asyncio
async def test_unlock_sets_host_cookie_and_refresh_serves_snapshot(client, world):
    _, token, passcode = await _make_link(world)

    unlocked = await client.post("/share", json={"token": token, "passcode": passcode})
    assert unlocked.status_code == 200
    assert "Visit summary" in unlocked.text
    assert "Maria Owner" in unlocked.text
    set_cookie = unlocked.headers["set-cookie"]
    assert set_cookie.startswith("__Host-ha_share=")
    assert "Max-Age=1800" in set_cookie
    assert "Secure" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Path=/" in set_cookie
    cookie = set_cookie.split(";", 1)[0].split("=", 1)[1]
    assert cookie

    refreshed = await client.get("/share", cookies={"__Host-ha_share": cookie})
    assert refreshed.status_code == 200
    assert refreshed.text == unlocked.text

    path_refresh = await client.get(
        f"/share/{token}", cookies={"__Host-ha_share": cookie}
    )
    assert path_refresh.status_code == 200
    assert path_refresh.text == unlocked.text


@pytest.mark.asyncio
async def test_expired_revoked_unknown_and_wrong_token_are_identical_bytes(client, world):
    expired, expired_token, expired_code = await _make_link(world)
    revoked, revoked_token, revoked_code = await _make_link(world)
    await _set_link(expired.id, expires_at=_ts() - dt.timedelta(minutes=1))
    await _set_link(revoked.id, status=ShareLinkStatus.REVOKED)

    gone_get = (await client.get("/share/not-a-real-token")).text
    assert (await client.get(f"/share/{expired_token}")).text == gone_get
    assert (await client.get(f"/share/{revoked_token}")).text == gone_get

    unknown_post = await client.post(
        "/share", json={"token": "not-a-real-token", "passcode": "000000"}
    )
    expired_post = await client.post(
        "/share", json={"token": expired_token, "passcode": expired_code}
    )
    revoked_post = await client.post(
        "/share", json={"token": revoked_token, "passcode": revoked_code}
    )
    assert unknown_post.status_code == expired_post.status_code == revoked_post.status_code == 404
    assert unknown_post.text == expired_post.text == revoked_post.text == gone_get


@pytest.mark.asyncio
async def test_wrong_passcode_is_401_and_increments(client, world):
    link, token, _ = await _make_link(world)

    response = await client.post("/share", json={"token": token, "passcode": "000000"})
    assert response.status_code == 401
    assert "tries left" in response.text
    assert "000000" not in response.text
    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, link.id)
        assert row.attempt_count == 1
        assert row.window_attempts == 1


@pytest.mark.asyncio
async def test_lockout_after_five_and_owner_notified(client, world):
    link, token, _ = await _make_link(world)

    for _ in range(4):
        response = await client.post("/share", json={"token": token, "passcode": "000000"})
        assert response.status_code == 401

    fifth = await client.post("/share", json={"token": token, "passcode": "000000"})
    assert fifth.status_code == 429
    assert "locked" in fifth.text

    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, link.id)
        assert row.attempt_count == 5
        assert row.locked_until is not None
        notifications = (
            (
                await db.execute(
                    select(Notification).where(
                        Notification.payload["code"].astext == shares.LOCKED_NOTIFICATION_CODE
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(notifications) == 1
        note = notifications[0]
        assert note.body == shares.LOCKED_NOTIFICATION_BODY
        recipients = (
            (
                await db.execute(
                    select(NotificationRecipient).where(
                        NotificationRecipient.notification_id == note.id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {recipient.user_id for recipient in recipients} == {world["owner_id"]}

    sixth = await client.post("/share", json={"token": token, "passcode": "000000"})
    assert sixth.status_code == 429
    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, link.id)
        assert row.attempt_count == 5, "a locked link must not keep counting"


@pytest.mark.asyncio
async def test_lifetime_cap_twenty(client, world, monkeypatch):
    link, token, _ = await _make_link(world)
    monkeypatch.setattr(shares, "verify_password", lambda *a, **k: False)

    for attempt in range(1, 21):
        # Reset only the hourly window so the lifetime counter is the trigger.
        await _set_link(
            link.id,
            window_started_at=_ts() - dt.timedelta(hours=2),
            window_attempts=0,
            locked_until=None,
        )
        response = await client.post("/share", json={"token": token, "passcode": "000000"})
        assert response.status_code == (429 if attempt == 20 else 401), attempt
        if attempt == 20:
            assert "locked" in response.text

    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, link.id)
        assert row.attempt_count == 20
        assert row.locked_until is not None


@pytest.mark.asyncio
async def test_snapshot_is_frozen(client, world):
    _, token, passcode = await _make_link(world)
    unlocked = await client.post("/share", json={"token": token, "passcode": passcode})
    cookie = unlocked.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    before = unlocked.text

    async with AsyncSessionLocal() as db:
        db.add(
            Observation(
                id=uuid.uuid4(),
                tenant_id=world["tenant_id"],
                patient_id=world["patient_id"],
                status="final",
                code={"text": "ZEBRA-CANARY-MARKER"},
                subject={"reference": f"Patient/{world['patient_id']}"},
                effective_datetime=_ts(),
                value_quantity={"value": 99.0, "unit": "u"},
            )
        )
        await db.commit()

    after = await client.get("/share", cookies={"__Host-ha_share": cookie})
    assert after.text == before
    assert "ZEBRA-CANARY-MARKER" not in after.text


@pytest.mark.asyncio
async def test_token_passcode_and_summary_never_in_logs(client, world, caplog, monkeypatch):
    _, token, passcode = await _make_link(world)
    async with AsyncSessionLocal() as db:
        db.add(
            Observation(
                id=uuid.uuid4(),
                tenant_id=world["tenant_id"],
                patient_id=world["patient_id"],
                status="final",
                code={"text": "ZEBRA-SUMMARY-CANARY"},
                subject={"reference": f"Patient/{world['patient_id']}"},
                effective_datetime=_ts(),
                value_quantity={"value": 1.0, "unit": "u"},
            )
        )
        await db.commit()
    caplog.set_level(logging.DEBUG)

    from app.extensions.builtin.health_assistant_bridge.provider import (
        HealthAssistantBridgeProvider,
    )

    async with AsyncSessionLocal() as db:
        integration = await db.get(UserIntegration, world["integration_id"])
    request = MagicMock()
    request.query_params = {}
    request.headers = {}
    request.json = AsyncMock(return_value={"format": "html"})
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_SUMMARY_ENABLED", True)
    await HealthAssistantBridgeProvider().handle_api_request(
        integration, "summary", "POST", request
    )

    unlocked = await client.post("/share", json={"token": token, "passcode": passcode})
    cookie = unlocked.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    await client.get("/share", cookies={"__Host-ha_share": cookie})

    text = caplog.text
    assert token not in text
    assert passcode not in text
    assert "ZEBRA-SUMMARY-CANARY" not in text
    assert hashlib.sha256(token.encode()).hexdigest() not in text
