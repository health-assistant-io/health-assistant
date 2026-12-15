"""Stratified biomarker reference-range resolution (audit B9 / F3).

``BiomarkerDefinition`` historically carried a single global
``reference_range_min``/``max``. That makes ``relative_score`` and the
status badge unreliable for anyone outside the "default" demographic — a
range normal for a 60-year-old female is not normal for a 25-year-old male.

The fix (audit B9) is a child table ``biomarker_reference_ranges`` holding
0..* ranges each scoped by sex / age window / unit (mirroring FHIR
``Observation.referenceRange`` with ``appliesTo`` + ``age``). This module
provides the resolution + scoring helpers consumed by the analytics/trends
path and the extraction pipeline.

Resolution order (one resolver for the API and the UI):

1. the observation's printed lab range (it describes that exact result);
2. the most-specific stratified catalog row whose sex / age-window / unit /
   ``applies_to`` constraints are satisfied by the patient;
3. the biomarker's global default range.

Sex is the patient's ``sex_at_birth``; the administrative ``gender`` is a
documented fallback only when sex-at-birth is unset. ``applies_to`` is honoured
against the active condition context (e.g. an active pregnancy journey), not
ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.biomarker_model import BiomarkerDefinition, BiomarkerReferenceRange


@dataclass(frozen=True)
class ResolvedRange:
    """A resolved reference range + where it came from (for debugging/UX)."""

    low: float | None
    high: float | None
    text: str | None = None
    # "lab"        = the observation's printed lab range;
    # "stratified" = matched a biomarker_reference_ranges row;
    # "default"    = fell back to the biomarker's global range.
    source: str = "default"
    # The stratified row / unit that produced the range, when applicable.
    reference_range_id: str | None = None
    unit_id: str | None = None
    unit_symbol: str | None = None
    applies_to: str | None = None

    @property
    def is_complete(self) -> bool:
        return self.low is not None and self.high is not None

    def to_dict(self) -> dict:
        """Wire shape exposed on observation/trends responses."""
        return {
            "min": self.low,
            "max": self.high,
            "text": self.text,
            "source": self.source,
            "reference_range_id": self.reference_range_id,
            "unit_id": self.unit_id,
            "unit": self.unit_symbol,
            "applies_to": self.applies_to,
        }


_HIGH_FLAGS = frozenset({"high", "h"})
_LOW_FLAGS = frozenset({"low", "l"})


def correct_one_sided_range(
    low: float | None,
    high: float | None,
    value: float | None,
    interpretation: str | None,
) -> tuple[float | None, float | None]:
    """Move an inverted one-sided reference bound to its correct side.

    One-sided convention (issue #159): a printed upper limit (``< X`` /
    ``≤ X``) is stored as ``high=X, low=None`` and a printed lower limit
    (``> X`` / ``≥ X``) as ``low=X, high=None`` — never the wrong side.
    A model can fill the wrong side, so when the lab's own
    ``interpretation`` flag AND the measured value both corroborate the
    inversion (High + low-only + value > low, or Low + high-only +
    value < high) the bound is moved to the other side.

    Two-sided ranges, absent ranges and ambiguous cases (no flag, no
    value, or value on the wrong side of the bound) come back untouched —
    bounds are corrected, never dropped.
    """
    if value is None or not interpretation:
        return low, high
    flag = interpretation.strip().lower()
    if low is not None and high is None and flag in _HIGH_FLAGS and value > low:
        return None, low
    if high is not None and low is None and flag in _LOW_FLAGS and value < high:
        return high, None
    return low, high


def range_status(value: float | None, low: float | None, high: float | None) -> str:
    """Normal/High/Low from a resolved range — mirrors the UI badge algorithm.

    Used by the trends response so the backend status and the frontend badge
    cannot disagree: both are a pure comparison against the same bounds.
    """
    if value is None:
        return "Normal"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "Normal"
    if low is not None and num < float(low):
        return "Low"
    if high is not None and num > float(high):
        return "High"
    return "Normal"


def compute_relative_score(
    value: float | None,
    low: float | None,
    high: float | None,
    interpretation: str | None = None,
) -> float | None:
    """Position of ``value`` within [low, high] as a clamped [0.0, 1.0] float.

    Returns ``0.5`` for an incomplete (one-sided) range, and ``None`` when
    there is no range at all. Mirrors the contract used by the OCR pipeline
    (``app.ai.pipeline.persistence``) and the integrations ``ObservationBuilder``
    so every write surface scores identically.

    When ``interpretation`` is provided (labs print High/H, Low/L), an
    inverted one-sided bound is first moved to its correct side via
    :func:`correct_one_sided_range` so callers can normalize the pair
    before persisting it. The score itself stays 0.5 for any one-sided
    range (correct or corrected) — the persisted range shape, not the
    score, is what carries the side information downstream — and
    correctly-sided ranges are never modified.
    """
    if value is None:
        return None
    low, high = correct_one_sided_range(low, high, value, interpretation)
    if low is not None and high is not None and high > low:
        return max(0.0, min(1.0, (value - low) / (high - low)))
    if low is not None or high is not None:
        return 0.5
    return None


_CONDITION_TAG_ALIASES = {"pregnancy": "pregnant", "breastfeeding": "lactating"}


def _normalize_tag(value) -> str | None:
    """Normalise an ``applies_to``/sex/condition tag for comparison."""
    if value is None:
        return None
    tag = str(getattr(value, "value", value)).strip().lower().replace("_", "-")
    if not tag:
        return None
    return _CONDITION_TAG_ALIASES.get(tag, tag)


def _as_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _bound_value(value) -> float | None:
    if isinstance(value, dict):
        return _as_float(value.get("value"))
    return _as_float(value)


def _parse_range_text(text: str) -> tuple[float | None, float | None, str | None]:
    """Parse a lab-printed textual range (``"4.5 - 6.0"``, ``"> 1.0"``)."""
    raw = text.strip()
    if not raw:
        return None, None, None
    match = re.match(r"^(-?\d+(?:\.\d+)?)\s*[-\u2013\u2014]\s*(-?\d+(?:\.\d+)?)$", raw)
    if match:
        return float(match.group(1)), float(match.group(2)), raw
    match = re.match(r"^[>\u2265]\s*(-?\d+(?:\.\d+)?)$", raw)
    if match:
        return float(match.group(1)), None, raw
    match = re.match(r"^[<\u2264]\s*(-?\d+(?:\.\d+)?)$", raw)
    if match:
        return None, float(match.group(1)), raw
    return None, None, raw


def coerce_reference_range(value) -> ResolvedRange | None:
    """Coerce a lab-printed range to bounds.

    Accepts the ORM ``lab_reference_range`` dict (``{"min": .., "max": ..}``),
    a FHIR ``referenceRange`` list, a single FHIR range entry, a
    ``{"low": {"value": ..}}`` dict, or a printed text range string.
    """
    if value is None:
        return None
    if isinstance(value, ResolvedRange):
        return value
    if isinstance(value, str):
        low, high, text = _parse_range_text(value)
        if low is None and high is None:
            return None
        return ResolvedRange(low=low, high=high, text=text, source="lab")
    if isinstance(value, (list, tuple)):
        if not value:
            return None
        return coerce_reference_range(value[0])
    if isinstance(value, dict):
        if "referenceRange" in value:
            return coerce_reference_range(value.get("referenceRange"))
        low = value.get("min")
        if low is None:
            low = value.get("low")
        high = value.get("max")
        if high is None:
            high = value.get("high")
        low = _bound_value(low)
        high = _bound_value(high)
        text = value.get("text") or value.get("displayText")
        if low is None and high is None:
            if not text:
                return None
            low, high, parsed = _parse_range_text(str(text))
            text = parsed or text
        return ResolvedRange(low=low, high=high, text=text, source="lab")
    return None


def lab_range_from_observation(observation) -> ResolvedRange | None:
    """The observation's printed lab range, if any (lab wins over catalog)."""
    lab = coerce_reference_range(getattr(observation, "lab_reference_range", None))
    if lab is not None and (lab.low is not None or lab.high is not None or lab.text):
        return lab
    return coerce_reference_range(getattr(observation, "reference_range", None))


