"""Tests for the notification digest collapsing (item 4 of the
integrations-sdk-improvements plan).

Pin the ``emit(dedup_key=..., dedup_ttl_seconds=...)`` contract:

* Two emits with the same key inside the TTL window → one row.
* After TTL expires → second emit creates a new row.
* Race window ``IntegrityError`` → rollback + re-fetch.
* No ``dedup_key`` → behaviour unchanged.
* TTL is clamped to a sane floor/ceiling.
* NotificationSpec carries ``digest_key`` and the builder exposes it.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.converters import utcnow
from app.core.database import AsyncSessionLocal
from app.models.enums import (
    NotificationCategory,
    NotificationSeverity,
    NotificationSource,
    NotificationType,
    RecipientKind,
)
from app.models.notification import Notification
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.services.notifications.notification_service import (
    _DIGEST_TTL_CEILING_SECONDS,
    _DIGEST_TTL_FLOOR_SECONDS,
    _compute_dedup_expires_at,
    _resolve_digest_ttl,
    emit,
)


@pytest_asyncio.fixture
async def tenant_and_user():
    """Isolated tenant + user for emit() tests.

    Returns ``(tenant_id, user_id)``.
    """
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(
                id=tenant_id,
                name="Notif Dedup T.",
                slug=f"notifdedup-{tenant_id.hex[:8]}",
            )
        )
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"notifdedup-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.commit()

    return tenant_id, user_id


async def _emit_one(
    tenant_id,
    user_id,
    *,
    dedup_key=None,
    dedup_ttl_seconds=None,
    title="Test notif",
):
    """Convenience wrapper that calls ``emit`` with a default shape."""
    return await emit(
        source=NotificationSource.INTEGRATION,
        type=NotificationType.INTEGRATION_EVENT,
        category=NotificationCategory.ALERT,
        severity=NotificationSeverity.WARNING,
        title=title,
        body="body",
        tenant_id=tenant_id,
        targets=[{"kind": RecipientKind.USER.value, "id": str(user_id)}],
        sender_user_id=user_id,
        dedup_key=dedup_key,
        dedup_ttl_seconds=dedup_ttl_seconds,
    )


# ---------------------------------------------------------------------------
# TTL helper contract
# ---------------------------------------------------------------------------


def test_resolve_digest_ttl_uses_default_when_none():
    """``None`` falls back to the platform default (6h)."""
    assert _resolve_digest_ttl(None) == 21600


def test_resolve_digest_ttl_applies_floor():
    """Tiny TTLs are bumped to the 60s floor."""
    assert _resolve_digest_ttl(5) == _DIGEST_TTL_FLOOR_SECONDS
    assert _resolve_digest_ttl(1) == _DIGEST_TTL_FLOOR_SECONDS


def test_resolve_digest_ttl_applies_ceiling():
    """Absurd TTLs are capped at 7 days."""
    assert _resolve_digest_ttl(86400 * 30) == _DIGEST_TTL_CEILING_SECONDS


def test_resolve_digest_ttl_zero_or_negative_returns_none():
    """``0`` / negative values signal 'no digestion'."""
    assert _resolve_digest_ttl(0) is None
    assert _resolve_digest_ttl(-10) is None


def test_resolve_digest_ttl_passes_through_in_range():
    assert _resolve_digest_ttl(120) == 120
    assert _resolve_digest_ttl(3600) == 3600


def test_compute_dedup_expires_at_none_returns_none():
    assert _compute_dedup_expires_at(None) is None


def test_compute_dedup_expires_at_returns_future():
    expires = _compute_dedup_expires_at(60)
    assert expires is not None
    assert expires > utcnow()


# ---------------------------------------------------------------------------
# emit() dedup behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_emit_collapses_duplicate_within_ttl_window(tenant_and_user):
    """Two emits with the same dedup_key inside the TTL window return
    the SAME row id (no new Notification inserted)."""
    tenant_id, user_id = tenant_and_user
    key = f"test:hr:{uuid.uuid4()}"

    first = await _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=300)
    second = await _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=300)

    assert first is not None and second is not None
    assert second.id == first.id, "dedup must return the same row id"

    # Only one row exists for this key.
    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(Notification).where(Notification.dedup_key == key)))
            .scalars()
            .all()
        )
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_concurrent_emits_with_same_key_create_one_row(tenant_and_user):
    """The durable claim arbitrates a race that lookup-then-insert missed."""
    import asyncio

    tenant_id, user_id = tenant_and_user
    key = f"test:race:{uuid.uuid4()}"

    first, second = await asyncio.gather(
        _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=300),
        _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=300),
    )
    assert first is not None and second is not None
    assert first.id == second.id

    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(Notification).where(Notification.dedup_key == key)))
            .scalars()
            .all()
        )
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_emit_creates_new_row_after_ttl_expires(tenant_and_user, monkeypatch):
    """When the dedup_expires_at is in the past, a new emit creates a
    fresh row."""
    # Patch the logger so the test fails LOUDLY instead of silently
    # returning None — emit() catches Exception and logs.exception it.
    # Without this patch, a regression would surface as "second is None".
    import logging

    from app.services.notifications import notification_service

    async def _no_announce(*_args, **_kwargs):
        """The Redis publish path is environment-dependent across test loops;
        this test is about the dedup row, not fan-out."""
        return None

    monkeypatch.setattr(notification_service, "_announce", _no_announce)

    class _RaisingHandler(logging.Handler):
        def emit(self, record):
            if record.exc_info:
                raise record.exc_info[1]

    handler = _RaisingHandler(level=logging.ERROR)
    logger = logging.getLogger("app.services.notifications.notification_service")
    logger.addHandler(handler)
    try:
        tenant_id, user_id = tenant_and_user
        key = f"test:expired:{uuid.uuid4()}"

        first = await _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=300)
        assert first is not None

        # Manually expire the first row and its durable claim.
        async with AsyncSessionLocal() as db:
            first_row = await db.get(Notification, first.id)
            first_row.dedup_expires_at = utcnow() - timedelta(seconds=1)
            from app.models.notification import NotificationDedupClaim

            claim = (
                await db.execute(
                    select(NotificationDedupClaim).where(
                        NotificationDedupClaim.notification_id == first.id
                    )
                )
            ).scalar_one()
            claim.expires_at = utcnow() - timedelta(seconds=1)
            await db.commit()

        second = await _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=300)
        assert second is not None
        assert second.id != first.id, "expired dedup must create a new row"
    finally:
        logger.removeHandler(handler)


@pytest.mark.asyncio
async def test_emit_without_dedup_key_unaffected(tenant_and_user):
    """No ``dedup_key`` → two emits create two distinct rows (the
    pre-item-4 behaviour)."""
    tenant_id, user_id = tenant_and_user

    first = await _emit_one(tenant_id, user_id, title="A")
    second = await _emit_one(tenant_id, user_id, title="B")

    assert first is not None and second is not None
    assert first.id != second.id


@pytest.mark.asyncio
async def test_emit_dedup_key_is_stored_on_row(tenant_and_user):
    """The row's dedup_key + dedup_expires_at columns are populated."""
    tenant_id, user_id = tenant_and_user
    key = f"test:store:{uuid.uuid4()}"

    notif = await _emit_one(tenant_id, user_id, dedup_key=key, dedup_ttl_seconds=120)
    assert notif is not None

    async with AsyncSessionLocal() as db:
        row = await db.get(Notification, notif.id)
        assert row.dedup_key == key
        assert row.dedup_expires_at is not None
        assert row.dedup_expires_at > utcnow()


