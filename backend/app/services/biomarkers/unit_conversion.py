"""Canonical unit handling for telemetry ingest and the observation write path.

One normalization/aliasing table, one conversion table. Telemetry stores the
canonical measurement (``value``/``unit``) plus the untouched source
measurement (``raw_value``/``raw_unit``), so changing a conversion re-derives
the canonical pair from provenance instead of asking devices to re-send. The
observation write chokepoint (``app.services.biomarkers.observation_normalizer``)
uses the same tables so a lab result and a device reading cannot disagree about
what a unit means.

Conversions are deliberately explicit: a pair is converted only when the table
declares it — temperature, mass/length, mass concentration (``g/L`` ↔ ``g/dL``,
``mg/dL`` …), molar concentration (``mmol/L`` ↔ ``µmol/L`` ↔ ``nmol/L``), IU
concentration (``mIU/L`` ↔ ``µIU/mL``), and the mass↔molar pair for a named
analyte via its molar mass (``mg/dL`` ↔ ``mmol/L``, ``µg/mL`` ↔ ``nmol/L``).
Anything else keeps the source unit and reports why — guessing would silently
corrupt aggregation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_CANONICAL_ALIASES: dict[str, str] = {
    "bpm": "bpm",
    "beats/min": "bpm",
    "{beats}/min": "bpm",
    "count": "count",
    "steps": "count",
    "%": "%",
    "percent": "%",
    "c": "°C",
    "°c": "°C",
    "celsius": "°C",
    "f": "°F",
    "°f": "°F",
    "fahrenheit": "°F",
    "kg": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "lb": "lb",
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "km": "km",
    "kilometer": "km",
    "kilometers": "km",
    "mi": "mi",
    "mile": "mi",
    "miles": "mi",
    "m": "m",
    "meter": "m",
    "meters": "m",
    "cm": "cm",
    "centimeter": "cm",
    "centimeters": "cm",
    "in": "in",
    "inch": "in",
    "inches": "in",
    "mg/dl": "mg/dL",
    "mmol/l": "mmol/L",
    "g/dl": "g/dL",
    "g/l": "g/L",
    "mg/l": "mg/L",
    "mg/ml": "mg/mL",
    "g/ml": "g/mL",
    "µg/dl": "µg/dL",
    "ug/dl": "µg/dL",
    "mcg/dl": "µg/dL",
    "µg/l": "µg/L",
    "ug/l": "µg/L",
    "mcg/l": "µg/L",
    "µg/ml": "µg/mL",
    "ug/ml": "µg/mL",
    "mcg/ml": "µg/mL",
    "ng/ml": "ng/mL",
    "ng/dl": "ng/dL",
    "pg/ml": "pg/mL",
    "pg/dl": "pg/dL",
    "µmol/l": "µmol/L",
    "umol/l": "µmol/L",
    "nmol/l": "nmol/L",
    "pmol/l": "pmol/L",
    "mol/l": "mol/L",
    "miu/l": "mIU/L",
    "u/l": "U/L",
    "iu/l": "IU/L",
    "µiu/l": "µIU/L",
    "uiu/l": "µIU/L",
    "miu/ml": "mIU/mL",
    "iu/ml": "IU/mL",
    "µiu/ml": "µIU/mL",
    "uiu/ml": "µIU/mL",
    "10^9/l": "10^9/L",
    "10^12/l": "10^12/L",
}

#: (source unit, canonical unit) → (multiplier, offset): ``v * m + o``.
_LINEAR_CONVERSIONS: dict[tuple[str, str], tuple[float, float]] = {
    ("°F", "°C"): (5.0 / 9.0, -32.0 * 5.0 / 9.0),
    ("°C", "°F"): (9.0 / 5.0, 32.0),
    ("lb", "kg"): (0.45359237, 0.0),
    ("kg", "lb"): (1.0 / 0.45359237, 0.0),
    ("mi", "km"): (1.609344, 0.0),
    ("km", "mi"): (1.0 / 1.609344, 0.0),
    ("m", "cm"): (100.0, 0.0),
    ("cm", "m"): (0.01, 0.0),
    ("in", "cm"): (2.54, 0.0),
    ("cm", "in"): (1.0 / 2.54, 0.0),
    ("ft", "m"): (0.3048, 0.0),
    ("m", "ft"): (1.0 / 0.3048, 0.0),
}

#: Mass-concentration units → how many mg/L one unit is.
_MASS_CONCENTRATION_PER_L: dict[str, float] = {
    "mg/mL": 1000.0,
    "mg/L": 1.0,
    "mg/dL": 10.0,
    "g/mL": 1_000_000.0,
    "g/L": 1000.0,
    "g/dL": 10_000.0,
    "µg/mL": 1.0,
    "µg/L": 0.001,
    "µg/dL": 0.01,
    "ng/mL": 0.001,
    "ng/dL": 0.00001,
    "pg/mL": 0.000001,
    "pg/dL": 0.00000001,
}

#: Molar-concentration units → how many µmol/L one unit is.
_MOLAR_CONCENTRATION_PER_L: dict[str, float] = {
    "mol/L": 1_000_000.0,
    "mmol/L": 1000.0,
    "µmol/L": 1.0,
    "nmol/L": 0.001,
    "pmol/L": 0.000001,
}

#: IU-concentration units → how many IU/L one unit is.
_IU_CONCENTRATION_PER_L: dict[str, float] = {
    "IU/mL": 1000.0,
    "IU/L": 1.0,
    "mIU/mL": 1.0,
    "mIU/L": 0.001,
    "µIU/mL": 0.001,
    "µIU/L": 0.000001,
}

#: Molar mass (g/mol) per analyte family — required to cross between a mass
#: concentration and a molar concentration. Keyed by the biomarker slug stem so
#: ``cholesterol-total``/``cholesterol-hdl``/``cholesterol-ldl`` share one value.
_MOLAR_MASS_G_PER_MOL: dict[str, float] = {
    "glucose": 180.156,
    "cholesterol": 386.65,
    "triglycerides": 885.71,
    "creatinine": 113.12,
    "bilirubin": 584.66,
    "uric-acid": 168.11,
    "urea": 60.06,
    "calcium": 40.078,
    "iron": 55.845,
    "magnesium": 24.305,
    "phosphate": 94.97,
    "lactate": 90.08,
    "vitamin-d": 400.64,
    "vitamin-b12": 1355.37,
    "folate": 441.4,
    "testosterone": 288.42,
    "cortisol": 362.46,
    "thyroxine": 776.87,
    "triiodothyronine": 650.97,
}

#: Glucose mass↔molar conversion (molar mass 180.156 g/mol ÷ 10 = 18.0156,
#: scoped to the glucose family instead of every mg/dL measurement).
GLUCOSE_MGDL_PER_MMOLL = 180.156 / 10.0

#: Marker written into ``fhir_observations.meta_data`` when the chokepoint kept
#: the raw unit because no declared conversion reaches the preferred unit.
UNIT_UNCONVERTED = "unit_unconverted"


def normalize_unit(unit: str | None) -> str:
    """Normalize a unit symbol to its canonical spelling.

    Lower-cases, strips formatting noise (``^``, ``*``, parentheses), then
    resolves the alias table. Unknown symbols come back lower-cased so they
    still compare stably.
    """
    if not unit:
        return ""
    raw = unit.strip()
    lowered = raw.lower()
    if lowered in _CANONICAL_ALIASES:
        return _CANONICAL_ALIASES[lowered]
    compact = re.sub(r"[\s^*()]", "", lowered)
    if compact in _CANONICAL_ALIASES:
        return _CANONICAL_ALIASES[compact]
    if any(x in compact for x in ("109/l", "x109/l", "billion/l")):
        return "10^9/L"
    if any(x in compact for x in ("103/ul", "x103/ul", "106/ml", "x106/ml", "k/ul", "k/mm3")):
        return "10^9/L"
    if any(x in compact for x in ("1012/l", "x1012/l", "trillion/l")):
        return "10^12/L"
    if any(x in compact for x in ("106/ul", "x106/ul", "109/ml", "x109/ml", "m/ul")):
        return "10^12/L"
    if compact in {"g/dl", "gr/dl"}:
        return "g/dL"
    if compact in {"mg/dl", "mgr/dl"}:
        return "mg/dL"
    return compact


def units_are_compatible(unit1: str | None, unit2: str | None) -> bool:
    """Return True when two unit strings normalize to the same symbol."""
    if not unit1 or not unit2:
        return False
    return normalize_unit(unit1) == normalize_unit(unit2)


def resolve_analyte(slug: str | None) -> str | None:
    """Resolve a biomarker slug to its molar-mass family (``glucose-fasting`` → ``glucose``)."""
    if not slug:
        return None
    key = slug.strip().lower().replace("_", "-")
    best: str | None = None
    for alias in _MOLAR_MASS_G_PER_MOL:
        matches = key == alias or key.startswith(alias + "-") or key.endswith("-" + alias)
        if matches and (best is None or len(alias) > len(best)):
            best = alias
    return best


def _glucose_conversion(source: str, canonical: str) -> tuple[float, float] | None:
    if source == "mg/dL" and canonical == "mmol/L":
        return (1.0 / GLUCOSE_MGDL_PER_MMOLL, 0.0)
    if source == "mmol/L" and canonical == "mg/dL":
        return (GLUCOSE_MGDL_PER_MMOLL, 0.0)
    return None


def resolve_conversion(
    source: str, target: str, analyte: str | None = None
) -> tuple[float, float] | None:
    """Return ``(multiplier, offset)`` for ``source`` → ``target``, or None.

    Only declared pairs convert. Mass↔molar pairs additionally need the
    analyte's molar mass; without it the pair is undeclared (never guess).
    """
    if not source or not target or source == target:
        return None

    direct = _LINEAR_CONVERSIONS.get((source, target))
    if direct is not None:
        return direct

    analyte_key = resolve_analyte(analyte)
    if analyte_key == "glucose":
        glucose = _glucose_conversion(source, target)
        if glucose is not None:
            return glucose

    if source in _MASS_CONCENTRATION_PER_L and target in _MASS_CONCENTRATION_PER_L:
        return (_MASS_CONCENTRATION_PER_L[source] / _MASS_CONCENTRATION_PER_L[target], 0.0)
    if source in _MOLAR_CONCENTRATION_PER_L and target in _MOLAR_CONCENTRATION_PER_L:
        return (_MOLAR_CONCENTRATION_PER_L[source] / _MOLAR_CONCENTRATION_PER_L[target], 0.0)
    if source in _IU_CONCENTRATION_PER_L and target in _IU_CONCENTRATION_PER_L:
        return (_IU_CONCENTRATION_PER_L[source] / _IU_CONCENTRATION_PER_L[target], 0.0)

    molar_mass = _MOLAR_MASS_G_PER_MOL.get(analyte_key) if analyte_key else None
    if molar_mass and source in _MASS_CONCENTRATION_PER_L and target in _MOLAR_CONCENTRATION_PER_L:
        # mg/L / (g/mol) * 1000 = µmol/L.
        return (
            _MASS_CONCENTRATION_PER_L[source]
            * 1000.0
            / molar_mass
            / _MOLAR_CONCENTRATION_PER_L[target],
            0.0,
        )
    if molar_mass and source in _MOLAR_CONCENTRATION_PER_L and target in _MASS_CONCENTRATION_PER_L:
        return (
            _MOLAR_CONCENTRATION_PER_L[source]
            * molar_mass
            / 1000.0
            / _MASS_CONCENTRATION_PER_L[target],
            0.0,
        )
    return None


@dataclass(frozen=True)
class NormalizedMeasurement:
    """Outcome of normalizing one value (and its printed range) to a unit.

    ``reason`` is None when the units already matched or a declared conversion
    was applied. Otherwise it names why the source unit was kept:

    * ``missing_unit`` — no unit on the value and the catalog declares one;
    * ``analyte_unknown`` — mass↔molar pair without a known molar mass;
    * ``conversion_undeclared`` — the pair is not in any conversion table.
    """

    value: float | None
    unit: str | None
    low: float | None
    high: float | None
    converted: bool
    reason: str | None
    multiplier: float = 1.0
    offset: float = 0.0


def _display_unit(raw: str | None, canonical: str) -> str:
    """Keep the printed spelling for a symbol the tables do not know."""
    if not raw:
        return canonical
    stripped = raw.strip()
    if re.sub(r"[\s^*()]", "", stripped.lower()) == canonical:
        return stripped
    return canonical


def normalize_measurement(
    *,
    value: float | None,
    unit: str | None,
    preferred_unit: str | None,
    analyte: str | None = None,
    low: float | None = None,
    high: float | None = None,
) -> NormalizedMeasurement:
    """Convert ``value``/``low``/``high`` from ``unit`` to ``preferred_unit``.

    The same linear transformation is applied to the value and to both printed
    range bounds, so a range can never drift from the value it describes. The
    preferred unit is the biomarker catalog's unit; when it is absent there is
    no declared target and the raw measurement is returned unchanged.
    """
    source = normalize_unit(unit)
    target = normalize_unit(preferred_unit) if preferred_unit else ""

    if not source:
        return NormalizedMeasurement(
            value=value,
            unit=None,
            low=low,
            high=high,
            converted=False,
            reason="missing_unit" if target else None,
        )
    if not target or source == target:
        return NormalizedMeasurement(
            value=value,
            unit=_display_unit(unit, source),
            low=low,
            high=high,
            converted=False,
            reason=None,
        )

    conversion = resolve_conversion(source, target, analyte)
    if conversion is None:
        mass_to_molar = (
            source in _MASS_CONCENTRATION_PER_L and target in _MOLAR_CONCENTRATION_PER_L
        ) or (source in _MOLAR_CONCENTRATION_PER_L and target in _MASS_CONCENTRATION_PER_L)
        return NormalizedMeasurement(
            value=value,
            unit=_display_unit(unit, source),
            low=low,
            high=high,
            converted=False,
            reason="analyte_unknown" if mass_to_molar else "conversion_undeclared",
        )

    multiplier, offset = conversion

    def _apply(x: float | None) -> float | None:
        if x is None:
            return None
        return x * multiplier + offset

    return NormalizedMeasurement(
        value=_apply(value),
        unit=target,
        low=_apply(low),
        high=_apply(high),
        converted=True,
        reason=None,
        multiplier=multiplier,
        offset=offset,
    )


def canonicalize_measurement(
    *,
    slug: str | None,
    value: float,
    unit: str | None,
    preferred_unit: str | None,
) -> tuple[float, str | None]:
    """Return ``(canonical_value, canonical_unit)`` for one ingest row.

    ``preferred_unit`` is the biomarker definition's preferred unit symbol.
    When it is absent, or no declared conversion reaches it, the normalized
    source unit becomes canonical and the value is unchanged.
    """
    measurement = normalize_measurement(
        value=value,
        unit=unit,
        preferred_unit=preferred_unit,
        analyte=resolve_analyte(slug),
    )
    if measurement.reason is None:
        return measurement.value if measurement.value is not None else value, (
            measurement.unit or None
        )
    if measurement.reason == "missing_unit":
        return value, (normalize_unit(preferred_unit) or None)
    return value, (normalize_unit(unit) or None)