def _applies_to_matches(applies_to, *, sex, age, conditions) -> bool:
    """Does the row's ``applies_to`` population tag match the patient context?

    NULL means the row is not condition-scoped. A condition tag matches when it
    is present in ``conditions`` (e.g. an active pregnancy journey → ``pregnant``);
    the sex tags (``male``/``female``) and the age tags (``pediatric``/``adult``)
    are derived from the patient context. Anything else requires an explicit
    condition, so a row is never applied to a population we cannot establish.
    """
    tag = _normalize_tag(applies_to)
    if tag is None:
        return True
    known = {c for c in (_normalize_tag(item) for item in conditions or ()) if c}
    if tag in known:
        return True
    if tag in {"male", "female"}:
        return _normalize_tag(sex) == tag
    if tag in {"pediatric", "paediatric", "child", "children"}:
        return age is not None and age < 18
    if tag == "adult":
        return age is not None and age >= 18
    return False


def _matches(row: BiomarkerReferenceRange, sex, age, unit_id, conditions=None) -> bool:
    """Does ``row`` apply to the given (sex, age, unit, condition) context?

    A NULL dimension on the row means "any value" for that axis. Conversely, a
    row that *constrains* a dimension only applies when the patient's value for
    that dimension is KNOWN and satisfies the constraint — an unknown patient
    age/sex/unit/condition cannot be assumed to fall inside a stratified
    window, so such rows do not match (and the resolver falls through to a
    less-specific row or the global range)."""
    row_sex = _normalize_tag(row.sex)
    if row_sex is not None and _normalize_tag(sex) != row_sex:
        return False
    if row.age_min is not None or row.age_max is not None:
        if age is None:
            return False
        if row.age_min is not None and age < row.age_min:
            return False
        if row.age_max is not None and age > row.age_max:
            return False
    if not _applies_to_matches(row.applies_to, sex=sex, age=age, conditions=conditions):
        return False
    return not (row.unit_id is not None and (unit_id is None or str(row.unit_id) != str(unit_id)))


