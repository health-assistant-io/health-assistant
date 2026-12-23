"""Server-composed notification copy localized per recipient.

Covers the producer descriptor in ``payload["i18n"]``, the catalog keys, the
per-recipient locale resolution (USER > TENANT > SYSTEM > en), the inbox and
bridge readers, the digest email, and the push-payload whitelist (the
descriptor and its params never reach the transport).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.core.i18n import SHIPPED_LOCALES, catalog, t
from app.extensions.builtin.health_assistant_bridge.provider import HealthAssistantBridgeProvider
from app.models.enums import (
    NotificationCategory,
    NotificationSeverity,
    NotificationSource,
    NotificationType,
    RecipientKind,
    RecipientStatus,
    TriggerType,
)
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Observation, Patient
from app.models.notification import (
    Notification,
    NotificationRecipient,
    NotificationTrigger,
)
from app.models.system_setting import SystemSetting
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.notifications import notification_service
from app.services.notifications.email_channel import build_weekly_digest_message
from app.services.notifications.notification_manager import NotificationManager
from app.services.notifications.notification_service import (
    render_notification,
    resolve_notification_locale,
)
from app.services.notifications.push_payload import build_push_payload
from app.services.notifications.revocation_signal import emit_access_revoked

NOTIFICATION_KEYS = (
    "notification.medication_reminder.title",
    "notification.medication_reminder.body",
    "notification.missed_dose.title",
    "notification.missed_dose.body",
    "notification.weekly_digest.title",
    "notification.weekly_digest.body",
    "notification.weekly_digest.email_subject",
    "notification.weekly_digest.email_body",
    "notification.access_revoked.title",
    "notification.access_revoked.body",
)


def _notification(
    *,
    title: str = "Time to take your Metformin",
    body: str = "Please take your scheduled dose of Metformin.",
    payload: dict | None = None,
    notification_type: NotificationType = NotificationType.MEDICATION_REMINDER,
) -> Notification:
    return Notification(
        id=uuid.uuid4(),
        source="SCHEDULED",
        type=notification_type,
        category="REMINDER",
        severity="INFO",
        title=title,
        body=body,
        payload=payload if payload is not None else {},
    )


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def test_notification_keys_exist_in_all_six_locales():
    for locale in SHIPPED_LOCALES:
        catalog_for_locale = catalog(locale)
        for key in NOTIFICATION_KEYS:
            assert key in catalog_for_locale, f"{locale}:{key}"
            assert catalog_for_locale[key].strip(), f"{locale}:{key}"


def test_medication_reminder_catalog_placeholders_match():
    for locale in SHIPPED_LOCALES:
        title = t("notification.medication_reminder.title", locale, medication="Metformin")
        body = t("notification.medication_reminder.body", locale, medication="Metformin")
        assert "Metformin" in title
        assert "Metformin" in body
        assert "{" not in title and "{" not in body


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("locale", ["el", "es", "de", "fr", "hu", "ro", "zh-Hans"])
def test_medication_reminder_renders_in_every_shipped_locale(locale):
    notif = _notification(
        payload={
            "i18n": {"key": "medication_reminder", "params": {"medication": "Metformin"}}
        }
    )
    title, body = render_notification(notif, locale)
    expected_title = t("notification.medication_reminder.title", locale, medication="Metformin")
    expected_body = t("notification.medication_reminder.body", locale, medication="Metformin")
    assert (title, body) == (expected_title, expected_body)
    assert title != notif.title
    assert "Metformin" in title and "Metformin" in body


def test_unknown_key_or_missing_descriptor_falls_back_to_stored_text():
    legacy = _notification(payload={"kind": "custom"})
    assert render_notification(legacy, "de") == (legacy.title, legacy.body)

    unknown = _notification(
        payload={"i18n": {"key": "not_in_catalog", "params": {"medication": "Metformin"}}}
    )
    assert render_notification(unknown, "de") == (unknown.title, unknown.body)


# ---------------------------------------------------------------------------
# Locale resolution precedence
# ---------------------------------------------------------------------------


async def _seed_user_with_tenant():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="I18n", slug=f"i18n-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"i18n-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.commit()
    return tenant_id, user_id


@pytest.mark.asyncio
async def test_locale_resolution_precedence_and_unknown_clamp():
    tenant_id, user_id = await _seed_user_with_tenant()
    try:
        async with AsyncSessionLocal() as db:
            assert await resolve_notification_locale(db, user_id, tenant_id) == "en"

        async with AsyncSessionLocal() as db:
            db.add(SystemSetting(key="localization.language", value="fr"))
            await db.commit()
        async with AsyncSessionLocal() as db:
            assert await resolve_notification_locale(db, user_id, tenant_id) == "fr"

        async with AsyncSessionLocal() as db:
            tenant = await db.get(TenantModel, tenant_id)
            tenant.settings = {"localization.language": "de"}
            await db.commit()
        async with AsyncSessionLocal() as db:
            assert await resolve_notification_locale(db, user_id, tenant_id) == "de"

        async with AsyncSessionLocal() as db:
            user = await db.get(UserModel, user_id)
            user.settings = {"localization.language": "el"}
            await db.commit()
        async with AsyncSessionLocal() as db:
            assert await resolve_notification_locale(db, user_id, tenant_id) == "el"

        async with AsyncSessionLocal() as db:
            user = await db.get(UserModel, user_id)
            user.settings = {"localization.language": "pt-BR"}
            await db.commit()
        async with AsyncSessionLocal() as db:
            assert await resolve_notification_locale(db, user_id, tenant_id) == "en"
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(
                delete(SystemSetting).where(SystemSetting.key == "localization.language")
            )
            await db.commit()


# ---------------------------------------------------------------------------
# Inbox readers
# ---------------------------------------------------------------------------


async def _seed_inbox_notification(
    tenant_id,
    user_id,
    *,
    patient_id=None,
    title="Time to take your Metformin",
    body="Please take your scheduled dose of Metformin.",
    payload=None,
):
    async with AsyncSessionLocal() as db:
        notif = Notification(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            patient_id=patient_id,
            source=NotificationSource.SCHEDULED,
            type=NotificationType.MEDICATION_REMINDER,
            category=NotificationCategory.REMINDER,
            severity=NotificationSeverity.INFO,
            title=title,
            body=body,
            payload=payload if payload is not None else {},
        )
        db.add(notif)
        await db.flush()
        db.add(
            NotificationRecipient(
                id=uuid.uuid4(),
                notification_id=notif.id,
                user_id=user_id,
                recipient_kind=RecipientKind.USER,
                tenant_id=tenant_id,
                status=RecipientStatus.UNREAD,
            )
        )
        await db.commit()
        return notif.id


@pytest.mark.asyncio
async def test_get_inbox_localizes_for_override_and_keeps_english_default():
    tenant_id = uuid.uuid4()
    localized_user = uuid.uuid4()
    english_user = uuid.uuid4()
    payload = {
        "i18n": {"key": "medication_reminder", "params": {"medication": "Metformin"}}
    }
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Inbox", slug=f"inb-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=localized_user,
                email=f"inb-de-{localized_user.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
                settings={"localization.language": "de"},
            )
        )
        db.add(
            UserModel(
                id=english_user,
                email=f"inb-en-{english_user.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.commit()

    await _seed_inbox_notification(tenant_id, localized_user, payload=payload)
    await _seed_inbox_notification(tenant_id, english_user, payload=payload)
    await _seed_inbox_notification(
        tenant_id, english_user, title="Stored legacy", body="Stored body", payload={}
    )

    items, total = await notification_service.get_inbox(localized_user, tenant_id)
    assert total == 1
    assert items[0]["notification"]["title"] == t(
        "notification.medication_reminder.title", "de", medication="Metformin"
    )
    assert items[0]["notification"]["body"] == t(
        "notification.medication_reminder.body", "de", medication="Metformin"
    )

    items, total = await notification_service.get_inbox(english_user, tenant_id)
    assert total == 2
    titles = {item["notification"]["title"] for item in items}
    assert "Stored legacy" in titles
    assert "Time to take your Metformin" in titles


@pytest.mark.asyncio
async def test_bridge_inbox_uses_integration_owner_language():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="BrI18n", slug=f"bri-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"bri-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
                settings={"localization.language": "fr"},
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Bridge"},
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
        await db.commit()

    await _seed_inbox_notification(
        tenant_id,
        owner_id,
        patient_id=patient_id,
        payload={"i18n": {"key": "medication_reminder", "params": {"medication": "Metformin"}}},
    )

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    request = MagicMock()
    request.query_params = {}
    result = await HealthAssistantBridgeProvider().handle_api_request(
        integration=integration,
        path="notifications/inbox",
        method="GET",
        request=request,
    )
    assert result["data"][0]["notification"]["title"] == t(
        "notification.medication_reminder.title", "fr", medication="Metformin"
    )


# ---------------------------------------------------------------------------
# Digest notification + email
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_digest_notification_and_email_are_localized_for_recipient(monkeypatch):
    from app.services.notifications import digest_service
    from app.services.notifications.email_channel import EmailChannel

    monkeypatch.setattr(notification_service, "publish_message", AsyncMock())
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)

    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="DigI18n", slug=f"digi-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"digi-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
                settings={
                    "notifications.kinds.DIGEST": True,
                    "notifications.channels.EMAIL": True,
                    "localization.language": "de",
                },
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Digest"},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            Observation(
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={"text": "Glucose"},
                subject={"reference": f"Patient/{patient_id}"},
                value_quantity={"value": 7.0, "unit": "mmol/L"},
                normalized_value=7.0,
                created_at=now - timedelta(days=1),
            )
        )
        await db.commit()

    captured = {}

    class _FakeChannel:
        configured = True

        async def send_weekly_digest(self, *, recipient, locale="en"):
            captured["recipient"] = recipient
            captured["locale"] = locale

    monkeypatch.setattr(
        EmailChannel, "from_settings", classmethod(lambda cls, settings_obj=None: _FakeChannel())
    )

    async with AsyncSessionLocal() as db:
        sent = await digest_service.run_weekly_digest(db, now=now, tenant_id=tenant_id)

    assert len(sent) == 1
    notif = sent[0]
    assert notif.payload["i18n"] == {"key": "weekly_digest", "params": {}}
    assert notif.title == digest_service.DIGEST_TITLE
    assert captured["locale"] == "de"
    assert render_notification(notif, "de") == (
        t("notification.weekly_digest.title", "de"),
        t("notification.weekly_digest.body", "de"),
    )

    message = build_weekly_digest_message(
        sender="noreply@example.test",
        recipient="owner@example.test",
        frontend_url="https://health.example.test",
        locale="de",
    )
    assert message["Subject"] == t("notification.weekly_digest.email_subject", "de")
    body = message.get_content()
    assert "https://health.example.test/login" in body
    assert (
        t("notification.weekly_digest.email_subject", "de")
        == "Ihre wöchentliche Gesundheitsübersicht"
    )
    assert "Anmelden" in body or "Melden Sie sich an" in body


# ---------------------------------------------------------------------------
# Push payload projection
# ---------------------------------------------------------------------------


def test_push_payload_strips_i18n_descriptor_and_params():
    notif = _notification(
        title="Time to take your SecretMolName",
        body="Please take your scheduled dose of SecretMolName.",
        payload={
            "reference_id": "11111111-1111-1111-1111-111111111111",
            "i18n": {
                "key": "medication_reminder",
                "params": {"medication": "SecretMolName"},
            },
            "actions": [
                {
                    "id": "view",
                    "label": "View SecretMolName",
                    "type": "link",
                    "url": "/patients/1/medications/2",
                }
            ],
        },
    )
    envelope = build_push_payload(notif)
    encoded = json.dumps(envelope).lower()
    assert "i18n" not in envelope["payload"]
    assert "params" not in envelope["payload"]
    assert "secretmolname" not in encoded
    assert envelope["payload"] == {
        "reference_id": "11111111-1111-1111-1111-111111111111",
        "actions": [{"id": "view", "type": "link", "url": "/patients/1/medications/2"}],
    }


# ---------------------------------------------------------------------------
# Producers attach the descriptor (and leave user-authored text untouched)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_medication_reminder_fire_attaches_i18n_descriptor(monkeypatch):
    monkeypatch.setattr(notification_service, "publish_message", AsyncMock())
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)
    tenant_id, user_id = await _seed_user_with_tenant()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name={"family": "Med"},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        trigger = NotificationTrigger(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            patient_id=patient_id,
            notification_type=NotificationType.MEDICATION_REMINDER,
            trigger_type=TriggerType.RECURRING,
            config={"at": "08:00", "medication_name": "Metformin"},
            title="Time to take your Metformin",
            body="Please take your scheduled dose of Metformin.",
            enabled=True,
        )
        db.add(trigger)
        await db.commit()
        trigger_id = trigger.id

    async with AsyncSessionLocal() as db:
        trigger = (
            await db.execute(
                select(NotificationTrigger).where(NotificationTrigger.id == trigger_id)
            )
        ).scalar_one()
        await NotificationManager.fire_notification(trigger)

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(Notification)
                .where(Notification.tenant_id == tenant_id)
                .order_by(Notification.created_at.desc())
            )
        ).scalars().first()
    assert row is not None
    assert row.payload["i18n"] == {
        "key": "medication_reminder",
        "params": {"medication": "Metformin"},
    }


@pytest.mark.asyncio
async def test_escalation_attaches_i18n_descriptor(monkeypatch):
    from app.services.notifications.escalation_service import check_missed_doses

    monkeypatch.setattr(notification_service, "publish_message", AsyncMock())
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)
    tenant_id, owner_id = await _seed_user_with_tenant()
    patient_id = uuid.uuid4()
    medication_id = uuid.uuid4()
    occurrence = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    clock = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Esc"},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            Medication(
                id=medication_id,
                tenant_id=tenant_id,
                patient_id=patient_id,
                code={"text": "Lisinopril"},
                frequency={"repeat": {"timeOfDay": ["08:00"], "dayOfWeek": []}},
            )
        )
        await db.flush()
        db.add(
            NotificationTrigger(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                patient_id=patient_id,
                notification_type=NotificationType.MEDICATION_REMINDER,
                trigger_type=TriggerType.RECURRING,
                config={"at": "08:00"},
                title="Time to take your Lisinopril",
                body="Please take your scheduled dose of Lisinopril.",
                enabled=True,
                reference_id=medication_id,
                last_triggered=occurrence + timedelta(minutes=1),
                next_trigger=clock + timedelta(days=1),
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        sent = await check_missed_doses(db, now=clock, tenant_id=tenant_id, enabled=True)
    assert len(sent) == 1
    assert sent[0].payload["i18n"] == {"key": "missed_dose", "params": {}}
    assert render_notification(sent[0], "fr") == (
        t("notification.missed_dose.title", "fr"),
        t("notification.missed_dose.body", "fr"),
    )


@pytest.mark.asyncio
async def test_revocation_signal_attaches_i18n_descriptor(monkeypatch):
    monkeypatch.setattr(notification_service, "publish_message", AsyncMock())
    monkeypatch.setattr("app.workers.tasks.deliver_notification.delay", lambda *a, **k: None)
    tenant_id, owner_id = await _seed_user_with_tenant()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Rev"},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    await emit_access_revoked(
        tenant_id=tenant_id, patient_id=patient_id, connection_id=uuid.uuid4()
    )
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(Notification).where(Notification.tenant_id == tenant_id))
        ).scalars().first()
    assert row is not None
    assert row.payload["i18n"] == {"key": "access_revoked", "params": {}}
    assert render_notification(row, "es") == (
        t("notification.access_revoked.title", "es"),
        t("notification.access_revoked.body", "es"),
    )
