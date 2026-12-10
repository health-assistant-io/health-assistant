"""Unit normalization for FHIR/OCR observations at the write chokepoint.

One place decides what a stored observation's numeric value means:

* ``value_quantity`` keeps the number in the biomarker catalog's preferred
  unit (what every chart and range comparison reads);
* ``raw_value`` / ``raw_unit_id`` keep the untouched lab/device value and its
  unit row, so provenance survives every conversion;
* ``lab_reference_range`` / ``reference_range`` bounds are converted with the
  same factor as the value — a printed range never drifts from the value it
  describes;
* when no declared conversion reaches the preferred unit, ``meta_data`` is
  marked ``unit_unconverted`` with a reason and ``normalized_value`` stays
  NULL. The analytics layer then refuses to score the row against a
  preferred-unit range instead of guessing (BUG-008).

Existing rows are never rewritten here: a row that already carries a
``normalized_value`` is trusted as history. Repairing old data is a separate,
reported operation (``scripts/report_unit_normalization.py``).
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import DetachedInstanceError

from app.models.biomarker_model import BiomarkerDefinition, Unit
from app.models.enums import BiomarkerValueType
from app.services.biomarkers.unit_conversion import (
    UNIT_UNCONVERTED,
    NormalizedMeasurement,
    normalize_measurement,
)

logger = logging.getLogger(__name__)


def is_unit_unconverted(observation: Any) -> bool:
    """True when the write chokepoint kept a raw unit it could not convert."""
    meta = getattr(observation, "meta_data", None)
    return bool(isinstance(meta, dict) and meta.get(UNIT_UNCONVERTED))


def preferred_unit_symbol(biomarker: BiomarkerDefinition | None) -> str | None:
    """The biomarker's preferred unit symbol (``None`` when unset).

    Tolerates a detached definition (the manual-entry path loads it in a short
    session): the relationship is read inside a guard and the caller's DB
    fallback resolves ``preferred_unit_id`` instead.
    """
    try:
        unit = getattr(biomarker, "preferred_unit", None)
    except DetachedInstanceError:
        return None
    symbol = getattr(unit, "symbol", None)
    return symbol if isinstance(symbol, str) and symbol else None


def _numeric_value(observation: Any, value_quantity: dict[str, Any]) -> float | None:
    raw = getattr(observation, "raw_value", None)
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    try:
        return float(value_quantity["value"])
    except (KeyError, TypeError, ValueError):
        return None


def _lab_range_bounds(observation: Any) -> tuple[float | None, float | None]:
    lab_range = getattr(observation, "lab_reference_range", None)
    if not isinstance(lab_range, dict):
        return None, None
    low = lab_range.get("min")
    high = lab_range.get("max")
    return low, high


async def _raw_unit_id(
    db: AsyncSession,
    symbol: str | None,
    cache: dict[str, Unit | None] | None,
) -> Any:
    if not symbol:
        return None
    key = symbol.lower()
    if cache is not None and key in cache:
        row = cache[key]
        return row.id if row is not None else None
    row = (await db.execute(select(Unit).where(func.lower(Unit.symbol) == key))).scalars().first()
    if cache is not None:
        cache[key] = row
    return row.id if row is not None else None


def _converted_lab_range(
    observation: Any,
    measurement: NormalizedMeasurement,
) -> dict[str, Any] | None:
    lab_range = getattr(observation, "lab_reference_range", None)
    if not isinstance(lab_range, dict):
        return lab_range
    if not measurement.converted:
        return lab_range
    converted = dict(lab_range)
    if "min" in converted:
        converted["min"] = measurement.low
    if "max" in converted:
        converted["max"] = measurement.high
    return converted


def _converted_fhir_range(
    observation: Any,
    measurement: NormalizedMeasurement,
) -> list[dict[str, Any]] | None:
    fhir_range = getattr(observation, "reference_range", None)
    if not isinstance(fhir_range, list) or not measurement.converted:
        return fhir_range
    converted: list[dict[str, Any]] = []
    for entry in fhir_range:
        if not isinstance(entry, dict):
            converted.append(entry)
            continue
        updated = dict(entry)
        for bound in ("low", "high"):
            bound_value = updated.get(bound)
            if not isinstance(bound_value, dict):
                continue
            if bound_value.get("value") is None:
                continue
            converted_bound = dict(bound_value)
            try:
                converted_bound["value"] = (
                    float(bound_value["value"]) * (measurement.multiplier) + measurement.offset
                )
            except (TypeError, ValueError):
                continue
            converted_bound["unit"] = measurement.unit
            converted_bound.pop("code", None)
            updated[bound] = converted_bound
        converted.append(updated)
    return converted


async def normalize_observation_units(
    db: AsyncSession,
    observation: Any,
    biomarker: BiomarkerDefinition | None,
    *,
    units_by_symbol: dict[str, Unit | None] | None = None,
) -> None:
    """Normalize one numeric observation to its biomarker's preferred unit.

    No-ops for STATE values, telemetry-routed biomarkers (the telemetry seam
    owns its own canonical/raw pair) and rows that already carry a
    ``normalized_value`` (history is not rewritten).
    """
    if biomarker is not None and getattr(biomarker, "value_type", None) == BiomarkerValueType.STATE:
        return
    if biomarker is not None and getattr(biomarker, "is_telemetry", False):
        return
    value_quantity = getattr(observation, "value_quantity", None)
    if not isinstance(value_quantity, dict) or value_quantity.get("value") is None:
        return
    if getattr(observation, "normalized_value", None) is not None:
        return

    source_unit = value_quantity.get("unit") or value_quantity.get("code")
    value = _numeric_value(observation, value_quantity)
    if value is None:
        return
    low, high = _lab_range_bounds(observation)

    preferred_unit = preferred_unit_symbol(biomarker)
    if preferred_unit is None and biomarker is not None:
        preferred_unit_id = getattr(biomarker, "preferred_unit_id", None)
        if preferred_unit_id is not None:
            unit_row = await db.get(Unit, preferred_unit_id)
            preferred_unit = getattr(unit_row, "symbol", None)

    measurement = normalize_measurement(
        value=value,
        unit=source_unit,
        preferred_unit=preferred_unit,
        analyte=getattr(biomarker, "slug", None),
        low=low,
        high=high,
    )

    observation.raw_value = value
    raw_unit_id = await _raw_unit_id(db, source_unit, units_by_symbol)
    if raw_unit_id is not None:
        observation.raw_unit_id = raw_unit_id

    if measurement.reason is None:
        if measurement.converted:
            observation.value_quantity = {
                **value_quantity,
                "value": measurement.value,
                "unit": measurement.unit,
                "code": measurement.unit,
            }
            observation.lab_reference_range = _converted_lab_range(observation, measurement)
            observation.reference_range = _converted_fhir_range(observation, measurement)
        observation.normalized_value = measurement.value
        return

    observation.normalized_value = None
    observation.relative_score = None
    observation.meta_data = {
        **(observation.meta_data or {}),
        UNIT_UNCONVERTED: True,
        "unit_unconverted_reason": measurement.reason,
        "unit_unconverted_source_unit": measurement.unit,
    }
    logger.info(
        "Observation unit not converted for biomarker %s: %s (%s)",
        getattr(biomarker, "slug", None),
        measurement.unit,
        measurement.reason,
    )
