"""Unified notification emission, fan-out, and inbox service.

This is the single entry point for producing notifications. Every source
(integrations, the AI agent/HITL layer, biomarker rules, the scheduler,
system startup) calls :func:`emit`. The function:

1. Creates one immutable :class:`Notification` event row.
2. Resolves the target specs into concrete ``user_id``s.
3. Fans out to :class:`NotificationRecipient` (inbox state) and
   :class:`NotificationDelivery` (per-channel delivery log).
4. Optionally links a FHIR :class:`CommunicationModel` for clinical sources.
5. Publishes a real-time message to each recipient's Redis channel.
6. Enqueues a Celery delivery task for push channels.

The module also exposes the inbox read/mutation helpers used by the
``/notifications`` endpoints.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.converters import to_uuid as _uuid
from app.core.converters import utcnow as _now
from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
from app.core.i18n import catalog, normalize_locale, t
from app.core.redis import publish_message
from app.models.enums import (
    NotificationCategory,
    NotificationChannel,
    NotificationSeverity,
    NotificationSource,
    NotificationStatus,
    NotificationType,
    RecipientKind,
    RecipientStatus,
)
from app.models.fhir.communication import CommunicationModel
from app.models.notification import (
    Notification,
    NotificationDelivery,
    NotificationRecipient,
    NotificationSubscription,
)
from app.models.user_model import UserModel
from app.services.notifications.notification_kind_registry import (
    DIGEST_PREFERENCE_KEY,
    is_immutable_type,
    resolve_kind,
)
from app.services.notifications.notification_targets import resolve_targets

logger = logging.getLogger(__name__)


# Sources that warrant a linked FHIR Communication (clinical record exposure).
_CLINICAL_SOURCES = frozenset(
    {NotificationSource.RULE, NotificationSource.CLINICAL, NotificationSource.AGENT}
)

# Item 4 of integrations-sdk-improvements: digest collapsing defaults.
# These bound the TTL window that ``emit(dedup_key=..., dedup_ttl_seconds=...)``
# honours when collapsing repeated emissions. The floor stops a caller
# from disabling digestion via a tiny TTL; the ceiling stops a buggy
# caller from freezing out an alert for months.
_DIGEST_TTL_FLOOR_SECONDS = 60
_DIGEST_TTL_CEILING_SECONDS = 7 * 24 * 60 * 60  # 7 days
_DEFAULT_DIGEST_TTL_SECONDS = 6 * 60 * 60  # 6 hours


def _resolve_digest_ttl(ttl_seconds: int | None) -> int | None:
    """Resolve + clamp the requested TTL against the floor + ceiling.

    Returns ``None`` when the caller passed ``None`` AND no platform
    default is configured (signals "no digestion, regular emission").
    """
    if ttl_seconds is None:
        # Read the platform default lazily so a missing settings attr
        # doesn't crash unrelated emit() callers.
        try:
            from app.core.config import get_settings

            ttl_seconds = int(get_settings().NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS)
        except (AttributeError, TypeError, ValueError):
            ttl_seconds = _DEFAULT_DIGEST_TTL_SECONDS
    if ttl_seconds <= 0:
        return None
    return max(
        _DIGEST_TTL_FLOOR_SECONDS,
        min(int(ttl_seconds), _DIGEST_TTL_CEILING_SECONDS),
    )


def _compute_dedup_expires_at(ttl_seconds: int | None):
    """Compute the ``dedup_expires_at`` timestamp for a new row."""
    if ttl_seconds is None:
        return None
    return _now() + timedelta(seconds=ttl_seconds)


async def resolve_notification_locale(
    db: AsyncSession,
    user_id: str | UUID | None,
    tenant_id: str | UUID | None,
) -> str:
    """Resolve a recipient's language: USER > TENANT > SYSTEM > ``en``."""
    user_uuid = _uuid(user_id)
    tenant_uuid = _uuid(tenant_id)
    if user_uuid is None:
        return "en"
    try:
        from app.services.tenancy.settings_service import SettingsService

        values, _sources = await SettingsService(db).resolve_effective(user_uuid, tenant_uuid)
    except Exception:
        return "en"
    return normalize_locale(values.get("localization.language"))


def render_notification(
    notification: Notification, locale: str | None
) -> tuple[str | None, str | None]:
    """Render a notification's user-facing title/body for ``locale``.

    Server-composed notifications store ``payload["i18n"] = {"key",
    "params"}`` beside their English fallback text. A missing descriptor, a
    malformed one or an unknown catalog key returns the stored text
    unchanged.
    """
    stored_title = notification.title
    stored_body = notification.body
    payload = notification.payload
    descriptor = payload.get("i18n") if isinstance(payload, dict) else None
    if not isinstance(descriptor, dict):
        return stored_title, stored_body
    key = descriptor.get("key")
    if not isinstance(key, str) or not key:
        return stored_title, stored_body
    params = descriptor.get("params")
    if not isinstance(params, dict):
        params = {}
    title_key = f"notification.{key}.title"
    body_key = f"notification.{key}.body"
    english = catalog("en")
    if title_key not in english or body_key not in english:
        return stored_title, stored_body
    return t(title_key, locale, **params), t(body_key, locale, **params)


