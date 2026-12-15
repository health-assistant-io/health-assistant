"""Unified notification system — fan-out architecture.

Three tables separate the three concerns of a notification system:

* :class:`Notification` — the immutable **event** (one row per thing that
  happened). Carries content, source, clinical context, and the optional
  ``actions`` payload. ``patient_id`` / ``tenant_id`` are nullable so a
  system-wide or tenant-wide broadcast can be represented.
* :class:`NotificationRecipient` — the **inbox state**, one row per resolved
  human recipient. Owns the read/dismiss lifecycle. Indexed on
  ``(user_id, status)`` so "my unread inbox" is a single fast lookup.
* :class:`NotificationDelivery` — the **channel delivery log**, one row per
  (recipient, channel) attempt. Tracks pending/sent/delivered/failed per
  channel plus the error message, answering "was this delivered via push?".

:class:`NotificationTrigger` (scheduled/event rules) and
:class:`NotificationSubscription` (VAPID push subscriptions) are retained.
Biomarker/threshold rules live in :mod:`app.models.notification_rule`.
"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.models.base import (
    AuditMixin,
    Base,
    SystemScopeTenantMixin,
    TenantMixin,
    TimestampMixin,
    UUIDMixin,
)
from app.models.enums import (
    NotificationCategory,
    NotificationChannel,
    NotificationSeverity,
    NotificationSource,
    NotificationStatus,
    NotificationType,
    RecipientKind,
    RecipientStatus,
    TriggerType,
)


def _enum_values(enum_cls):
    """Persist the enum ``.value`` (not the member name) for enums whose
    value differs from its name (e.g. lowercase / symbolic values)."""
    return [e.value for e in enum_cls]


class NotificationTrigger(Base, UUIDMixin, SystemScopeTenantMixin, AuditMixin, TimestampMixin):
    """Defines when a scheduled/recurring/event notification should fire."""

    __tablename__ = "notification_triggers"

    patient_id = Column(
        UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    trigger_type = Column(Enum(TriggerType, values_callable=_enum_values), nullable=False)
    notification_type = Column(Enum(NotificationType, values_callable=_enum_values), nullable=False)

    # Configuration for the trigger
    # e.g., {"at": "2024-03-20T10:00:00", "repeat": "daily"}
    # or {"resource": "heart_rate", "operator": ">", "value": 100}
    config = Column(JSONB, nullable=False, default=dict)

    # The message template or dynamic data
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=True)

    enabled = Column(Boolean, default=True)
    last_triggered = Column(DateTime(timezone=True), nullable=True)
    next_trigger = Column(DateTime(timezone=True), nullable=True, index=True)

    # Reference to original resource (e.g. Medication ID, Examination ID)
    reference_id = Column(UUID(as_uuid=True), nullable=True, index=True)

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "patient_id": str(self.patient_id) if self.patient_id else None,
            "trigger_type": self.trigger_type.value,
            "notification_type": self.notification_type.value,
            "config": self.config,
            "title": self.title,
            "body": self.body,
            "enabled": self.enabled,
            "last_triggered": self.last_triggered.isoformat() if self.last_triggered else None,
            "next_trigger": self.next_trigger.isoformat() if self.next_trigger else None,
            "reference_id": str(self.reference_id) if self.reference_id else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Notification(Base, UUIDMixin, SystemScopeTenantMixin, TimestampMixin):
    """The immutable notification event (what happened).

    Fan-out targets live on :class:`NotificationRecipient`; per-channel
    delivery state on :class:`NotificationDelivery`.
    """

    __tablename__ = "notifications"

    # Clinical context (nullable so system/tenant broadcasts can exist)
    patient_id = Column(
        UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    trigger_id = Column(
        UUID(as_uuid=True),
        ForeignKey("notification_triggers.id", ondelete="SET NULL"),
        nullable=True,
    )
    communication_id = Column(
        UUID(as_uuid=True),
        ForeignKey("fhir_communications.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Origin + classification
    source = Column(
        Enum(NotificationSource, values_callable=_enum_values),
        nullable=False,
        index=True,
    )
    type = Column(Enum(NotificationType, values_callable=_enum_values), nullable=False, index=True)
    category = Column(
        Enum(NotificationCategory, values_callable=_enum_values),
        nullable=False,
        index=True,
    )
    severity = Column(
        Enum(NotificationSeverity, values_callable=_enum_values),
        default=NotificationSeverity.INFO,
        nullable=False,
    )

    # Content
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=True)

    # Dynamic payload: ``{"actions": [...], "link": "...", ...}``
    # ``actions`` shape: [{"id","label","type":"link|post","url"|"endpoint",
    #                       "method","style"}]
    payload = Column(JSONB, nullable=True, default=dict)

    # Originating reference (integration domain, agent session id, rule id,
    # biomarker_id, observation_id, ...).
    source_ref = Column(JSONB, nullable=True, default=dict)

    # The user account that triggered the emission, if any (system/agent
    # emissions leave this null).
    sender_user_id = Column(UUID(as_uuid=True), nullable=True, index=True)

    # Item 4 of integrations-sdk-improvements: digest collapsing.
    # When ``dedup_key`` is set, the partial unique index
    # ``uq_notification_dedup`` enforces one row per
    # ``(tenant_id, dedup_key)`` while the row's ``dedup_expires_at`` is
    # in the future. ``notification_service.emit`` consults these to
    # collapse repeated threshold / summary emissions into one inbox
    # entry inside the TTL window.
    dedup_key = Column(String(64), nullable=True, index=True)
    dedup_expires_at = Column(DateTime(timezone=True), nullable=True, index=True)

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "patient_id": str(self.patient_id) if self.patient_id else None,
            "trigger_id": str(self.trigger_id) if self.trigger_id else None,
            "communication_id": str(self.communication_id) if self.communication_id else None,
            "source": self.source.value,
            "type": self.type.value,
            "category": self.category.value,
            "severity": self.severity.value,
            "title": self.title,
            "body": self.body,
            "payload": self.payload,
            "source_ref": self.source_ref,
            "sender_user_id": str(self.sender_user_id) if self.sender_user_id else None,
            "tenant_id": str(self.tenant_id) if self.tenant_id else None,
            "dedup_key": getattr(self, "dedup_key", None),
            "dedup_expires_at": self.dedup_expires_at.isoformat()
            if getattr(self, "dedup_expires_at", None)
            else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class NotificationDedupClaim(Base, UUIDMixin, TenantMixin, TimestampMixin):
    """Durable dedupe claim for a ``(tenant_id, dedup_key)`` emission (W2.0c).

    The lookup-then-insert digest collapse in :func:`emit` is racy: two
    concurrent passes can both miss each other and insert twice. This row is
    the durable sent marker — one row per live key, claimed with
    ``INSERT … ON CONFLICT DO UPDATE … WHERE expires_at <= now()`` so exactly
    one writer wins and an expired window can be re-claimed. It carries ids
    only (no content); retention is transient — the owners purge expired rows
    on each scheduled pass.
    """

    __tablename__ = "notification_dedup_claims"

    dedup_key = Column(String(64), nullable=False)
    notification_id = Column(
        UUID(as_uuid=True),
        ForeignKey("notifications.id", ondelete="SET NULL"),
        nullable=True,
    )
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "dedup_key",
            name="uq_notification_dedup_claims_tenant_key",
        ),
    )


class NotificationRecipient(Base, UUIDMixin, SystemScopeTenantMixin, TimestampMixin):
    """Per-user inbox state for a notification (the fan-out result).

    One row per resolved human recipient. ``user_id`` is the delivery
    target (a login account). ``recipient_kind``/``recipient_ref`` retain
    the original target spec for traceability (e.g. "this user was
    targeted via PATIENT <id>").
    """

    __tablename__ = "notification_recipients"

    notification_id = Column(
        UUID(as_uuid=True),
        ForeignKey("notifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    recipient_kind = Column(Enum(RecipientKind, values_callable=_enum_values), nullable=False)
    recipient_ref = Column(UUID(as_uuid=True), nullable=True)

    status = Column(
        Enum(RecipientStatus, values_callable=_enum_values),
        default=RecipientStatus.UNREAD,
        nullable=False,
    )
    read_at = Column(DateTime(timezone=True), nullable=True)
    dismissed_at = Column(DateTime(timezone=True), nullable=True)

    notification = relationship("Notification", lazy="selectin", innerjoin=False)

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "notification_id": str(self.notification_id),
            "user_id": str(self.user_id),
            "recipient_kind": self.recipient_kind.value,
            "recipient_ref": str(self.recipient_ref) if self.recipient_ref else None,
            "status": self.status.value,
            "read_at": self.read_at.isoformat() if self.read_at else None,
            "dismissed_at": self.dismissed_at.isoformat() if self.dismissed_at else None,
            "tenant_id": str(self.tenant_id) if self.tenant_id else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class NotificationDelivery(Base, UUIDMixin, SystemScopeTenantMixin, TimestampMixin):
    """Per-recipient, per-channel delivery attempt log."""

    __tablename__ = "notification_deliveries"

    notification_id = Column(
        UUID(as_uuid=True),
        ForeignKey("notifications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel = Column(Enum(NotificationChannel, values_callable=_enum_values), nullable=False)
    status = Column(
        Enum(NotificationStatus, values_callable=_enum_values),
        default=NotificationStatus.PENDING,
        nullable=False,
    )

    attempted_at = Column(DateTime(timezone=True), nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    error = Column(Text, nullable=True)

    # Optional link to the NotificationSubscription used (push only).
    subscription_id = Column(
        UUID(as_uuid=True),
        ForeignKey("notification_subscriptions.id", ondelete="SET NULL"),
        nullable=True,
    )

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "notification_id": str(self.notification_id),
            "user_id": str(self.user_id),
            "channel": self.channel.value,
            "status": self.status.value,
            "attempted_at": self.attempted_at.isoformat() if self.attempted_at else None,
            "delivered_at": self.delivered_at.isoformat() if self.delivered_at else None,
            "error": self.error,
            "subscription_id": str(self.subscription_id) if self.subscription_id else None,
            "tenant_id": str(self.tenant_id) if self.tenant_id else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class NotificationSubscription(Base, UUIDMixin, TenantMixin, TimestampMixin):
    """Stores Web Push (VAPID) subscriptions for PWAs."""

    __tablename__ = "notification_subscriptions"

    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    device_id = Column(String(255), nullable=True)

    # Web Push Subscription JSON (endpoint, keys)
    subscription_data = Column(JSONB, nullable=False)

    user_agent = Column(String(512), nullable=True)
    is_active = Column(Boolean, default=True)

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "user_id": str(self.user_id),
            "device_id": self.device_id,
            "is_active": self.is_active,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class MobilePushTarget(Base, UUIDMixin, TenantMixin, TimestampMixin):
    """Per-device native push registration (UnifiedPush / FCM).

    Sibling to :class:`NotificationSubscription` (which holds Web Push / VAPID
    subscriptions for PWAs). Each row is one mobile device belonging to a
    user. The push dispatch task (``dispatch_mobile_push``) reads active rows
    for a recipient user and POSTs the notification payload to the device's
    endpoint.

    The ``(user_id, device_id)`` pair is unique — re-registering an existing
    device (e.g. after the user picks a new UnifiedPush distributor) upserts
    rather than duplicating. ``device_id`` is client-supplied (the mobile app
    generates a stable per-install id).
    """

    __tablename__ = "mobile_push_targets"

    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Client-supplied stable id (one per app install). Unique per user so the
    # (user_id, device_id) pair identifies a single device end-to-end.
    device_id = Column(String(255), nullable=False)

    # The integration instance that registered this endpoint. Delivery is by
    # owner (a user may have several integrations), but the challenge handshake
    # scopes a pending endpoint to exactly this instance so another leaked
    # bridge credential cannot confirm it. NULL for rows registered before
    # the challenge handshake existed — and after their integration is deleted:
    # SET NULL (not CASCADE) keeps the device reachable for the revocation
    # notice that must still be delivered to it.
    integration_id = Column(
        UUID(as_uuid=True),
        ForeignKey("user_integrations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Non-NULL while the endpoint is *pending*: the server pushed this one-time
    # challenge to ``endpoint_url`` and only a caller that received it can
    # confirm the endpoint. Confirmation clears it; delivery and
    # ``_has_push_subscription`` require it NULL.
    challenge_id = Column(String(64), nullable=True)

    # ``unifiedpush`` (HTTP POST to a user-chosen distributor endpoint) or
    # ``fcm`` (Firebase Cloud Messaging). Stored as a free-form string — the
    # dispatch task switches on it; we deliberately do NOT bind this to a
    # Python enum so future transports (APNs for iOS, MQTT, etc.) don't need
    # a migration.
    platform = Column(String(32), nullable=False)

    # UnifiedPush: the full distributor endpoint URL.
    # FCM: the registration token FCM gave the client.
    endpoint_url = Column(Text, nullable=False)

    # Optional Hybrid Encryption (RFC 9180) public key the client generated.
    # When present, the dispatch task encrypts the payload to this key before
    # POSTing — so the distributor never sees plaintext. NULL = plaintext
    # transport (acceptable only over HTTPS endpoints the user controls).
    encryption_pubkey = Column(Text, nullable=True)

    # App/client metadata for the "Where am I signed in" list.
    app_version = Column(String(64), nullable=True)
    user_agent = Column(String(512), nullable=True)
    # IANA zone the device schedules its local reminders in (W2 timezone
    # contract). The server uses it for this patient's reminder/escalation
    # occurrences when present; absent falls back to user → tenant → UTC.
    timezone = Column(String(64), nullable=True)

    is_active = Column(Boolean, default=True, nullable=False)
    # The app reports whether its local medication reminders are currently on.
    # False (the default, and what an older app that omits the field
    # registers) means the server must keep emitting medication reminders:
    # a bound device that schedules nothing must never create a silent gap.
    reminders_enabled = Column(
        Boolean,
        default=False,
        nullable=False,
        server_default="false",
    )
    last_seen_at = Column(
        DateTime(timezone=True),
        nullable=True,
    )

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "user_id": str(self.user_id),
            "device_id": self.device_id,
            "platform": self.platform,
            # Never echo the endpoint back in full — mask it so a listDevices
            # response can't be reused as a credential. The bridge returns
            # the masked form; the dispatch task reads the raw column.
            "endpoint_url": (self.endpoint_url[:12] + "…" if self.endpoint_url else None),
            "encryption_pubkey": ("set" if self.encryption_pubkey else None),
            "app_version": self.app_version,
            "user_agent": self.user_agent,
            "timezone": self.timezone,
            "is_active": self.is_active,
            "reminders_enabled": self.reminders_enabled,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


# Indices for performance
Index(
    "ix_notification_recipient_user_status",
    NotificationRecipient.user_id,
    NotificationRecipient.status,
)
Index(
    "ix_notification_recipient_tenant_status",
    NotificationRecipient.tenant_id,
    NotificationRecipient.status,
)
Index(
    "ix_notification_delivery_lookup",
    NotificationDelivery.notification_id,
    NotificationDelivery.channel,
)
Index(
    "ix_trigger_next_run",
    NotificationTrigger.next_trigger,
    NotificationTrigger.enabled,
)
# MobilePushTarget: dispatch lookup is by (user_id, is_active); the unique
# constraint on (user_id, device_id) makes re-registration an upsert.
Index(
    "ix_mobile_push_targets_user_active",
    MobilePushTarget.user_id,
    MobilePushTarget.is_active,
)
Index(
    "ix_mobile_push_targets_integration_challenge",
    MobilePushTarget.integration_id,
    MobilePushTarget.challenge_id,
)
UniqueConstraint(
    MobilePushTarget.user_id,
    MobilePushTarget.device_id,
)