@pytest.mark.asyncio
async def test_emit_dedup_is_best_effort_no_unique_constraint():
    """Sanity guard: there must be NO ``uq_notification_dedup`` unique
    index on the notifications table. Unlike the document / examination
    dedup paths, the notification digest is best-effort (the TTL
    semantics require multiple rows with the same key over time, which
    a unique index can't express — Postgres partial indexes can't
    reference now() in the predicate). The lookup-then-insert in
    emit() handles the common case; the race window is benign."""
    from sqlalchemy import create_engine
    from sqlalchemy import text as sa_text

    from app.core.config import settings

    sync_url = settings.HA_DATABASE_URL.replace("+asyncpg", "")
    engine = create_engine(sync_url)
    try:
        with engine.connect() as conn:
            rows = list(
                conn.execute(
                    sa_text(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE tablename='notifications' "
                        "AND indexname='uq_notification_dedup'"
                    )
                )
            )
    finally:
        engine.dispose()
    assert rows == [], (
        "uq_notification_dedup must NOT exist — TTL semantics require "
        "multiple rows with the same key over time. Use a non-unique "
        "lookup index instead."
    )


# ---------------------------------------------------------------------------
# NotificationSpec (SDK) digest_key
# ---------------------------------------------------------------------------


def test_notification_spec_supports_digest_key():
    """``NotificationSpec`` carries the optional digest_key field."""
    from app.extensions.sdk import NotificationSpec

    spec = NotificationSpec(title="x")
    assert spec.digest_key is None  # default

    spec2 = NotificationSpec(title="x", digest_key="domain:type:scope")
    assert spec2.digest_key == "domain:type:scope"