def _specificity(row: BiomarkerReferenceRange) -> int:
    """Higher = more specific. Sex/unit/condition=1 each, bounded age window=2
    (both bounds) / 1 (single bound). Breaks ties toward the narrowest
    population."""
    score = 0
    if row.sex is not None:
        score += 1
    if row.unit_id is not None:
        score += 1
    if row.applies_to is not None:
        score += 1
    if row.age_min is not None:
        score += 1
    if row.age_max is not None:
        score += 1
    return score


def _pick_best(rows, sex, age, unit_id, conditions=None) -> BiomarkerReferenceRange | None:
    """Choose the most-specific applicable row, or None."""
    best: BiomarkerReferenceRange | None = None
    best_score = -1
    for row in rows:
        if not _matches(row, sex, age, unit_id, conditions):
            continue
        score = _specificity(row)
        if score > best_score:
            best, best_score = row, score
    return best


def pick_reference_range(
    biomarker: BiomarkerDefinition | None,
    rows,
    *,
    sex=None,
    age: float | None = None,
    unit_id=None,
    lab_range=None,
    conditions=None,
) -> ResolvedRange | None:
    """The single range resolver: lab printed → stratified catalog → default.

    Use this in hot paths (e.g. the analytics trends loop) where the
    biomarker's ``reference_ranges`` collection is already eager-loaded via
    ``lazy="selectin"`` — it avoids one query per biomarker. ``biomarker`` may
    be ``None`` when only a printed lab range is available (unmapped row).

    Args:
        biomarker: the definition (its global range is the default fallback).
        rows: the stratified ``biomarker_reference_ranges`` rows.
        sex: sex-at-birth (or its fallback) as a ``Gender``/string.
        age: patient age in years.
        unit_id: the unit the compared value is expressed in.
        lab_range: the observation's printed range (ORM dict / FHIR list).
        conditions: active population tags (e.g. ``{"pregnant"}``).
    """
    lab = coerce_reference_range(lab_range)
    if lab is not None and (lab.low is not None or lab.high is not None or lab.text):
        return replace(lab, unit_id=str(unit_id) if unit_id is not None else None)
    best = _pick_best(rows or [], sex, age, unit_id, conditions)
    if best is not None:
        return ResolvedRange(
            low=best.low,
            high=best.high,
            text=best.text,
            source="stratified",
            reference_range_id=str(best.id) if getattr(best, "id", None) else None,
            unit_id=str(best.unit_id) if getattr(best, "unit_id", None) else None,
            applies_to=best.applies_to,
        )
    if biomarker is not None and (
        biomarker.reference_range_min is not None or biomarker.reference_range_max is not None
    ):
        return ResolvedRange(
            low=biomarker.reference_range_min,
            high=biomarker.reference_range_max,
            source="default",
        )
    return None


