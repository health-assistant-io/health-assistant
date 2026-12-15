"""BUG-004 regression: reminders fire at the wall clock in the user's zone.

Pre-fix, ``calculate_next_occurrence`` did
``datetime.now(UTC).replace(hour=…, minute=…)``: a 09:00 reminder fired at
09:00 UTC — 11:00 in Athens, 01:00 in California — and DST was invisible.

Post-fix contract pinned here:
1. A wall-clock time is interpreted in the resolved IANA zone and returned
   as a UTC instant.
2. Both DST transitions fire exactly once and skip no day: the
   spring-forward time (nonexistent) is shifted forward, the fall-back time
   (ambiguous) takes its first occurrence.
3. Resolution order is trigger config → user → tenant → UTC; an explicit
   valid trigger zone never consults the database.
4. An invalid IANA name is rejected at the API boundary.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError
from sqlalchemy import update

from app.core.database import AsyncSessionLocal
from app.core.timezones import valid_timezone
from app.models.enums import NotificationType, TriggerType
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.schemas.notification import TriggerCreate
from app.services.notifications.notification_manager import NotificationManager

# ---------------------------------------------------------------------------
# Wall-clock interpretation
# ---------------------------------------------------------------------------


def test_wall_clock_is_interpreted_in_the_zone():
    """09:00 in Athens is 07:00 UTC in winter, not 09:00 UTC."""
    now = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)
    result = NotificationManager.calculate_next_occurrence(
        "09:00", timezone="Europe/Athens", now=now
    )
    assert result == datetime(2026, 3, 28, 7, 0, tzinfo=UTC)


def test_missing_zone_keeps_utc_behaviour():
    now = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)
    result = NotificationManager.calculate_next_occurrence("09:00", now=now)
    assert result == datetime(2026, 3, 28, 9, 0, tzinfo=UTC)


def test_weekday_filter_uses_local_calendar():
    # 2026-03-27 is a Friday. 09:00 Monday in Athens (EEST, +3) = 06:00 UTC.
    now = datetime(2026, 3, 27, 12, 0, tzinfo=UTC)
    result = NotificationManager.calculate_next_occurrence(
        "09:00", days=["mon"], timezone="Europe/Athens", now=now
    )
    assert result == datetime(2026, 3, 30, 6, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# DST transitions — exactly one reminder, no skipped day
# ---------------------------------------------------------------------------


def _occurrences(zone: str, at_time: str, start: datetime, days: int = 3) -> list[datetime]:
    """Every reminder the scheduler would fire from ``start`` for ``days``."""
    found: list[datetime] = []
    cursor = start
    for _ in range(days * 3):
        nxt = NotificationManager.calculate_next_occurrence(at_time, timezone=zone, now=cursor)
        found.append(nxt)
        cursor = nxt + timedelta(seconds=1)
    return found


def test_athens_spring_forward_fires_once_and_shifts_forward():
    # Clocks jump 03:00 → 04:00 on 2026-03-29; 03:30 does not exist.
    start = datetime(2026, 3, 28, 20, 0, tzinfo=UTC)
    first = NotificationManager.calculate_next_occurrence(
        "03:30", timezone="Europe/Athens", now=start
    )
    # 03:30 wall clock does not exist; the reminder lands at 04:30 EEST.
    assert first == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    assert first.astimezone(ZoneInfo("Europe/Athens")).strftime("%H:%M") == "04:30"

    after = NotificationManager.calculate_next_occurrence(
        "03:30", timezone="Europe/Athens", now=first + timedelta(seconds=1)
    )
    # Next day, and exactly one occurrence on the transition date.
    assert after == datetime(2026, 3, 30, 0, 30, tzinfo=UTC)
    day_start = datetime(2026, 3, 29, tzinfo=UTC)
    on_transition_day = [
        t
        for t in _occurrences("Europe/Athens", "03:30", start)
        if day_start <= t < day_start + timedelta(days=1)
    ]
    assert on_transition_day == [first]


def test_athens_fall_back_takes_the_first_occurrence_once():
    # Clocks fall back 04:00 → 03:00 on 2026-10-25; 03:30 happens twice.
    start = datetime(2026, 10, 24, 20, 0, tzinfo=UTC)
    first = NotificationManager.calculate_next_occurrence(
        "03:30", timezone="Europe/Athens", now=start
    )
    assert first == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # EEST, fold=0

    after = NotificationManager.calculate_next_occurrence(
        "03:30", timezone="Europe/Athens", now=first + timedelta(seconds=1)
    )
    assert after == datetime(2026, 10, 26, 1, 30, tzinfo=UTC)  # EET

    day_start = datetime(2026, 10, 25, tzinfo=UTC)
    on_transition_day = [
        t
        for t in _occurrences("Europe/Athens", "03:30", start)
        if day_start <= t < day_start + timedelta(days=1)
    ]
    assert on_transition_day == [first]


def test_us_spring_forward_fires_once():
    # America/New_York: 02:00 → 03:00 on 2026-03-08; 02:30 does not exist.
    start = datetime(2026, 3, 7, 12, 0, tzinfo=UTC)
    first = NotificationManager.calculate_next_occurrence(
        "02:30", timezone="America/New_York", now=start
    )
    assert first == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)  # 03:30 EDT
    after = NotificationManager.calculate_next_occurrence(
        "02:30", timezone="America/New_York", now=first + timedelta(seconds=1)
    )
    assert after == datetime(2026, 3, 9, 6, 30, tzinfo=UTC)  # 02:30 EDT

    day_start = datetime(2026, 3, 8, tzinfo=UTC)
    on_transition_day = [
        t
        for t in _occurrences("America/New_York", "02:30", start)
        if day_start <= t < day_start + timedelta(days=1)
    ]
    assert on_transition_day == [first]


def test_us_fall_back_fires_once():
    # America/New_York: 02:00 → 01:00 on 2026-11-01; 01:30 happens twice.
    start = datetime(2026, 10, 31, 12, 0, tzinfo=UTC)
    first = NotificationManager.calculate_next_occurrence(
        "01:30", timezone="America/New_York", now=start
    )
    assert first == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)  # EDT, fold=0
    after = NotificationManager.calculate_next_occurrence(
        "01:30", timezone="America/New_York", now=first + timedelta(seconds=1)
    )
    assert after == datetime(2026, 11, 2, 6, 30, tzinfo=UTC)  # EST

    day_start = datetime(2026, 11, 1, tzinfo=UTC)
    on_transition_day = [
        t
        for t in _occurrences("America/New_York", "01:30", start)
        if day_start <= t < day_start + timedelta(days=1)
    ]
    assert on_transition_day == [first]


# ---------------------------------------------------------------------------
# Resolution chain: trigger → user → tenant → UTC
# ---------------------------------------------------------------------------


class _Scalar:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value


def _session(*values) -> AsyncMock:
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[_Scalar(v) for v in values])
    return session


@pytest.mark.asyncio
async def test_explicit_trigger_zone_overrides_the_user():
    session = _session("Europe/Athens", "America/New_York")
    zone = await NotificationManager.resolve_timezone("Asia/Tokyo", uuid4(), uuid4(), session)
    assert zone == "Asia/Tokyo"
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_zone_wins_over_tenant():
    # device zone → user → tenant; the device has none here.
    session = _session(None, "Europe/Athens", "America/New_York")
    zone = await NotificationManager.resolve_timezone(None, uuid4(), uuid4(), session)
    assert zone == "Europe/Athens"


@pytest.mark.asyncio
async def test_tenant_zone_is_the_fallback():
    session = _session(None, None, "America/New_York")
    zone = await NotificationManager.resolve_timezone(None, uuid4(), uuid4(), session)
    assert zone == "America/New_York"


@pytest.mark.asyncio
async def test_utc_is_the_last_resort():
    session = _session(None, None, None)
    zone = await NotificationManager.resolve_timezone(None, uuid4(), uuid4(), session)
    assert zone == "UTC"


@pytest.mark.asyncio
async def test_a_device_zone_wins_over_the_user():
    session = _session("Europe/Athens", "America/New_York", "UTC")
    zone = await NotificationManager.resolve_timezone(None, uuid4(), uuid4(), session)
    assert zone == "Europe/Athens"


@pytest.mark.asyncio
async def test_invalid_trigger_zone_falls_through_to_the_user():
    session = _session(None, "Europe/Athens", None)
    zone = await NotificationManager.resolve_timezone("Mars/Olympus", uuid4(), uuid4(), session)
    assert zone == "Europe/Athens"


# ---------------------------------------------------------------------------
# Boundary validation
# ---------------------------------------------------------------------------


def test_valid_timezone_canonicalises_and_rejects():
    assert valid_timezone("Europe/Athens") == "Europe/Athens"
    assert valid_timezone("UTC") == "UTC"
    assert valid_timezone("Not/AZone") is None
    assert valid_timezone("") is None
    assert valid_timezone(None) is None


def test_trigger_create_rejects_invalid_timezone():
    with pytest.raises(ValidationError):
        TriggerCreate(config={"at": "09:00"}, title="Dose", timezone="Not/AZone")


def test_trigger_create_rejects_invalid_config_timezone():
    with pytest.raises(ValidationError):
        TriggerCreate(config={"at": "09:00", "timezone": "Not/AZone"}, title="Dose")


def test_trigger_create_accepts_an_iana_zone():
    payload = TriggerCreate(config={"at": "09:00"}, title="Dose", timezone="Europe/Athens")
    assert payload.timezone == "Europe/Athens"


# ---------------------------------------------------------------------------
# Creation stores the resolved zone in the trigger config (real DB)
# ---------------------------------------------------------------------------


async def _make_tenant(timezone: str | None = None) -> TenantModel:
    slug = f"tz-{uuid4().hex[:8]}"
    tenant = TenantModel(name=slug, slug=slug, timezone=timezone)
    async with AsyncSessionLocal() as session:
        session.add(tenant)
        await session.commit()
        await session.refresh(tenant)
    return tenant


async def _make_user(tenant_id, timezone: str | None = None) -> UserModel:
    user = UserModel(
        email=f"tz-{uuid4().hex[:8]}@test.io",
        tenant_id=tenant_id,
        timezone=timezone,
    )
    async with AsyncSessionLocal() as session:
        session.add(user)
        await session.commit()
        await session.refresh(user)
    return user


async def _make_patient(tenant_id, user_id) -> Patient:
    patient = Patient(
        tenant_id=tenant_id,
        user_id=user_id,
        name=[{"text": "TZ Patient"}],
        gender="UNKNOWN",
    )
    async with AsyncSessionLocal() as session:
        session.add(patient)
        await session.commit()
        await session.refresh(patient)
    return patient


@pytest.mark.asyncio
async def test_create_trigger_does_not_pin_the_resolved_user_zone():
    tenant = await _make_tenant(timezone="America/New_York")
    user = await _make_user(tenant.id, timezone="Europe/Athens")
    patient = await _make_patient(tenant.id, user.id)

    trigger = await NotificationManager.create_trigger(
        patient_id=patient.id,
        notification_type=NotificationType.MEDICATION_REMINDER,
        trigger_type=TriggerType.RECURRING,
        config={"at": "09:00", "days": ["mon"]},
        title="Dose",
        tenant_id=tenant.id,
    )
    assert trigger is not None
    assert "timezone" not in trigger.config
    assert trigger.next_trigger is not None
    assert trigger.next_trigger.astimezone(ZoneInfo("Europe/Athens")).strftime("%H:%M") == "09:00"


@pytest.mark.asyncio
async def test_create_trigger_explicit_zone_overrides_the_user():
    tenant = await _make_tenant()
    user = await _make_user(tenant.id, timezone="Europe/Athens")
    patient = await _make_patient(tenant.id, user.id)

    trigger = await NotificationManager.create_trigger(
        patient_id=patient.id,
        notification_type=NotificationType.MEDICATION_REMINDER,
        trigger_type=TriggerType.RECURRING,
        config={"at": "09:00"},
        title="Dose",
        tenant_id=tenant.id,
        timezone="Asia/Tokyo",
    )
    assert trigger is not None
    assert trigger.config["timezone"] == "Asia/Tokyo"
    assert trigger.next_trigger is not None
    assert trigger.next_trigger.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M") == "09:00"


@pytest.mark.asyncio
async def test_create_trigger_falls_back_to_the_tenant_zone():
    tenant = await _make_tenant(timezone="America/New_York")
    user = await _make_user(tenant.id, timezone=None)
    patient = await _make_patient(tenant.id, user.id)

    trigger = await NotificationManager.create_trigger(
        patient_id=patient.id,
        notification_type=NotificationType.MEDICATION_REMINDER,
        trigger_type=TriggerType.RECURRING,
        config={"at": "09:00"},
        title="Dose",
        tenant_id=tenant.id,
    )
    assert trigger is not None
    assert "timezone" not in trigger.config
    assert trigger.next_trigger is not None
    assert (
        trigger.next_trigger.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M") == "09:00"
    )
    async with AsyncSessionLocal() as session:
        fire_zone = await NotificationManager.resolve_timezone(
            trigger.config.get("timezone"), patient.id, tenant.id, session
        )
    assert fire_zone == "America/New_York"


@pytest.mark.asyncio
async def test_create_trigger_without_any_zone_uses_utc():
    tenant = await _make_tenant()
    user = await _make_user(tenant.id, timezone=None)
    patient = await _make_patient(tenant.id, user.id)

    trigger = await NotificationManager.create_trigger(
        patient_id=patient.id,
        notification_type=NotificationType.MEDICATION_REMINDER,
        trigger_type=TriggerType.RECURRING,
        config={"at": "09:00"},
        title="Dose",
        tenant_id=tenant.id,
    )
    assert trigger is not None
    assert "timezone" not in trigger.config
    assert trigger.next_trigger is not None
    assert trigger.next_trigger.astimezone(ZoneInfo("UTC")).strftime("%H:%M") == "09:00"


@pytest.mark.asyncio
async def test_non_explicit_trigger_follows_a_later_user_timezone_change():
    """A trigger without an explicit zone resolves at fire time, not creation."""
    tenant = await _make_tenant(timezone="America/New_York")
    user = await _make_user(tenant.id, timezone="Europe/Athens")
    patient = await _make_patient(tenant.id, user.id)

    trigger = await NotificationManager.create_trigger(
        patient_id=patient.id,
        notification_type=NotificationType.MEDICATION_REMINDER,
        trigger_type=TriggerType.RECURRING,
        config={"at": "09:00"},
        title="Dose",
        tenant_id=tenant.id,
    )
    assert trigger is not None
    assert "timezone" not in trigger.config

    async with AsyncSessionLocal() as session:
        await session.execute(
            update(UserModel).where(UserModel.id == user.id).values(timezone="Asia/Tokyo")
        )
        await session.commit()

    async with AsyncSessionLocal() as session:
        fire_zone = await NotificationManager.resolve_timezone(
            trigger.config.get("timezone"), patient.id, tenant.id, session
        )
    assert fire_zone == "Asia/Tokyo"

    reference = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
    moved = NotificationManager.calculate_next_occurrence(
        "09:00", timezone=fire_zone, now=reference
    )
    old_zone = NotificationManager.calculate_next_occurrence(
        "09:00", timezone="Europe/Athens", now=reference
    )
    assert moved != old_zone
    assert moved.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M") == "09:00"


@pytest.mark.asyncio
async def test_recreated_trigger_does_not_materialise_the_zone():
    """The delete+create update path (medication sync) keeps the trigger unpinned."""
    tenant = await _make_tenant()
    user = await _make_user(tenant.id, timezone="Europe/Athens")
    patient = await _make_patient(tenant.id, user.id)
    reference_id = uuid4()
    kwargs = {
        "patient_id": patient.id,
        "notification_type": NotificationType.MEDICATION_REMINDER,
        "trigger_type": TriggerType.RECURRING,
        "config": {"at": "09:00"},
        "title": "Dose",
        "tenant_id": tenant.id,
        "reference_id": reference_id,
    }
    first = await NotificationManager.create_trigger(**kwargs)
    assert first is not None
    assert "timezone" not in first.config

    async with AsyncSessionLocal() as session:
        await session.execute(
            update(UserModel).where(UserModel.id == user.id).values(timezone="Asia/Tokyo")
        )
        await session.commit()
    await NotificationManager.delete_triggers_by_reference(reference_id)

    recreated = await NotificationManager.create_trigger(**kwargs)
    assert recreated is not None
    assert "timezone" not in recreated.config
    assert recreated.next_trigger is not None
    assert recreated.next_trigger.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%H:%M") == "09:00"


# ---------------------------------------------------------------------------
# Account API: read/update the user's zone
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_timezone_endpoint_sets_reads_and_clears(async_client):
    from tests._auth_helpers import auth_headers, create_user

    user = await create_user()
    headers = await auth_headers(user)

    response = await async_client.patch(
        "/api/v1/me/timezone", json={"timezone": "Europe/Athens"}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["timezone"] == "Europe/Athens"

    me = await async_client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["timezone"] == "Europe/Athens"

    cleared = await async_client.patch(
        "/api/v1/me/timezone", json={"timezone": None}, headers=headers
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["timezone"] is None


@pytest.mark.asyncio
async def test_me_timezone_endpoint_rejects_invalid_zone(async_client):
    from tests._auth_helpers import auth_headers, create_user

    user = await create_user()
    headers = await auth_headers(user)
    response = await async_client.patch(
        "/api/v1/me/timezone", json={"timezone": "Not/AZone"}, headers=headers
    )
    assert response.status_code == 422
