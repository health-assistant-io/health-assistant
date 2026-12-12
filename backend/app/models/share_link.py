"""Share-link records for the frozen visit-summary artifact (W3.4 / W3.0.10).

A link is a **snapshot**, not a live view: ``snapshot_html`` is rendered at
creation and served verbatim afterwards. The public route never re-renders and
never reads a clinical table. Only hashes are stored:

* ``token_hash`` — SHA-256 of the 32-byte ``token_urlsafe`` token delivered in
  the URL fragment. The raw token is returned once and never persisted.
* ``passcode_hash`` — bcrypt (a deliberately slow KDF) of the 6/8-digit code.
  The code is returned once and never persisted.

``max_attempts`` is the lifetime cap (20); ``window_attempts`` counts failures
inside the current rolling hour, capped at 5. Both counters live on the row so
the lockout is global per link, not a per-IP limiter that degrades open.

Retention: ``record`` — a link is an accountable owner artifact; revoked and
expired rows stay so the owner can see the status, and are erased with the
patient/tenant (or immediately with the integration that minted them, which
revokes them in the same transaction).
"""

import enum

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDMixin


class ShareLinkStatus(enum.StrEnum):
    """The persisted lifecycle state. ``expired``/``locked`` are derived."""

    ACTIVE = "active"
    REVOKED = "revoked"


SHARE_LINK_STATUSES = tuple(member.value for member in ShareLinkStatus)
_STATUSES_IN = ", ".join(f"'{value}'" for value in SHARE_LINK_STATUSES)


class ShareLink(Base, UUIDMixin, TenantMixin, TimestampMixin):
    """One shareable visit-summary snapshot."""

    __tablename__ = "share_links"

    patient_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash = Column(String(64), nullable=False, unique=True)
    passcode_hash = Column(String(255), nullable=False)
    passcode_length = Column(Integer, nullable=False, server_default=text("6"))
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    status = Column(
        Enum(
            ShareLinkStatus,
            native_enum=False,
            values_callable=lambda obj: [member.value for member in obj],
            length=16,
            create_constraint=False,
        ),
        nullable=False,
        server_default=text(f"'{ShareLinkStatus.ACTIVE.value}'"),
    )
    created_by_user_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_by_integration_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("user_integrations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    snapshot_html = Column(Text, nullable=False)
    max_attempts = Column(Integer, nullable=False, server_default=text("20"))
    attempt_count = Column(Integer, nullable=False, server_default=text("0"))
    window_started_at = Column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    window_attempts = Column(Integer, nullable=False, server_default=text("0"))
    locked_until = Column(DateTime(timezone=True), nullable=True, index=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUSES_IN})", name="status_vocabulary"),
        CheckConstraint("max_attempts > 0", name="max_attempts_positive"),
        CheckConstraint("passcode_length IN (6, 8)", name="passcode_length_vocabulary"),
        CheckConstraint(
            "attempt_count >= 0 AND window_attempts >= 0",
            name="attempt_counts_non_negative",
        ),
    )
