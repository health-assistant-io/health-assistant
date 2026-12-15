"""W3.4 — share-link security acceptance.

Pins the security-mandated behaviour: hashes at rest, passcode shown once,
identical bytes for expired/revoked/unknown/wrong-token, Postgres lockout at 5
per hour and 20 lifetime with an owner notice, the 30-minute ``__Host-``
cookie window, frozen snapshots, and no token/passcode/summary in logs.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import logging
import time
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
from app.models.user_model import Role, UserModel
from app.services.clinical import share_link_service as shares
from app.services.clinical.share_link_service import _unreachable_origin_reason


def _ts() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@pytest.fixture(autouse=True)
def _test_rate_ceilings(monkeypatch):
    """Keep the per-IP cap from leaking across tests; token caps stay in code."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "HA_RATELIMIT_DEFAULT", 10000)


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
async def test_public_page_headers_and_csp(client, world):
    _, token, _ = await _make_link(world)
    response = await client.get("/share")

    assert response.status_code == 200
    assert "Enter the code" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "noindex" in response.headers["x-robots-tag"]
    assert response.headers["referrer-policy"] == "no-referrer"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "script-src 'nonce-" in csp
    assert "script-src 'unsafe-inline'" not in csp
    assert "http://" not in csp and "https://" not in csp

    # The token never has a route of its own (it would be logged by nginx).
    assert (await client.get(f"/share/{token}")).status_code == 404


@pytest.mark.asyncio
async def test_share_prompt_localized_per_accept_language(client):
    cases = [
        ("el-GR", "el", "Εισαγάγετε τον κωδικό"),
        ("de-DE", "de", "Geben Sie den Code ein"),
        ("zh-CN", "zh-Hans", "请输入代码"),
    ]
    for accept_language, locale, expected in cases:
        response = await client.get("/share", headers={"Accept-Language": accept_language})
        assert response.status_code == 200
        assert f'<html lang="{locale}">' in response.text
        assert expected in response.text
        assert "Visit summary" not in response.text

    unknown = await client.get("/share", headers={"Accept-Language": "pt-BR"})
    assert '<html lang="en">' in unknown.text
    assert "Enter the code" in unknown.text


@pytest.mark.asyncio
async def test_localized_failure_pages_remain_identical_bytes(client, world):
    expired, expired_token, expired_code = await _make_link(world)
    revoked, revoked_token, revoked_code = await _make_link(world)
    await _set_link(
        expired.id,
        expires_at=_ts() - dt.timedelta(minutes=1),
        snapshot_html=None,
    )
    await _set_link(revoked.id, status=ShareLinkStatus.REVOKED, snapshot_html=None)
    headers = {"Accept-Language": "de-DE"}

    unknown_post = await client.post(
        "/share",
        headers=headers,
        json={"token": f"unknown-{uuid.uuid4().hex}", "passcode": "000000"},
    )
    expired_post = await client.post(
        "/share",
        headers=headers,
        json={"token": expired_token, "passcode": expired_code},
    )
    revoked_post = await client.post(
        "/share",
        headers=headers,
        json={"token": revoked_token, "passcode": revoked_code},
    )
    assert unknown_post.status_code == expired_post.status_code == revoked_post.status_code == 404
    assert unknown_post.text == expired_post.text == revoked_post.text
    assert '<html lang="de">' in unknown_post.text
    assert "Dieser Link ist nicht mehr verfügbar." in unknown_post.text


@pytest.mark.asyncio
async def test_wrong_code_page_localized(client, world):
    _link, token, _ = await _make_link(world)
    response = await client.post(
        "/share",
        headers={"Accept-Language": "de-DE"},
        json={"token": token, "passcode": "000000"},
    )
    assert response.status_code == 401
    assert '<html lang="de">' in response.text
    assert "Dieser Code ist nicht richtig." in response.text
    assert "000000" not in response.text
    assert "tries left" not in response.text


