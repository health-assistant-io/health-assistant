from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.coding_systems import get_coding_system
from app.models.enums import (
    CatalogRelationType,
    CatalogType,
    ClinicalEventStatus,
    ConceptKind,
    MetadataFieldType,
    ScheduleKind,
)
from app.schemas.biomarker import BiomarkerResponse
from app.schemas.concept import ConceptResponse


def _registered_or_none(value: str | None) -> str | None:
    """Normalize a coding-system reference to its registry id (or ``None``)."""
    if value is None:
        return value
    system = get_coding_system(value)
    if system is None:
        raise ValueError(f"{value!r} is not a registered coding system")
    return system.id


class EventObservationLinkBase(BaseModel):
    observation_id: UUID
    notes: str | None = None


class EventObservationLinkResponse(EventObservationLinkBase):
    id: UUID
    # Include some observation details if needed
    observation: dict[str, Any] | None = None

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# metadata_schema — typed descriptor for ClinicalEventType.metadata_schema.
#
# The JSONB column stores ``{"fields": [MetadataField, ...]}`` verbatim; this
# Pydantic model validates the shape on create/update (fail-loud: a bad seed
# or API payload raises instead of silently rendering nothing in the form).
# The response model keeps the raw ``Dict[str, Any]`` shape so the stored
# payload round-trips unchanged.
# ---------------------------------------------------------------------------


class MetadataField(BaseModel):
    """One field descriptor in a ``ClinicalEventType.metadata_schema``.

    The ``type`` discriminator drives the frontend renderer switch in
    ``DynamicMetadataForm`` (exhaustive — a missing branch is a TS compile
    error). ``CATALOG_SELECT`` fields declare which catalogs the picker may
    search (``catalogs``) and, when narrowed to concepts, which ``concept_kind``
    (e.g. ``examination_category``).
    """

    name: str
    label: str
    type: MetadataFieldType
    required: bool = False
    # Optional input placeholder for text/number fields (shown greyed when the
    # field is empty). Helps the user understand the field's scope without a
    # separate description.
    placeholder: str | None = None
    # CATALOG_SELECT only — which catalogs the picker may search.
    catalogs: list[CatalogType] | None = None
    # Only valid when catalogs == [CONCEPT]: narrows to one ConceptKind
    # (e.g. EVENT_CATEGORY, EXAMINATION_CATEGORY, SPECIALTY).
    concept_kind: ConceptKind | None = None
    # CATALOG_SELECT only — single vs multi selection.
    multi: bool = False
    # Optional: how the picked item relates to the event (semantic hint).
    relation: CatalogRelationType | None = None
    # NUMBER only — inclusive bounds.
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _validate_catalog_select_constraints(self) -> "MetadataField":
        # CATALOG_SELECT requires at least one catalog.
        if self.type == MetadataFieldType.CATALOG_SELECT and not self.catalogs:
            raise ValueError(
                "A 'catalog-select' field requires a non-empty 'catalogs' "
                'list (e.g. ["anatomy"] or ["concept"]).'
            )
        # concept_kind is only meaningful when the field picks from concepts.
        if self.concept_kind is not None and self.catalogs != [CatalogType.CONCEPT]:
            raise ValueError(
                "'concept_kind' may only be set when 'catalogs' is exactly "
                '["concept"] — a kind filter is meaningless for other '
                "catalogs."
            )
        # catalogs/relation/multi are silently ignored for non-catalog types;
        # we don't raise (a seed may carry harmless defaults) but they won't
        # render. Keeping this lenient avoids over-constraining authoring.
        return self


class MetadataSchema(BaseModel):
    """The typed top-level ``metadata_schema`` payload stored on a
    ``ClinicalEventType``."""

    fields: list[MetadataField]

    @field_validator("fields")
    @classmethod
    def _non_empty(cls, v: list[MetadataField]) -> list[MetadataField]:
        if not v:
            raise ValueError("metadata_schema.fields must contain at least one field")
        return v

    @field_validator("fields")
    @classmethod
    def _unique_field_names(cls, v: list[MetadataField]) -> list[MetadataField]:
        names = [f.name for f in v]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise ValueError(f"metadata_schema.fields has duplicate name(s): {sorted(dupes)}")
        return v


class ClinicalEventTypeBase(BaseModel):
    name: str
    slug: str
    description: str | None = None
    icon: dict[str, Any] | None = None
    color: str | None = None
    # Raw JSONB passthrough on output (round-trips the stored dict unchanged).
    # Input validation happens on ClinicalEventTypeCreate below.
    metadata_schema: dict[str, Any] | None = None
    severity_scale: dict[str, Any] | None = None
    phases: list[dict[str, Any]] | None = None
    milestones: list[dict[str, Any]] | None = None
    default_duration_days: int | None = None
    # Phase 8a: required (NOT NULL on the column). The seed loader falls back
    # to STATE when the seed JSON omits the field; every shipped seed already declares
    # one. The 422 fires on a missing/invalid value at the create-type endpoint.
    schedule_kind: ScheduleKind
    # Phase 8e: required (NOT NULL on the column). Every type must belong to
    # a category so the frontend's category-first picker can surface every
    # type. Use the system "general-event" concept for types that don't fit
    # a more specific specialty.
    category_concept_id: UUID