async def emit(
    *,
    source: NotificationSource,
    type: NotificationType,
    category: NotificationCategory,
    title: str,
    targets: Sequence[dict],
    body: str | None = None,
    payload: dict | None = None,
    source_ref: dict | None = None,
    severity: NotificationSeverity = NotificationSeverity.INFO,
    patient_id: str | UUID | None = None,
    tenant_id: str | UUID | None = None,
    channels: Sequence[NotificationChannel] = (
        NotificationChannel.IN_APP,
        NotificationChannel.PUSH,
    ),
    sender_user_id: str | UUID | None = None,
    trigger_id: str | UUID | None = None,
    link_communication: bool = False,
    session: AsyncSession | None = None,
    dedup_key: str | None = None,
    dedup_ttl_seconds: int | None = None,
    app_bound_suppressible: bool = False,
) -> Notification | None:
    """Create a notification event and fan it out to its recipients.

    Parameters mirror the :class:`Notification` fields. ``targets`` is a
    list of ``{"kind", "id"}`` specs (see
    :mod:`app.services.notifications.notification_targets`).

    Session handling (important for the Celery worker path):

    * By default ``emit`` opens its own ``AsyncSessionLocal`` session,
      commits, dispatches (Redis publish + Celery), and returns.
    * When ``session`` is supplied (the Celery beat task injects its
      worker-scoped ``NullPool`` session to avoid the asyncpg loop-affinity
      crash), ``emit`` writes + commits on **that** session and still
      dispatches. The caller retains lifecycle ownership (no close here).

    Item 4 of integrations-sdk-improvements — digest collapsing:

    * When ``dedup_key`` is set, ``emit`` first looks up an existing
      Notification with the same ``(tenant_id, dedup_key)`` whose
      ``dedup_expires_at`` is still in the future. If found, the
      existing row is returned as-is — no new row, no re-fan-out, no
      re-push. This lets providers emit threshold alerts on every sync
      without flooding the user's inbox.
    * ``dedup_ttl_seconds`` controls how long the dedup window lasts.
      Defaults to ``settings.NOTIFICATION_DEFAULT_DIGEST_TTL_SECONDS``
      (6h), capped at 7d.

    Channel ownership (W2.0.7): silence is opt-in. Only a caller that sets
    ``app_bound_suppressible=True`` allows a ``MEDICATION_REMINDER`` for an
    app-bound patient to be suppressed — the scheduled reminder path does;
    every other emitter (escalation, future kinds) defaults to emitting. If
    the ownership check itself fails, the fence fails open and the
    notification is emitted (a DB error must not drop a reminder).

    Returns the created ``Notification`` (or the existing one on a
    digest hit, or ``None`` when the DB is unavailable, the emission is
    suppressed, or the write failed).
    """
    if not DATABASE_AVAILABLE:
        logger.warning("Notification emit skipped: database unavailable")
        return None

    tenant_uuid = _uuid(tenant_id)
    patient_uuid = _uuid(patient_id)
    sender_uuid = _uuid(sender_user_id)
    trigger_uuid = _uuid(trigger_id)

    from app.services.notifications.notification_manager import NotificationManager

    try:
        if session is None:
            suppressed = await NotificationManager.should_suppress_medication_reminder(
                notification_type=type,
                patient_id=patient_uuid,
                tenant_id=tenant_uuid,
                app_bound_suppressible=app_bound_suppressible,
                session=None,
            )
        else:
            # A failed check must not poison the caller's shared worker
            # session: run it inside a savepoint so the emission can continue.
            async with session.begin_nested():
                suppressed = await NotificationManager.should_suppress_medication_reminder(
                    notification_type=type,
                    patient_id=patient_uuid,
                    tenant_id=tenant_uuid,
                    app_bound_suppressible=app_bound_suppressible,
                    session=session,
                )
    except Exception as exc:
        # Fail open: never drop a notification because the ownership check
        # failed. Class name only — no exception text (may carry SQL/ids).
        logger.error(
            "Channel-ownership check failed (%s); emitting notification",
            exc.__class__.__name__,
        )
        suppressed = False
    if suppressed:
        return None

    owns_session = session is None

    # Item 4 of integrations-sdk-improvements: digest collapsing.
    # Resolve the TTL up-front so both the dedup lookup + the new-row
    # write use the same value. ``None`` means "no dedup requested".
    resolved_ttl = _resolve_digest_ttl(dedup_ttl_seconds)

    async def _find_existing_dedup(s: AsyncSession) -> Notification | None:
        """Look up an unexpired notification with the same dedup key."""
        if dedup_key is None or tenant_uuid is None:
            return None
        stmt = select(Notification).where(
            Notification.tenant_id == tenant_uuid,
            Notification.dedup_key == dedup_key,
            or_(
                Notification.dedup_expires_at.is_(None),
                Notification.dedup_expires_at > _now(),
            ),
        )
        return (await s.execute(stmt)).scalars().first()

    async def _claim_dedup(s: AsyncSession, notification_id: UUID) -> bool:
        """Durably claim ``(tenant, key)``; False when another writer owns it.

        ``ON CONFLICT DO UPDATE … WHERE expires_at <= now()`` is the whole
        arity: a live claim is untouched (no row returned → this writer
        loses), while an expired one is re-claimed by exactly one writer.
        Only called when a dedup key *and* a positive TTL were supplied.
        """
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from app.models.notification import NotificationDedupClaim

        now = _now()
        expires_at = now + timedelta(seconds=resolved_ttl)
        stmt = (
            pg_insert(NotificationDedupClaim)
            .values(
                id=uuid4(),
                tenant_id=tenant_uuid,
                dedup_key=dedup_key,
                notification_id=notification_id,
                expires_at=expires_at,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_notification_dedup_claims_tenant_key",
                set_={
                    "notification_id": notification_id,
                    "expires_at": expires_at,
                    "updated_at": now,
                },
                where=NotificationDedupClaim.expires_at <= now,
            )
            .returning(NotificationDedupClaim.id)
        )
        return (await s.execute(stmt)).first() is not None

    async def _write(
        s: AsyncSession,
    ) -> tuple[
        Notification | None, set[UUID], list[tuple[UUID, UUID, NotificationChannel]]
    ]:
        # Short-circuit on digest hit — return the existing row + an
        # empty fan-out set (we don't re-announce or re-push).
        existing = await _find_existing_dedup(s)
        if existing is not None:
            logger.info(
                "Notification dedup hit for key=%s → returning existing %s",
                dedup_key,
                existing.id,
            )
            return existing, set(), []

        communication_id = None
        if link_communication and patient_uuid is not None and source in _CLINICAL_SOURCES:
            communication_id = await _create_communication(
                s,
                tenant_uuid,
                patient_uuid,
                title,
                body,
                payload,
                category.value,
                sender_uuid,
            )

        # Stamp the per-kind preferences hint so the frontend can render a
        # "Turn off this kind" button + "Notification settings" link inline
        # on the notification without deriving semantics itself. Best-effort:
        # a registry failure logs and the notification still emits (the modal
        # just shows no mute button).
        #
        # NOTE: a distinct local name (``effective_payload``) is used because
        # rebinding ``payload`` here would make Python treat the outer
        # ``payload`` parameter as local for the whole closure (UnboundLocalError
        # on the earlier ``_create_communication`` reference).
        effective_payload = dict(payload or {})
        kind_id: str | None = None
        try:
            kind_meta = await resolve_kind(s, source, type, source_ref, severity)
            if kind_meta is not None:
                kind_id = kind_meta.kind_id
                effective_payload["preferences"] = {
                    "kind_id": kind_meta.kind_id,
                    "label": kind_meta.label,
                    "manage_url": kind_meta.manage_url,
                    "mutable": kind_meta.mutable,
                }
        except Exception:
            logger.exception("Failed to resolve notification kind preferences; skipping hint")

        notification = Notification(
            tenant_id=tenant_uuid,
            patient_id=patient_uuid,
            trigger_id=trigger_uuid,
            communication_id=communication_id,
            source=source,
            type=type,
            category=category,
            severity=severity,
            title=title,
            body=body,
            payload=effective_payload,
            source_ref=source_ref or {},
            sender_user_id=sender_uuid,
            dedup_key=dedup_key,
            dedup_expires_at=_compute_dedup_expires_at(resolved_ttl),
        )
        s.add(notification)
        await s.flush()  # populate notification.id

        # Durable dedupe (W2.0c): the check-then-insert above is racy, so the
        # claim row decides the winner. The loser drops its uncommitted event
        # and resolves to the winner's row (or, in the vanishing window where
        # that row is not yet readable, emits nothing rather than a duplicate).
        if (
            dedup_key is not None
            and tenant_uuid is not None
            and resolved_ttl is not None
            and not await _claim_dedup(s, notification.id)
        ):
            await s.delete(notification)
            await s.flush()
            existing = await _find_existing_dedup(s)
            logger.info(
                "Notification dedup claim lost for key=%s → %s",
                dedup_key,
                existing.id if existing is not None else "no visible row; skipping",
            )
            return existing, set(), []

        resolved = await resolve_targets(s, tenant_uuid, targets)

        # Apply per-user per-source/channel preferences (USER > TENANT >
        # SYSTEM > default) and the per-user quiet-hours window (W2.0c:
        # PUSH/EMAIL suppressed, IN_APP always kept; the suppression is
        # audited below). Users who opted out of the source entirely are
        # dropped; users who opted out of a channel drop just that channel.
        user_channels, quiet_suppressed = await _resolve_user_channel_preferences(
            s,
            resolved,
            source,
            channels,
            ignore_source_mute=is_immutable_type(type),
            kind_id=kind_id,
            type_=type,
        )
        if quiet_suppressed:
            await _audit_quiet_hours(
                s, tenant_uuid, notification.id, quiet_suppressed, kind_id=kind_id
            )

        to_queue: list[tuple[UUID, UUID, NotificationChannel]] = []
        for user_id in resolved:
            wanted_channels = user_channels.get(user_id, list(channels))
            if not wanted_channels:
                continue
            kind, ref = _infer_recipient_meta(user_id, targets)
            s.add(
                NotificationRecipient(
                    notification_id=notification.id,
                    user_id=user_id,
                    tenant_id=tenant_uuid,
                    recipient_kind=kind,
                    recipient_ref=ref,
                    status=RecipientStatus.UNREAD,
                )
            )
            for channel in wanted_channels:
                if channel == NotificationChannel.PUSH and not await _has_push_subscription(
                    s, user_id
                ):
                    continue
                delivery_status = (
                    NotificationStatus.DELIVERED
                    if channel == NotificationChannel.IN_APP
                    else NotificationStatus.PENDING
                )
                s.add(
                    NotificationDelivery(
                        notification_id=notification.id,
                        user_id=user_id,
                        tenant_id=tenant_uuid,
                        channel=channel,
                        status=delivery_status,
                        delivered_at=_now() if channel == NotificationChannel.IN_APP else None,
                    )
                )
                if channel != NotificationChannel.IN_APP:
                    to_queue.append((notification.id, user_id, channel))
        # Include the opted-out users in the announce set so the event row is
        # logged for admin visibility — but they get no inbox row + no delivery.
        return notification, resolved, to_queue

    notification: Notification | None = None
    user_ids: set[UUID] = set()
    try:
        if owns_session:
            async with AsyncSessionLocal() as session:
                notification, user_ids, to_queue = await _write(session)
                await session.commit()
                if notification is not None:
                    await session.refresh(notification)
        else:
            notification, user_ids, to_queue = await _write(session)
            await session.commit()
            if notification is not None:
                await session.refresh(notification)

        if notification is None:
            # Another writer owns this dedup key and its row is not readable
            # from this transaction yet; emitting nothing is correct.
            return None

        if not user_ids:
            # PHI-free log contract: type, notification id and recipient
            # count only. The title/body/payload may name a medication or
            # carry a clinical value.
            logger.info(
                "Notification emitted with no resolved recipients: type=%s id=%s recipients=%d",
                type.value,
                notification.id,
                len(user_ids),
            )

        # Real-time fan-out + push dispatch happen AFTER commit so we never
        # announce a row that failed to persist.
        await _announce(notification, user_ids)
        _enqueue_push_delivery(notification.id, to_queue)

        return notification
    except Exception as exc:
        # Same PHI-free contract: never interpolate the title/body/payload
        # (or the exception text, which may echo a bound value). The class
        # name is the diagnostic; the type and ids locate the event.
        logger.error(
            "Failed to emit notification: type=%s id=%s recipients=%d error=%s",
            type.value,
            notification.id if notification is not None else None,
            len(user_ids),
            exc.__class__.__name__,
        )
        return None