async def resolve_reference_range(
    db: AsyncSession,
    biomarker: BiomarkerDefinition,
    *,
    sex=None,
    age: float | None = None,
    unit_id=None,
    lab_range=None,
    conditions=None,
) -> ResolvedRange | None:
    """Resolve the best reference range for ``biomarker`` given patient context.

    Loads the biomarker's stratified rows and picks the most-specific match.
    Falls back to the biomarker's global ``reference_range_min``/``max``
    when no stratified row applies, so callers get a range whenever the
    biomarker defines one.

    Returns a :class:`ResolvedRange`, or ``None`` if the biomarker has no
    range at all.
    """
    result = await db.execute(
        select(BiomarkerReferenceRange).where(BiomarkerReferenceRange.biomarker_id == biomarker.id)
    )
    rows = result.scalars().all()
    return pick_reference_range(
        biomarker,
        rows,
        sex=sex,
        age=age,
        unit_id=unit_id,
        lab_range=lab_range,
        conditions=conditions,
    )


def patient_sex(patient) -> object | None:
    """Sex used for range stratification: ``sex_at_birth``, else ``gender``.

    ``Patient.gender`` is the administrative FHIR gender and is not a clinical
    sex; ``sex_at_birth`` is the authoritative value when recorded. The
    administrative gender is a documented fallback only for patients whose
    sex-at-birth has not been captured yet.
    """
    if patient is None:
        return None
    return getattr(patient, "sex_at_birth", None) or getattr(patient, "gender", None)


def resolve_for_observation(
    observation,
    biomarker: BiomarkerDefinition | None,
    rows=None,
    *,
    patient=None,
    conditions=None,
) -> ResolvedRange | None:
    """Resolve one observation's range through the single resolver.

    The compared value is the normalized value when present, so a stratified
    unit-scoped row matches the biomarker's preferred unit; otherwise the raw
    unit is used. The printed lab range still wins because it is expressed in
    the observation's own (possibly converted) unit.
    """
    lab = lab_range_from_observation(observation)
    unit_id = getattr(observation, "raw_unit_id", None)
    if getattr(observation, "normalized_value", None) is not None and biomarker is not None:
        unit_id = getattr(biomarker, "preferred_unit_id", None) or unit_id
    resolved = pick_reference_range(
        biomarker,
        rows if rows is not None else (getattr(biomarker, "reference_ranges", None) or []),
        sex=patient_sex(patient),
        age=getattr(patient, "age", None) if patient is not None else None,
        unit_id=unit_id,
        lab_range=lab,
        conditions=conditions,
    )
    if resolved is None:
        return None
    unit_symbol = None
    value_quantity = getattr(observation, "value_quantity", None)
    if isinstance(value_quantity, dict):
        unit_symbol = value_quantity.get("unit")
    return replace(resolved, unit_symbol=unit_symbol or resolved.unit_symbol)


async def resolve_for_patient(
    db: AsyncSession,
    biomarker: BiomarkerDefinition,
    patient,
    *,
    unit_id=None,
    lab_range=None,
    conditions=None,
) -> ResolvedRange | None:
    """Convenience wrapper: derive sex/age from a ``Patient`` ORM row.

    ``patient`` may be ``None`` (→ unstratified resolution, falls back to the
    global range), which keeps call sites simple when the patient isn't loaded.
    """
    return await resolve_reference_range(
        db,
        biomarker,
        sex=patient_sex(patient),
        age=getattr(patient, "age", None) if patient is not None else None,
        unit_id=unit_id,
        lab_range=lab_range,
        conditions=conditions,
    )


async def active_condition_tags(db: AsyncSession, patient_ids, *, tenant_id=None) -> dict:
    """Active clinical-journey tags per patient, for ``applies_to`` matching.

    A row tagged ``pregnant`` only applies while the patient has an active
    ``pregnancy`` journey. Journeys are the system's canonical condition
    context; the event-type slug is the tag (``pregnancy`` normalises to
    ``pregnant`` so both spellings match).
    """
    from app.models.clinical_event import ClinicalEvent, ClinicalEventType
    from app.models.enums import ClinicalEventStatus

    ids = [pid for pid in patient_ids if pid is not None]
    if not ids:
        return {}
    result = await db.execute(
        select(ClinicalEvent.patient_id, ClinicalEventType.slug)
        .join(ClinicalEventType, ClinicalEvent.type_id == ClinicalEventType.id)
        .where(
            ClinicalEvent.patient_id.in_(ids),
            ClinicalEvent.status == ClinicalEventStatus.ACTIVE,
            *([ClinicalEvent.tenant_id == tenant_id] if tenant_id is not None else []),
        )
    )
    conditions: dict = {}
    for patient_id, slug in result.all():
        tag = _normalize_tag(slug)
        if tag:
            conditions.setdefault(patient_id, set()).add(tag)
    return conditions