class ClinicalEventTypeCreate(ClinicalEventTypeBase):
    # Override to validate the metadata_schema shape on input (fail-loud).
    # model_dump() still yields a JSONB-compatible dict.
    metadata_schema: MetadataSchema | None = None


class ClinicalEventTypeResponse(ClinicalEventTypeBase):
    id: UUID
    tenant_id: UUID | None = None
    category_concept: ConceptResponse | None = None
    correlated_biomarkers: list[BiomarkerResponse] = []

    model_config = ConfigDict(from_attributes=True)


class EventExaminationLinkBase(BaseModel):
    examination_id: UUID
    reason: str | None = None


class EventExaminationLinkResponse(EventExaminationLinkBase):
    id: UUID
    examination_date: date | None = None

    model_config = ConfigDict(from_attributes=True)


class ClinicalEventBase(BaseModel):
    patient_id: UUID
    type_id: UUID | None = None
    status: ClinicalEventStatus = ClinicalEventStatus.ACTIVE
    title: str
    description: str | None = None
    onset_date: datetime | None = None
    resolved_date: datetime | None = None
    occurrences: list[dict[str, Any]] = Field(default_factory=list)
    event_metadata: dict[str, Any] = Field(default_factory=dict)
    coding_system: str | None = None
    code: str | None = None

    @field_validator("coding_system")
    @classmethod
    def _validate_coding_system(cls, value: str | None) -> str | None:
        return _registered_or_none(value)


class ClinicalEventCreate(ClinicalEventBase):
    examinations: list[EventExaminationLinkBase] | None = Field(default_factory=list)
    observations: list[EventObservationLinkBase] | None = Field(default_factory=list)
    # Integration dedup key (workstream B.2). The POST /clinical-events
    # endpoint ignores this on the wire — it's set by integration providers
    # on the objects they return from ``pull_clinical_events``, and the
    # integration-sync engine reads it off the payload when calling
    # ``clinical_event_service.create_event(..., source_integration_id=...)``.
    # ``source_integration_id`` is *not* on the schema — the engine always
    # supplies it (= the integration's own id), providers can't fake it.
    external_id: str | None = None


class ClinicalEventUpdate(BaseModel):
    type_id: UUID | None = None
    status: ClinicalEventStatus | None = None
    title: str | None = None
    description: str | None = None
    onset_date: datetime | None = None
    resolved_date: datetime | None = None
    occurrences: list[dict[str, Any]] | None = None
    event_metadata: dict[str, Any] | None = None
    coding_system: str | None = None
    code: str | None = None
    examinations: list[EventExaminationLinkBase] | None = None
    observations: list[EventObservationLinkBase] | None = None

    @field_validator("coding_system")
    @classmethod
    def _validate_coding_system(cls, value: str | None) -> str | None:
        return _registered_or_none(value)


class ClinicalEventResponse(ClinicalEventBase):
    id: UUID
    tenant_id: UUID
    type_details: ClinicalEventTypeResponse | None = None
    # Resolved rendering hint — populated by ClinicalEvent.to_dict() from the
    # type blueprint. Phase 8a: required (NOT NULL on the wire). A missing
    # value here is a backend bug, not an input-tolerance case.
    schedule_kind: ScheduleKind
    examinations: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    anatomy_links: list[dict[str, Any]] = []
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ClinicalEventOccurrenceCreate(BaseModel):
    """Payload for ``POST /clinical-events/{id}/occurrences``.

    ``occurred_at`` is required (an occurrence without a timestamp is meaningless
    and the column is NOT NULL). ``intensity`` is an optional 1..10 scale for
    pain-style journeys; ``severity`` is a free-text ordinal ('mild'/'moderate'/
    'severe'); ``anatomy_id`` optionally ties the episode to a body site.
    """

    occurred_at: datetime
    title: str | None = None
    severity: str | None = None
    intensity: int | None = Field(default=None, ge=1, le=10)
    notes: str | None = None
    anatomy_id: UUID | None = None
    metadata: dict[str, Any] | None = None


class EventAnatomyLinkCreate(BaseModel):
    """Payload for ``POST /clinical-events/{id}/link-anatomy``.

    ``relation_type`` distinguishes ``primary_site`` / ``radiates_to`` /
    ``referred_to`` (free-text; defaults to ``primary_site``).
    """

    anatomy_id: UUID
    relation_type: str | None = "primary_site"


class BiomarkerCorrelationCreate(BaseModel):
    """Payload for ``POST /clinical-events/types/{id}/biomarkers``.

    Binds a biomarker definition to an event type so the engine can recommend
    it for journeys of that type. ``correlation_type`` is free-text
    ('monitoring' / 'diagnostic'); defaults to 'monitoring'.
    """

    biomarker_id: UUID
    correlation_type: str = "monitoring"
    description: str | None = None