async def purge_expired_dedup_claims(session: AsyncSession) -> int:
    """Delete expired dedupe claims (transient rows; TTL-bounded).

    Called by the scheduled passes so the claim table cannot grow without
    bound. Returns the number of rows removed.
    """
    from sqlalchemy import delete

    from app.models.notification import NotificationDedupClaim

    result = await session.execute(
        delete(NotificationDedupClaim).where(NotificationDedupClaim.expires_at <= _now())
    )
    return result.rowcount or 0


def _infer_recipient_meta(
    user_id: UUID, targets: Sequence[dict]
) -> tuple[RecipientKind, UUID | None]:
    """Best-effort recover the original target spec for a resolved user.

    Prefers a direct USER spec; otherwise returns the first PATIENT/DOCTOR
    spec (the resolution provenance). Falls back to a USER kind.
    """
    for spec in targets or []:
        kind = spec.get("kind")
        if kind == RecipientKind.USER.value and _uuid(spec.get("id")) == user_id:
            return RecipientKind.USER, user_id
    for spec in targets or []:
        kind = spec.get("kind")
        if kind in (RecipientKind.PATIENT.value, RecipientKind.DOCTOR.value):
            return RecipientKind(kind), _uuid(spec.get("id"))
    return RecipientKind.USER, user_id


