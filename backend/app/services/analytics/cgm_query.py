"""Tenant/patient-scoped CGM analytics query service over stored observations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.biomarker_model import BiomarkerDefinition
from app.models.fhir.patient import Observation
from app.services.analytics.cgm import (
    CGM_DISCLAIMER,
    CGM_UNIT,
    build_cgm_summary,
    iso_utc,
    resolve_thresholds,
    resolve_timezone,
    resolve_window,
)
from app.services.analytics.cgm_family import (
    FALLBACK_CGM_CODES as FALLBACK_CODES,
)
from app.services.analytics.cgm_family import (
    FALLBACK_CGM_SLUGS as FALLBACK_SLUGS,
)
from app.services.analytics.cgm_family import (
    PRIMARY_CGM_CODES as PRIMARY_CODES,
)
from app.services.analytics.cgm_family import (
    PRIMARY_CGM_SLUGS as PRIMARY_SLUGS,
)
from app.services.analytics.cgm_family import (
    is_cgm_family,
    normalize_slug,
)

CGM_MAX_READINGS = 200_000


class CGMReadingLimitExceeded(Exception):
    """Raised when a window contains more glucose observations than the cap."""


class CGMQueryError(Exception):
    """Typed validation failure for CGM query parameters (code + message)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CGMQueryParams:
    """Validated window, timezone and thresholds for a CGM analytics query."""

    start: datetime
    end: datetime
    days: int
    timezone: str
    thresholds: dict[str, Any]


def resolve_cgm_query(
    *,
    start_date: Any = None,
    end_date: Any = None,
    days: Any = None,
    timezone: Any = "UTC",
    very_low: Any = None,
    low: Any = None,
    high: Any = None,
    very_high: Any = None,
    now: datetime | None = None,
) -> CGMQueryParams:
    """Validate CGM query parameters into window, timezone and thresholds."""
    try:
        start, end, window_days = resolve_window(start_date, end_date, days, now=now)
    except ValueError as exc:
        raise CGMQueryError("cgm_invalid_window", str(exc)) from None
    try:
        thresholds = resolve_thresholds(very_low, low, high, very_high)
    except ValueError as exc:
        raise CGMQueryError("cgm_invalid_thresholds", str(exc)) from None
    try:
        timezone_name, _ = resolve_timezone(timezone)
    except ValueError as exc:
        raise CGMQueryError("cgm_invalid_timezone", str(exc)) from None
    return CGMQueryParams(
        start=start,
        end=end,
        days=window_days,
        timezone=timezone_name,
        thresholds=thresholds,
    )


def _looks_like_code(value: str) -> bool:
    return any(char.isdigit() for char in value)


def _base_observation_conditions(tenant_id: str, patient_id: UUID, patient_ref: str) -> list[Any]:
    return [
        Observation.tenant_id == tenant_id,
        Observation.deleted_at.is_(None),
        or_(
            Observation.patient_id == patient_id,
            and_(
                Observation.patient_id.is_(None),
                Observation.subject["reference"].as_string() == f"Patient/{patient_ref}",
            ),
        ),
    ]


def _descriptor(definitions: list[BiomarkerDefinition]) -> dict[str, set]:
    ids = {definition.id for definition in definitions}
    codes = {definition.code for definition in definitions if definition.code}
    slugs = {definition.slug for definition in definitions if definition.slug}
    terms: set[str] = set()
    for definition in definitions:
        if definition.name and definition.name.strip():
            terms.add(definition.name.strip().lower())
        if definition.slug:
            terms.add(definition.slug.strip().lower())
        for alias in definition.aliases or []:
            if isinstance(alias, str) and alias.strip():
                terms.add(alias.strip().lower())
    return {"ids": ids, "codes": codes, "slugs": slugs, "terms": terms}