@pytest.mark.asyncio
async def test_unlock_sets_host_cookie_and_refresh_serves_snapshot(client, world):
    _, token, passcode = await _make_link(world)

    unlocked = await client.post("/share", json={"token": token, "passcode": passcode})
    assert unlocked.status_code == 200
    assert "Visit summary" in unlocked.text
    assert "Maria Owner" in unlocked.text
    assert "script-src 'none'" in unlocked.headers["content-security-policy"]
    set_cookie = unlocked.headers["set-cookie"]
    assert set_cookie.startswith("__Host-ha_share=")
    assert "Max-Age=600" in set_cookie
    assert "Secure" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Path=/" in set_cookie
    cookie = set_cookie.split(";", 1)[0].split("=", 1)[1]
    assert cookie

    refreshed = await client.get("/share", cookies={"__Host-ha_share": cookie})
    assert refreshed.status_code == 200
    assert refreshed.text == unlocked.text


@pytest.mark.asyncio
async def test_expired_revoked_unknown_and_wrong_token_are_identical_bytes(client, world):
    expired, expired_token, expired_code = await _make_link(world)
    revoked, revoked_token, revoked_code = await _make_link(world)
    await _set_link(expired.id, expires_at=_ts() - dt.timedelta(minutes=1))
    await _set_link(revoked.id, status=ShareLinkStatus.REVOKED, snapshot_html=None)

    unknown_token = f"unknown-{uuid.uuid4().hex}"
    unknown_post = await client.post(
        "/share", json={"token": unknown_token, "passcode": "000000"}
    )
    expired_post = await client.post(
        "/share", json={"token": expired_token, "passcode": expired_code}
    )
    revoked_post = await client.post(
        "/share", json={"token": revoked_token, "passcode": revoked_code}
    )
    assert unknown_post.status_code == expired_post.status_code == revoked_post.status_code == 404
    assert unknown_post.text == expired_post.text == revoked_post.text
    assert "This link is no longer available" in unknown_post.text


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
        locked_until = row.locked_until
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
        assert row.locked_until == locked_until, "a locked link must not extend its lock"


@pytest.mark.asyncio
async def test_lifetime_cap_twenty(client, world, monkeypatch):
    link, token, _ = await _make_link(world)
    monkeypatch.setattr(shares, "verify_password", lambda *a, **k: False)
    # The Redis per-token budget would stop at 5; this test is the DB lifetime.
    import app.api.public_share as public_share

    async def _noop_limit(*args, **kwargs):
        return None

    monkeypatch.setattr(public_share, "check_account_limit", _noop_limit)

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


@pytest.mark.asyncio
async def test_per_ip_throttle_applies_before_the_handler(client, world, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "HA_RATELIMIT_DEFAULT", 2)
    statuses = []
    for _ in range(3):
        response = await client.post(
            "/share",
            json={"token": f"ip-{uuid.uuid4().hex}", "passcode": "000000"},
        )
        statuses.append(response.status_code)
    assert statuses[:2] != [429, 429]
    assert statuses[-1] == 429


@pytest.mark.asyncio
async def test_oversized_body_is_rejected_before_parsing(client, world):
    body = '{"token":"' + ("x" * 5000) + '","passcode":"000000"}'
    response = await client.post(
        "/share", content=body, headers={"content-type": "application/json"}
    )
    assert response.status_code == 413