async def _has_push_subscription(session: AsyncSession, user_id: UUID) -> bool:
    """A user is "push-reachable" if they have either a Web Push subscription
    (the PWA, ``NotificationSubscription``) OR a registered native mobile
    device (``MobilePushTarget``). Without the mobile check, ``emit`` would
    skip the PUSH channel entirely for users who only ever use the mobile
    app — defeating the purpose of native push."""
    stmt = select(NotificationSubscription.id).where(
        and_(
            NotificationSubscription.user_id == user_id,
            NotificationSubscription.is_active.is_(True),
        )
    )
    if (await session.execute(stmt)).first() is not None:
        return True
    # Mobile push targets (UnifiedPush / FCM) registered by the companion app.
    from app.models.notification import MobilePushTarget

    mobile_stmt = select(MobilePushTarget.id).where(
        and_(
            MobilePushTarget.user_id == user_id,
            MobilePushTarget.is_active.is_(True),
            MobilePushTarget.challenge_id.is_(None),
        )
    )
    return (await session.execute(mobile_stmt)).first() is not None


async def _resolve_user_channel_preferences(
    session: AsyncSession,
    user_ids: set[UUID],
    source: NotificationSource,
    channels: Sequence[NotificationChannel],
    *,
    ignore_source_mute: bool = False,
    kind_id: str | None = None,
    type_: NotificationType | None = None,
) -> tuple[dict[UUID, list[NotificationChannel]], dict[UUID, list[NotificationChannel]]]:
    """Resolve each user's channels, then apply that user's quiet hours.

    Reads the tiered settings store (USER > TENANT > SYSTEM > default) and
    filters out:
    * users who have disabled this source entirely
      (``notifications.sources.<SOURCE> = false``) — skipped when
      ``ignore_source_mute`` is set (safety-critical types cannot be
      silenced by muting the whole source; channel choices still apply)
    * channels disabled per-user (``notifications.channels.<CHANNEL> = false``)
    * PUSH/EMAIL inside a configured quiet-hours window (W2.0c). The window
      never removes IN_APP: the in-app record always exists, and the caller
      audits the suppression. Security/system/clinical alerts are never
      suppressed; a kind in the window's ``allow`` list is delivered (H37
      per-kind override).

    Returns ``(channels_by_user, quiet_suppressed_by_user)``. Users who
    opted out of the source entirely map to an empty list.

    Channel defaults: IN_APP=True, PUSH=True, EMAIL=False (no SMTP wired).
    Source defaults: True for all sources.
    """
    if not user_ids:
        return {}, {}

    from app.models.system_setting import SystemSetting
    from app.models.tenant_model import TenantModel
    from app.models.user_model import UserModel
    from app.services.notifications.quiet_hours import (
        suppress_channels,
        window_from_user_settings,
    )

    if type_ == NotificationType.DIGEST:
        # The digest has its own opt-in preference, default off. It must not
        # read (or be muted by) the SCHEDULED source its row originates from.
        source_key = DIGEST_PREFERENCE_KEY
        source_default = False
    else:
        source_key = f"notifications.sources.{source.value}"
        source_default = True
    channel_keys = {f"notifications.channels.{c.value}" for c in channels}
    relevant_keys = {source_key} | channel_keys

    # Batched loads: one query each for users, tenants, system.
    user_rows = (
        await session.execute(
            select(UserModel.id, UserModel.settings, UserModel.tenant_id).where(
                UserModel.id.in_(user_ids)
            )
        )
    ).all()
    tenant_ids = {row[2] for row in user_rows if row[2] is not None}
    tenant_rows: dict[UUID, dict] = {}
    if tenant_ids:
        for tid, settings_json in (
            await session.execute(
                select(TenantModel.id, TenantModel.settings).where(TenantModel.id.in_(tenant_ids))
            )
        ).all():
            tenant_rows[tid] = settings_json or {}
    system_overrides: dict[str, Any] = {
        row[0]: row[1]
        for row in (
            await session.execute(
                select(SystemSetting.key, SystemSetting.value).where(
                    SystemSetting.key.in_(relevant_keys)
                )
            )
        ).all()
    }

    channel_defaults = {
        NotificationChannel.IN_APP: True,
        NotificationChannel.PUSH: True,
        NotificationChannel.EMAIL: False,
    }

    def resolve(
        key: str,
        default: bool,
        user_settings: dict,
        tenant_id: UUID | None,
    ) -> bool:
        if key in user_settings:
            return bool(user_settings[key])
        tenant_settings = tenant_rows.get(tenant_id, {}) if tenant_id else {}
        if key in tenant_settings:
            return bool(tenant_settings[key])
        if key in system_overrides:
            return bool(system_overrides[key])
        return default

    out: dict[UUID, list[NotificationChannel]] = {}
    quiet: dict[UUID, list[NotificationChannel]] = {}
    now = _now()
    for uid, user_settings_raw, tenant_id in user_rows:
        user_settings = user_settings_raw or {}

        if not ignore_source_mute and not resolve(
            source_key, source_default, user_settings, tenant_id
        ):
            out[uid] = []
            continue

        kept = [
            channel
            for channel in channels
            if resolve(
                f"notifications.channels.{channel.value}",
                channel_defaults.get(channel, True),
                user_settings,
                tenant_id,
            )
        ]
        kept, suppressed = suppress_channels(
            kept,
            window_from_user_settings(user_settings),
            now,
            source=source,
            kind_id=kind_id,
        )
        out[uid] = kept
        if suppressed:
            quiet[uid] = suppressed
    return out, quiet