async def _visible_definitions(
    db: AsyncSession, tenant_id: str, condition: Any
) -> list[BiomarkerDefinition]:
    stmt = (
        select(BiomarkerDefinition)
        .where(
            or_(
                BiomarkerDefinition.tenant_id == tenant_id,
                BiomarkerDefinition.tenant_id.is_(None),
            ),
            condition,
        )
        .order_by(
            BiomarkerDefinition.tenant_id.is_(None),
            BiomarkerDefinition.created_at,
            BiomarkerDefinition.id,
        )
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


def _code_clauses(codes: set[str]) -> list[Any]:
    return [Observation.code["coding"].contains([{"code": code}]) for code in sorted(codes)]


async def _observations_exist(
    db: AsyncSession, base_conditions: list[Any], codes: tuple[str, ...] | set[str]
) -> bool:
    clauses = _code_clauses(set(codes))
    if not clauses:
        return False
    stmt = select(Observation.id).where(*base_conditions, or_(*clauses)).limit(1)
    result = await db.execute(stmt)
    return result.first() is not None


async def _resolve_source(
    db: AsyncSession,
    *,
    tenant_id: str,
    patient_id: UUID,
    patient_ref: str,
    biomarker_code: str | None,
) -> dict[str, set]:
    base_conditions = _base_observation_conditions(tenant_id, patient_id, patient_ref)
    resolved: dict[str, set] = {"ids": set(), "codes": set(), "slugs": set(), "terms": set()}

    if biomarker_code is not None and biomarker_code.strip():
        raw = biomarker_code.strip()
        lowered = raw.lower()
        normalized_slug = normalize_slug(raw)
        slug_keys = {lowered}
        if normalized_slug:
            slug_keys.add(normalized_slug)
        definitions = await _visible_definitions(
            db,
            tenant_id,
            or_(
                BiomarkerDefinition.code == raw,
                func.lower(BiomarkerDefinition.slug).in_(sorted(slug_keys)),
            ),
        )
        if definitions:
            if not any(
                is_cgm_family(definition.code, definition.slug) for definition in definitions
            ):
                raise CGMQueryError(
                    "cgm_biomarker_not_glucose",
                    "biomarker_code must resolve to a CGM-family glucose biomarker",
                )
        elif not is_cgm_family(raw, raw):
            raise CGMQueryError(
                "cgm_biomarker_not_glucose",
                "biomarker_code must select a CGM-family glucose code or slug",
            )
        resolved = _descriptor(definitions)
        if _looks_like_code(raw):
            resolved["codes"].add(raw)
        else:
            resolved["slugs"].add(lowered)
            resolved["terms"].add(lowered)
        return resolved

    primary_definitions = await _visible_definitions(
        db,
        tenant_id,
        or_(
            BiomarkerDefinition.code.in_(PRIMARY_CODES),
            func.lower(BiomarkerDefinition.slug).in_(PRIMARY_SLUGS),
        ),
    )
    if primary_definitions:
        return _descriptor(primary_definitions)
    if await _observations_exist(db, base_conditions, PRIMARY_CODES):
        return {
            "ids": set(),
            "codes": set(PRIMARY_CODES),
            "slugs": set(),
            "terms": set(),
        }

    fallback_definitions = await _visible_definitions(
        db,
        tenant_id,
        or_(
            BiomarkerDefinition.code.in_(FALLBACK_CODES),
            func.lower(BiomarkerDefinition.slug).in_(FALLBACK_SLUGS),
        ),
    )
    if fallback_definitions:
        return _descriptor(fallback_definitions)
    if await _observations_exist(db, base_conditions, FALLBACK_CODES):
        return {
            "ids": set(),
            "codes": set(FALLBACK_CODES),
            "slugs": set(),
            "terms": set(),
        }
    return resolved


def _source_clauses(source: dict[str, set]) -> list[Any]:
    clauses: list[Any] = []
    if source["ids"]:
        clauses.append(Observation.biomarker_id.in_(sorted(source["ids"], key=str)))
    if source["codes"]:
        clauses.extend(_code_clauses(source["codes"]))
    if not source["ids"] and not source["codes"] and source["terms"]:
        clauses.append(
            and_(
                Observation.biomarker_id.is_(None),
                func.lower(Observation.code["text"].as_string()).in_(sorted(source["terms"])),
            )
        )
    return clauses


async def get_cgm_analytics(
    db: AsyncSession,
    *,
    tenant_id: str,
    patient_id: UUID,
    patient_ref: str | None = None,
    start: datetime,
    end: datetime,
    days_in_window: int,
    timezone_name: str = "UTC",
    biomarker_code: str | None = None,
    thresholds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Query scoped glucose observations and assemble the API response."""
    reference = patient_ref or str(patient_id)
    source = await _resolve_source(
        db,
        tenant_id=tenant_id,
        patient_id=patient_id,
        patient_ref=reference,
        biomarker_code=biomarker_code,
    )
    base_conditions = _base_observation_conditions(tenant_id, patient_id, reference)
    clauses = _source_clauses(source)

    rows: list[Any] = []
    null_timestamp_count = 0
    if clauses:
        stmt = (
            select(Observation.value_quantity, Observation.effective_datetime)
            .where(
                *base_conditions,
                Observation.effective_datetime >= start,
                Observation.effective_datetime <= end,
                or_(*clauses),
            )
            .order_by(Observation.effective_datetime.asc(), Observation.id.asc())
            .limit(CGM_MAX_READINGS + 1)
        )
        rows = list((await db.execute(stmt)).all())
        if len(rows) > CGM_MAX_READINGS:
            raise CGMReadingLimitExceeded(
                f"window contains more than {CGM_MAX_READINGS} glucose readings"
            )
        null_stmt = (
            select(func.count())
            .select_from(Observation)
            .where(
                *base_conditions,
                Observation.effective_datetime.is_(None),
                or_(*clauses),
            )
        )
        null_timestamp_count = int((await db.execute(null_stmt)).scalar_one() or 0)

    readings = []
    for value_quantity, effective_datetime in rows:
        if isinstance(value_quantity, dict):
            value = value_quantity.get("value")
            unit = value_quantity.get("unit") or value_quantity.get("code")
        else:
            value = None
            unit = None
        readings.append(
            {
                "value": value,
                "unit": unit,
                "effective_datetime": effective_datetime,
            }
        )

    summary = build_cgm_summary(
        readings,
        window_start=start,
        window_end=end,
        days_in_window=days_in_window,
        timezone=timezone_name,
        thresholds=thresholds,
        null_timestamp_readings=null_timestamp_count,
    )
    quality = summary["quality"]
    return {
        "schemaVersion": 1,
        "patientId": str(patient_id),
        "window": {
            "start": iso_utc(start),
            "end": iso_utc(end),
            "days": days_in_window,
            "timezone": quality["timezone"],
        },
        "source": {
            "biomarkerCodes": sorted(source["codes"]),
            "biomarkerSlugs": sorted(source["slugs"]),
            "readings": quality["readings"],
            "skippedReadings": quality["skippedReadings"],
            "firstReadingAt": quality["firstReadingAt"],
            "lastReadingAt": quality["lastReadingAt"],
        },
        "unit": CGM_UNIT,
        "thresholds": summary["thresholds"],
        "metrics": summary["metrics"],
        "agp": summary["agp"],
        "quality": quality,
        "disclaimer": CGM_DISCLAIMER,
    }