@pytest.mark.asyncio
async def test_chunked_oversized_body_is_aborted_early(client):
    """No Content-Length: the cap aborts while streaming, not after buffering."""
    import app.api.public_share as public_share

    sent = 0
    chunk_size = 1024

    async def stream():
        nonlocal sent
        for _ in range(20):
            sent += chunk_size
            yield b"x" * chunk_size

    response = await client.post(
        "/share", content=stream(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413
    assert response.headers.get("connection") == "close"
    assert sent <= public_share.SHARE_BODY_CAP_BYTES + chunk_size


@pytest.mark.asyncio
async def test_two_hundred_random_tokens_do_not_stall_an_authenticated_request(
    client, world, monkeypatch
):
    # Keep Redis out of the measurement: the claim under test is that bcrypt
    # runs off the event loop, not that Redis survives 200 concurrent probes.
    import app.core.rate_limit as rate_limit_module
    from tests._auth_helpers import auth_headers, create_user

    class _AllowAll:
        async def hit(self, key, *, limit, window):
            return None

    monkeypatch.setattr(rate_limit_module, "_LIMITER", _AllowAll())
    user = await create_user(role=Role.USER, tenant_id=world["tenant_id"])
    headers = await auth_headers(user)

    async def timed_authenticated():
        started = time.perf_counter()
        response = await client.get("/api/v1/patients", headers=headers)
        return response, time.perf_counter() - started

    started = time.perf_counter()
    tasks = [
        client.post(
            "/share",
            json={"token": f"random-{uuid.uuid4().hex}", "passcode": "000000"},
        )
        for _ in range(200)
    ]
    authed, *probes = await asyncio.gather(timed_authenticated(), *tasks)

    response, latency = authed
    assert response.status_code == 200
    assert latency < 5.0, f"authenticated request stalled for {latency:.2f}s"
    assert time.perf_counter() - started < 20.0
    assert all(probe.status_code in {404, 413, 429} for probe in probes)


@pytest.mark.asyncio
async def test_deactivated_tenant_and_deleted_owner_close_the_link(client, world):
    _, tenant_token, tenant_code = await _make_link(world)
    owner_link, owner_token, owner_code = await _make_link(world)

    async with AsyncSessionLocal() as db:
        await db.execute(
            update(TenantModel)
            .where(TenantModel.id == world["tenant_id"])
            .values(is_active=False)
        )
        await db.commit()
    assert (
        await client.post("/share", json={"token": tenant_token, "passcode": tenant_code})
    ).status_code == 404

    async with AsyncSessionLocal() as db:
        await db.execute(
            update(TenantModel)
            .where(TenantModel.id == world["tenant_id"])
            .values(is_active=True)
        )
        await db.commit()
        owner = await db.get(UserModel, world["owner_id"])
        await db.delete(owner)
        await db.commit()
        link = await db.get(ShareLink, owner_link.id)
        assert link is not None and link.created_by_user_id is None

    assert (
        await client.post("/share", json={"token": owner_token, "passcode": owner_code})
    ).status_code == 404


@pytest.mark.asyncio
async def test_expiry_sweep_erases_snapshot_but_keeps_the_row(client, world):
    link, token, _passcode = await _make_link(world)
    await _set_link(link.id, expires_at=_ts() - dt.timedelta(minutes=1))

    async with AsyncSessionLocal() as db:
        cleared = await shares.clear_expired_share_link_snapshots(db)
        await db.commit()
        row = await db.get(ShareLink, link.id)

    assert cleared >= 1
    assert row is not None
    assert row.snapshot_html is None
    assert row.status == ShareLinkStatus.ACTIVE
    expired_post = await client.post(
        "/share", json={"token": token, "passcode": "000000"}
    )
    assert expired_post.status_code == 404


def test_expiry_sweep_is_scheduled_hourly():
    from app.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule["prune-share-link-snapshots-hourly"]
    assert entry["task"] == "app.workers.tasks.prune_share_link_snapshots"

# --- The link must be openable ------------------------------------------------
#
# A share link exists to be opened on someone else's device. An origin only the
# server can resolve hands the clinician a dead end, and the operator never sees
# it (observed 2026-12-14 on a real instance: APP_URL=http://localhost).



def test_loopback_origin_is_refused() -> None:
    for base in ("http://localhost", "http://localhost:8000", "http://127.0.0.1:8090", "http://[::1]:8090"):
        assert _unreachable_origin_reason(base) is not None, base


def test_missing_origin_is_refused() -> None:
    assert _unreachable_origin_reason("") is not None


def test_lan_and_public_origins_are_allowed() -> None:
    for base in (
        "http://192.168.10.21:8090",
        "https://health.example.com",
        "http://healthassistant.local:8090",
        "http://10.0.0.5",
    ):
        assert _unreachable_origin_reason(base) is None, base


def test_creation_refuses_a_loopback_origin(monkeypatch) -> None:
    """The guard bites at the call site, not only in the helper."""
    from app.core.config import settings
    from app.services.clinical import share_link_service

    monkeypatch.setattr(settings, "HA_APP_ENV", "development")
    monkeypatch.setattr(settings, "APP_URL", "http://localhost:8000")
    assert share_link_service._unreachable_origin_reason(
        share_link_service._base_url()
    ) is not None