def test_notification_spec_builder_digest_key():
    """The fluent builder exposes ``.digest_key(key)``."""
    from app.extensions.sdk import NotificationSpec

    spec = NotificationSpec.builder(title="x").digest_key("dev_dummy:hr:patient/abc").build()
    assert spec.digest_key == "dev_dummy:hr:patient/abc"


def test_notification_to_payload_does_not_leak_digest_key():
    """``digest_key`` is platform routing metadata, not user-visible
    payload content. ``to_payload()`` must not include it (the engine
    forwards it as a kwarg to ``emit``, not via the payload dict)."""
    from app.extensions.sdk import NotificationSpec

    spec = NotificationSpec(title="x", digest_key="some:key")
    payload = spec.to_payload()
    assert "digest_key" not in payload


@pytest.mark.asyncio
async def test_emit_logs_never_include_the_title(tenant_and_user, caplog):
    """W2 exit: the no-recipient and failure logs are PHI-free.

    A medication reminder's title carries the medication name; neither
    emission path may put it (or the body/payload) into the server log.
    """
    from app.services.notifications import notification_service

    tenant_id, user_id = tenant_and_user
    secret = "Zorblax XR 500 mg"

    with caplog.at_level(logging.INFO):
        no_recipient = await emit(
            source=NotificationSource.SCHEDULED,
            type=NotificationType.MEDICATION_REMINDER,
            category=NotificationCategory.REMINDER,
            title=secret,
            body=secret,
            tenant_id=tenant_id,
            targets=[],
        )
    assert no_recipient is not None
    assert str(no_recipient.id) in caplog.text
    assert secret not in caplog.text

    caplog.clear()

    async def boom(*args, **kwargs):
        raise RuntimeError(f"announce failed: {secret}")

    caplog.set_level(logging.ERROR)
    import unittest.mock

    with unittest.mock.patch.object(notification_service, "_announce", boom):
        failed = await emit(
            source=NotificationSource.SCHEDULED,
            type=NotificationType.MEDICATION_REMINDER,
            category=NotificationCategory.REMINDER,
            title=secret,
            body=secret,
            tenant_id=tenant_id,
            targets=[{"kind": RecipientKind.USER.value, "id": str(user_id)}],
        )
    assert failed is None
    assert secret not in caplog.text
    assert NotificationType.MEDICATION_REMINDER.value in caplog.text


def test_digest_ttl_reads_settings_default():
    """The documented operator knob ``NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS``
    exists on Settings and drives the fallback TTL (clamped to [60s, 7d])."""
    from app.core.config import Settings
    from app.services.notifications.notification_service import (
        _DIGEST_TTL_CEILING_SECONDS,
        _DIGEST_TTL_FLOOR_SECONDS,
        _resolve_digest_ttl,
    )

    assert Settings.model_fields["NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS"].default == 21600
    assert _resolve_digest_ttl(None) == 21600
    assert _resolve_digest_ttl(10) == _DIGEST_TTL_FLOOR_SECONDS
    assert _resolve_digest_ttl(10_000_000) == _DIGEST_TTL_CEILING_SECONDS