async def _audit_quiet_hours(
    session: AsyncSession,
    tenant_id: UUID | None,
    notification_id: UUID,
    suppressed: dict[UUID, list[NotificationChannel]],
    *,
    kind_id: str | None = None,
) -> None:
    """Record that quiet hours removed non-in-app channels (W2.0c / H37).

    Ids, the notification kind and channel names only — never notification
    content. Best-effort: the in-app record is the safety floor, so a failed
    audit write must not turn a suppressed push into an emission failure.
    """
    from app.services.audit.audit_service import log_audit_action

    await log_audit_action(
        tenant_id=tenant_id,
        user_id=None,
        action="notification.quiet_hours.suppressed",
        resource_type="notification",
        resource_id=notification_id,
        outcome="ok",
        new_value={
            "kind_id": kind_id,
            "recipients": len(suppressed),
            "channels": sorted(
                {channel.value for channel_list in suppressed.values() for channel in channel_list}
            ),
        },
        required=False,
        session=session,
    )


async def _create_communication(
    session: AsyncSession,
    tenant_id: UUID | None,
    patient_id: UUID,
    title: str,
    body: str | None,
    payload: dict | None,
    category: str,
    sender_user_id: UUID | None,
) -> UUID | None:
    """Create a FHIR Communication row and return its id (best-effort)."""
    try:
        comm = CommunicationModel(
            tenant_id=tenant_id,
            subject_patient_id=patient_id,
            status="completed",
            category=[{"text": category}],
            topic={"text": title},
            payload=[{"contentString": body or title}] if body or title else None,
            sent=_now(),
            sender=(
                {"reference": f"Practitioner/{sender_user_id}", "display": "system"}
                if sender_user_id
                else None
            ),
            recipient=[{"reference": f"Patient/{patient_id}"}],
        )
        session.add(comm)
        await session.flush()
        return comm.id
    except Exception:
        logger.exception("Failed to create linked Communication; continuing")
        return None


