"""Visit-summary cache and per-patient dirty watermark (W3.0.13 / W3.4).

Two tables back the deterministic visit summary:

* ``patient_summary_state`` — one row per patient carrying
  ``summary_dirty_at``. A database trigger on every summary source table
  (observations, examinations, documents, medications, allergies, vaccines,
  clinical events and their occurrences, and medication dose events) bumps it
  to ``now()`` on insert/update/delete, so a cache row older than its
  patient's watermark is never served.
* ``visit_summary_cache`` — the rendered artifact, keyed by
  ``(tenant_id, patient_id, since, format, narrative_version)`` and retained
  for 24 hours. Bytes live only in this row; there is no object-storage copy.

The summary itself is assembled deterministically by
:mod:`app.services.clinical.visit_summary_service`; no model call or
generated prose is involved. The cache row is invalidated immediately when a
patient grant is created, accepted, declined, revoked, updated or expires,
and lazily when it is older than 24 hours or older than the watermark.
"""

import enum

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDMixin


class SummaryFormat(enum.StrEnum):
    """The artifact formats the cache may store."""

    HTML = "html"
    PDF = "pdf"


SUMMARY_FORMATS = tuple(member.value for member in SummaryFormat)

#: Deterministic assembly contract version. It is part of the cache key so a
#: future change to the projection never serves an artifact produced by an
#: older shape.
SUMMARY_NARRATIVE_VERSION = "deterministic-v1"

_FORMATS_IN = ", ".join(f"'{value}'" for value in SUMMARY_FORMATS)


class PatientSummaryState(Base, TenantMixin, TimestampMixin):
    """The per-patient ``summary_dirty_at`` watermark.

    Retention: ``operational`` — bounded state that is meaningless once the
    patient is erased (the patient FK cascades).
    """

    __tablename__ = "patient_summary_state"

    patient_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        primary_key=True,
    )
    summary_dirty_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class VisitSummaryCache(Base, UUIDMixin, TenantMixin, TimestampMixin):
    """One rendered visit-summary artifact (HTML text or PDF bytes).

    Retention: ``transient`` — the row is prunable at any time and is deleted
    after 24 hours or when the patient's watermark moves past ``cached_at``.
    ``rendered_text`` and ``rendered_bytes`` are mutually exclusive by CHECK.
    """

    __tablename__ = "visit_summary_cache"

    patient_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("fhir_patients.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    since = Column(Date, nullable=False)
    format = Column(
        Enum(
            SummaryFormat,
            native_enum=False,
            values_callable=lambda obj: [member.value for member in obj],
            length=8,
            create_constraint=False,
        ),
        nullable=False,
    )
    narrative_version = Column(
        String(32),
        nullable=False,
        server_default=text(f"'{SUMMARY_NARRATIVE_VERSION}'"),
    )
    rendered_text = Column(Text, nullable=True)
    rendered_bytes = Column(LargeBinary, nullable=True)
    cached_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )

    __table_args__ = (
        CheckConstraint(f"format IN ({_FORMATS_IN})", name="format_vocabulary"),
        CheckConstraint(
            "(format = 'html' AND rendered_text IS NOT NULL AND rendered_bytes IS NULL) "
            "OR (format = 'pdf' AND rendered_bytes IS NOT NULL AND rendered_text IS NULL)",
            name="render_payload_matches_format",
        ),
        UniqueConstraint(
            "tenant_id",
            "patient_id",
            "since",
            "format",
            "narrative_version",
            name="uq_visit_summary_cache_key",
        ),
    )