async def _announce(notification: Notification, user_ids: Iterable[UUID]) -> None:
    """Publish a real-time notification message to each recipient's channel."""
    payload = json.dumps(
        {
            "type": "notification",
            "notification": _public_payload(notification),
        },
        default=str,
    )
    for user_id in user_ids:
        try:
            await publish_message(f"user:{user_id}:notifications", payload)
        except Exception:
            logger.exception("Redis publish failed for user %s", user_id)


def _public_payload(notification: Notification) -> dict:
    return {
        "id": str(notification.id),
        "source": notification.source.value,
        "type": notification.type.value,
        "category": notification.category.value,
        "severity": notification.severity.value,
        "title": notification.title,
        "body": notification.body,
        "payload": notification.payload or {},
        "patient_id": str(notification.patient_id) if notification.patient_id else None,
        "created_at": notification.created_at.isoformat() if notification.created_at else None,
    }


def _enqueue_push_delivery(
    notification_id: UUID, deliveries: Sequence[tuple[UUID, UUID, NotificationChannel]]
) -> None:
    """Offload push/email delivery to Celery (imported lazily to avoid cycles)."""
    if not deliveries:
        return
    try:
        from app.workers.tasks import deliver_notification

        deliver_notification.delay(str(notification_id))
    except Exception:
        logger.exception("Failed to enqueue delivery for %s", notification_id)


# ---------------------------------------------------------------------------
# Inbox read + mutation helpers (used by the /notifications endpoints)
# ---------------------------------------------------------------------------


async def get_inbox(
    user_id: str | UUID,
    tenant_id: str | UUID,
    *,
    status: RecipientStatus | None = None,
    category: NotificationCategory | None = None,
    source: NotificationSource | None = None,
    patient_id: str | UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """Return ``(items, total)`` for a user's inbox, newest first."""
    if not DATABASE_AVAILABLE:
        return [], 0

    user_uuid = _uuid(user_id)
    tenant_uuid = _uuid(tenant_id)
    base = (
        select(NotificationRecipient, Notification)
        .join(Notification, NotificationRecipient.notification_id == Notification.id)
        .where(
            and_(
                NotificationRecipient.user_id == user_uuid,
                NotificationRecipient.tenant_id == tenant_uuid,
            )
        )
    )
    if status is not None:
        base = base.where(NotificationRecipient.status == status)
    if category is not None:
        base = base.where(Notification.category == category)
    if source is not None:
        base = base.where(Notification.source == source)
    patient_uuid = _uuid(patient_id)
    if patient_uuid is not None:
        base = base.where(Notification.patient_id == patient_uuid)

    count_stmt = select(func.count()).select_from(base.subquery())
    async with AsyncSessionLocal() as session:
        locale = await resolve_notification_locale(session, user_uuid, tenant_uuid)
        total = (await session.execute(count_stmt)).scalar() or 0
        rows = (
            await session.execute(
                base.order_by(NotificationRecipient.created_at.desc()).limit(limit).offset(offset)
            )
        ).all()

    items = [
        _inbox_item(recipient, notification, locale=locale)
        for recipient, notification in rows
    ]
    return items, total


async def get_unread_count(user_id: str | UUID, tenant_id: str | UUID) -> int:
    if not DATABASE_AVAILABLE:
        return 0
    user_uuid = _uuid(user_id)
    tenant_uuid = _uuid(tenant_id)
    stmt = (
        select(func.count())
        .select_from(NotificationRecipient)
        .where(
            and_(
                NotificationRecipient.user_id == user_uuid,
                NotificationRecipient.tenant_id == tenant_uuid,
                NotificationRecipient.status == RecipientStatus.UNREAD,
            )
        )
    )
    async with AsyncSessionLocal() as session:
        return (await session.execute(stmt)).scalar() or 0


async def mark_read(recipient_id: str | UUID, user_id: str | UUID, tenant_id: str | UUID) -> bool:
    return await _set_recipient_status(
        recipient_id, user_id, tenant_id, RecipientStatus.READ, "read_at"
    )


async def mark_dismissed(
    recipient_id: str | UUID, user_id: str | UUID, tenant_id: str | UUID
) -> bool:
    return await _set_recipient_status(
        recipient_id, user_id, tenant_id, RecipientStatus.DISMISSED, "dismissed_at"
    )


async def mark_all_read(user_id: str | UUID, tenant_id: str | UUID) -> int:
    if not DATABASE_AVAILABLE:
        return 0
    user_uuid = _uuid(user_id)
    tenant_uuid = _uuid(tenant_id)
    now = _now()
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            update(NotificationRecipient)
            .where(
                and_(
                    NotificationRecipient.user_id == user_uuid,
                    NotificationRecipient.tenant_id == tenant_uuid,
                    NotificationRecipient.status == RecipientStatus.UNREAD,
                )
            )
            .values(status=RecipientStatus.READ, read_at=now)
        )
        await session.commit()
        return result.rowcount or 0


async def get_admin_feed(
    tenant_id: str | UUID,
    *,
    is_system_admin: bool = False,
    type: NotificationType | None = None,
    source: NotificationSource | None = None,
    category: NotificationCategory | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict], int]:
    """Tenant-wide (or cross-tenant for SYSTEM_ADMIN) notification feed."""
    if not DATABASE_AVAILABLE:
        return [], 0

    base = select(Notification)
    tenant_uuid = _uuid(tenant_id)
    if not is_system_admin and tenant_uuid is not None:
        base = base.where(Notification.tenant_id == tenant_uuid)
    if type is not None:
        base = base.where(Notification.type == type)
    if source is not None:
        base = base.where(Notification.source == source)
    if category is not None:
        base = base.where(Notification.category == category)

    count_stmt = select(func.count()).select_from(base.subquery())
    async with AsyncSessionLocal() as session:
        total = (await session.execute(count_stmt)).scalar() or 0
        rows = (
            (
                await session.execute(
                    base.order_by(Notification.created_at.desc()).limit(limit).offset(offset)
                )
            )
            .scalars()
            .all()
        )
    return [n.to_dict() for n in rows], total


async def get_notification_delivery_detail(
    notification_id: str | UUID,
    tenant_id: str | UUID,
    *,
    is_system_admin: bool = False,
) -> dict | None:
    """Resolve a single notification to its sender + per-recipient delivery state.

    Returns ``None`` if the notification doesn't exist or is outside the
    caller's tenant scope (so the endpoint can 404).
    """
    if not DATABASE_AVAILABLE:
        return None

    notif_uuid = _uuid(notification_id)
    tenant_uuid = _uuid(tenant_id)
    if notif_uuid is None:
        return None

    async with AsyncSessionLocal() as session:
        notif_stmt = select(Notification).where(Notification.id == notif_uuid)
        if not is_system_admin and tenant_uuid is not None:
            notif_stmt = notif_stmt.where(Notification.tenant_id == tenant_uuid)
        notif = (await session.execute(notif_stmt)).scalar_one_or_none()
        if notif is None:
            return None

        # Resolve sender (if any) to an email for display.
        sender = None
        if notif.sender_user_id is not None:
            sender_row = (
                await session.execute(
                    select(UserModel.id, UserModel.email).where(
                        UserModel.id == notif.sender_user_id
                    )
                )
            ).first()
            if sender_row:
                sender = {
                    "id": str(sender_row[0]),
                    "email": sender_row[1],
                }

        # Recipients + their deliveries, with user email resolved.
        recip_rows = (
            await session.execute(
                select(NotificationRecipient, UserModel.email)
                .join(
                    UserModel,
                    UserModel.id == NotificationRecipient.user_id,
                    isouter=True,
                )
                .where(NotificationRecipient.notification_id == notif_uuid)
                .order_by(NotificationRecipient.created_at.asc())
            )
        ).all()

        delivery_rows = (
            (
                await session.execute(
                    select(NotificationDelivery)
                    .where(NotificationDelivery.notification_id == notif_uuid)
                    .order_by(NotificationDelivery.user_id, NotificationDelivery.channel)
                )
            )
            .scalars()
            .all()
        )
        deliveries_by_user: dict[UUID, list[NotificationDelivery]] = {}
        for d in delivery_rows:
            deliveries_by_user.setdefault(d.user_id, []).append(d)

        recipients_out: list[dict] = []
        for recipient, email in recip_rows:
            deliv_list = deliveries_by_user.get(recipient.user_id, [])
            recipients_out.append(
                {
                    "user_id": str(recipient.user_id),
                    "user_email": email,
                    "inbox_status": recipient.status.value,
                    "read_at": recipient.read_at.isoformat() if recipient.read_at else None,
                    "dismissed_at": recipient.dismissed_at.isoformat()
                    if recipient.dismissed_at
                    else None,
                    "recipient_kind": recipient.recipient_kind.value,
                    "deliveries": [
                        {
                            "channel": d.channel.value,
                            "status": d.status.value,
                            "attempted_at": d.attempted_at.isoformat() if d.attempted_at else None,
                            "delivered_at": d.delivered_at.isoformat() if d.delivered_at else None,
                            "error": d.error,
                        }
                        for d in deliv_list
                    ],
                }
            )

        return {
            "notification": notif.to_dict(),
            "sender": sender,
            "recipients": recipients_out,
            "recipient_count": len(recipients_out),
        }


async def get_admin_stats(
    tenant_id: str | UUID,
    *,
    is_system_admin: bool = False,
) -> dict:
    """Aggregated delivery stats for the admin dashboard.

    Returns counts by source, by category, by channel-delivery status, and
    per-recipient inbox totals. SYSTEM_ADMIN sees cross-tenant aggregates;
    everyone else is scoped to their tenant.
    """
    if not DATABASE_AVAILABLE:
        return {
            "by_source": {},
            "by_category": {},
            "delivery": {},
            "recipients": 0,
            "unique_recipients": 0,
            "total": 0,
        }

    tenant_uuid = _uuid(tenant_id)
    # Apply the tenant scope to EACH table's own tenant_id column. Earlier
    # the filter was always on ``Notification.tenant_id`` even for delivery /
    # recipient counts, which produced a cartesian product
    # (``FROM notification_deliveries, notifications WHERE notifications.tenant_id = ...``)
    # and inflated every count by the tenant's notification total.
    notif_filter = None if is_system_admin else Notification.tenant_id == tenant_uuid
    delivery_filter = None if is_system_admin else NotificationDelivery.tenant_id == tenant_uuid
    recipient_filter = None if is_system_admin else NotificationRecipient.tenant_id == tenant_uuid

    async with AsyncSessionLocal() as session:

        def _q(stmt, flt):
            return stmt.where(flt) if flt is not None else stmt

        by_source_rows = (
            await session.execute(
                _q(
                    select(Notification.source, func.count()),
                    notif_filter,
                ).group_by(Notification.source)
            )
        ).all()
        by_category_rows = (
            await session.execute(
                _q(
                    select(Notification.category, func.count()),
                    notif_filter,
                ).group_by(Notification.category)
            )
        ).all()
        delivery_rows = (
            await session.execute(
                _q(
                    select(
                        NotificationDelivery.channel,
                        NotificationDelivery.status,
                        func.count(),
                    ),
                    delivery_filter,
                ).group_by(NotificationDelivery.channel, NotificationDelivery.status)
            )
        ).all()
        recipient_total = (
            await session.execute(
                _q(
                    select(func.count()).select_from(NotificationRecipient),
                    recipient_filter,
                )
            )
        ).scalar() or 0
        unique_recipient_total = (
            await session.execute(
                _q(
                    select(func.count(func.distinct(NotificationRecipient.user_id))),
                    recipient_filter,
                )
            )
        ).scalar() or 0
        notif_total = (
            await session.execute(
                _q(
                    select(func.count()).select_from(Notification),
                    notif_filter,
                )
            )
        ).scalar() or 0

    by_source = {str(k.value): v for k, v in by_source_rows}
    by_category = {str(k.value): v for k, v in by_category_rows}
    delivery: dict[str, dict[str, int]] = {}
    for channel, status_val, count in delivery_rows:
        delivery.setdefault(str(channel.value), {})[str(status_val.value)] = count

    return {
        "by_source": by_source,
        "by_category": by_category,
        "delivery": delivery,
        "recipients": recipient_total,
        "unique_recipients": unique_recipient_total,
        "total": notif_total,
    }


async def _set_recipient_status(
    recipient_id: str | UUID,
    user_id: str | UUID,
    tenant_id: str | UUID,
    status: RecipientStatus,
    timestamp_col: str,
) -> bool:
    if not DATABASE_AVAILABLE:
        return False
    rid = _uuid(recipient_id)
    if rid is None:
        return False
    values: dict[str, Any] = {"status": status, timestamp_col: _now()}
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            update(NotificationRecipient)
            .where(
                and_(
                    NotificationRecipient.id == rid,
                    NotificationRecipient.user_id == _uuid(user_id),
                    NotificationRecipient.tenant_id == _uuid(tenant_id),
                )
            )
            .values(**values)
        )
        await session.commit()
        return (result.rowcount or 0) > 0


def _inbox_item(
    recipient: NotificationRecipient,
    notification: Notification,
    *,
    locale: str = "en",
) -> dict:
    rendered = notification.to_dict()
    title, body = render_notification(notification, locale)
    rendered["title"] = title
    rendered["body"] = body
    return {
        "recipient_id": str(recipient.id),
        "status": recipient.status.value,
        "read_at": recipient.read_at.isoformat() if recipient.read_at else None,
        "dismissed_at": recipient.dismissed_at.isoformat() if recipient.dismissed_at else None,
        "notification": rendered,
    }
