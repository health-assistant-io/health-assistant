"""Inbound Withings adapters for the ``withings`` connector.

Measure-group, activity-summary and sleep adapters that ride the existing
mapping layer: the output is a plain FHIR R4 Observation dict which converts
through :func:`app.extensions.sdk.fhir.fhir_observation_to_create` — the same
ingest funnel every other connector uses — so the funnel owns the biomarker
mapping, the telemetry split, canonical units and device registration.

Mapping policy (closed, documented):

- only the measure types listed in :data:`MEASURE_TYPES` are mapped — each
  carries its LOINC code and UCUM unit, and the ingest funnel resolves the
  catalog ``BiomarkerDefinition`` from the LOINC code (the ``code.text``
  display seeds the auto-create path when the catalog has no definition yet);
- a measure of an **unmapped** type is still emitted (Withings system code, no
  text) so the funnel stores it raw and records the mapping gap — never
  dropped silently;
- height (type 4) is a static anthropometric, not a time series — it is
  excluded deliberately and counted, not gap-recorded on every group;
- Withings scales values as ``value * 10**unit`` (weight ``7950`` with
  ``unit=-2`` is ``79.5 kg``) — the adapter unscales before emitting.

Activity (``v2/measure``, ``action=getactivity``) maps the daily summary
fields to existing catalog conventions: ``steps`` → LOINC 41950-7 (count),
``distance`` → custom biomarker ``distance`` ("Distance", m), ``calories`` →
LOINC 41979-6 ("Calories Burned", kcal), ``totalcalories`` → custom
``total-calories`` ("Total Calories", kcal) and ``hr_average`` → LOINC 8867-4
("Heart rate", bpm). Other summary fields (activity intensity seconds,
elevation, HR zones/min/max) are counted in ``ignored_fields`` rather than
invented as catalog codes. Negative or non-finite mapped values are rejected
and counted in ``bad_fields``.

Sleep (``v2/sleep``, ``action=getsummary`` and ``action=get``): the summary
maps total sleep time → LOINC 93832-4 ("Sleep duration", h), the session's
sleep HR average → LOINC 8867-4 ("Heart rate", bpm) and sleep respiratory
rate average → LOINC 9279-1 ("Respiratory rate", breaths/min). **Unverified
vendor assumptions (see the connector's pull documentation):** the summary
field shape (``data.sleep_state.total_sleep_time``, ``data.sleep_hr.avg``,
``data.sleep_rr.avg``), that total sleep time is seconds, and that the series
``state`` codes are 0=awake, 1=light, 2=deep, 3=REM. The summary duration is
defensively guarded: negative values, values above :data:`MAX_PLAUSIBLE_SLEEP_SECONDS`
(24 h) and values exceeding the session wall span by more than
:data:`SLEEP_SPAN_TOLERANCE_SECONDS` are counted in ``bad_fields`` and not
emitted, so a seconds/minutes unit mismatch cannot silently write an
implausible duration. Valid stage intervals map to the seeded ``sleep-stage``
STATE biomarker (AWAKE/LIGHT/DEEP/REM on the app-owned
``urn:uuid:health-assistant:custom-state`` system). Per-stage duration is not
persisted as a quantity because the catalog defines ``sleep-stage`` as
categorical; total session duration carries the duration. Sleep score,
snoring and apnea fields have no catalog mapping and are counted in
``ignored_fields`` — no vocabulary is invented.

Every emitted row carries a stable ``id`` (Withings group/session/activity
identity + field) which the FHIR converter turns into ``external_id`` so a
replayed pull dedups and a corrected upstream value updates its row.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from typing import Any

#: A single inbound record larger than this is treated as hostile and
#: rejected before any mapping work (same bound as the FHIR client).
MAX_MEASUREGRP_JSON_CHARS = 400_000

#: Defensive sanity bound for the unverified sleep-duration unit assumption
#: (``total_sleep_time`` seconds): a summary longer than 24 h is a bad field.
MAX_PLAUSIBLE_SLEEP_SECONDS = 24 * 3600
#: Tolerance between reported sleep seconds and the session wall span
#: (startdate..enddate) before the duration is rejected as implausible.
SLEEP_SPAN_TOLERANCE_SECONDS = 3600
#: Defensive bound on the Withings measure ``unit`` decimal exponent
#: (``value * 10**unit``): a finite integer-valued exponent outside this
#: range (or a non-finite/non-integer one) is a bad measure.
MAX_MEASURE_UNIT_EXPONENT = 12

WITHINGS_CODE_SYSTEM = "https://wbsapi.withings.net/measure-types"
LOINC_SYSTEM = "http://loinc.org"
CUSTOM_BIOMARKER_SYSTEM = "urn:uuid:health-assistant:custom-biomarker"
CUSTOM_STATE_SYSTEM = "urn:uuid:health-assistant:custom-state"
UCUM_SYSTEM = "http://unitsofmeasure.org"

#: Withings measure type → (LOINC code, display, UCUM unit).
MEASURE_TYPES: dict[int, tuple[str, str, str]] = {
    1: ("29463-7", "Body weight", "kg"),
    6: ("41982-0", "Body fat percentage", "%"),
    9: ("8462-4", "Diastolic blood pressure", "mmHg"),
    10: ("8480-6", "Systolic blood pressure", "mmHg"),
    11: ("8867-4", "Heart rate", "bpm"),
    12: ("8310-5", "Body temperature", "°C"),
    54: ("59408-5", "Oxygen saturation", "%"),
    71: ("8310-5", "Body temperature", "°C"),
}

#: Static anthropometrics excluded on purpose (counted, never gap-recorded).
EXCLUDED_MEASURE_TYPES = frozenset({4})

#: Withings sleep series ``state`` code → (catalog state code, display).
SLEEP_STAGES: dict[int, tuple[str, str]] = {
    0: ("AWAKE", "Awake"),
    1: ("LIGHT", "Light sleep"),
    2: ("DEEP", "Deep sleep"),
    3: ("REM", "REM sleep"),
}

_SLEEP_STAGE_BY_NAME: dict[str, tuple[str, str]] = {
    "awake": SLEEP_STAGES[0],
    "light": SLEEP_STAGES[1],
    "light_sleep": SLEEP_STAGES[1],
    "deep": SLEEP_STAGES[2],
    "deep_sleep": SLEEP_STAGES[2],
    "rem": SLEEP_STAGES[3],
    "rem_sleep": SLEEP_STAGES[3],
}

ACTIVITY_FIELDS: tuple[tuple[tuple[str, ...], str, str, str, str, str, str], ...] = (
    (
        ("steps",),
        LOINC_SYSTEM,
        "41950-7",
        "Number of steps",
        "count",
        "count",
        "steps",
    ),
    (
        ("distance",),
        CUSTOM_BIOMARKER_SYSTEM,
        "distance",
        "Distance",
        "m",
        "m",
        "distance",
    ),
    (
        ("calories",),
        LOINC_SYSTEM,
        "41979-6",
        "Calories Burned",
        "kcal",
        "kcal",
        "calories",
    ),
    (
        ("totalcalories", "total_calories"),
        CUSTOM_BIOMARKER_SYSTEM,
        "total-calories",
        "Total Calories",
        "kcal",
        "kcal",
        "total_calories",
    ),
    (
        ("hr_average", "hr_avg"),
        LOINC_SYSTEM,
        "8867-4",
        "Heart rate",
        "bpm",
        "bpm",
        "hr_average",
    ),
)

_ACTIVITY_NON_FIELD_KEYS = frozenset({"date", "startdate", "enddate", "timezone", "data_fields"})


def measuregrp_is_hostile(grp: Any) -> str | None:
    """Typed rejection reason for a measure group the connector refuses to
    map: ``None`` acceptable, ``"wrong_type"`` when the entry is not a JSON
    object, ``"oversized"`` when its serialized form exceeds
    :data:`MAX_MEASUREGRP_JSON_CHARS`."""
    return record_is_hostile(grp)


def record_is_hostile(record: Any) -> str | None:
    """Typed rejection reason shared by measure, activity and sleep records."""
    if not isinstance(record, dict):
        return "wrong_type"
    if len(json.dumps(record, default=str)) > MAX_MEASUREGRP_JSON_CHARS:
        return "oversized"
    return None


def _group_datetime(grp: dict[str, Any]) -> datetime | None:
    """The measurement instant: the group's ``date`` epoch (UTC)."""
    date = grp.get("date")
    if not isinstance(date, (int, float)) or isinstance(date, bool):
        return None
    try:
        return datetime.fromtimestamp(int(date), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _unscaled_value(measure: dict[str, Any]) -> float | None:
    """``value * 10**unit`` with strict typing — a non-numeric value is a
    rejected measure, never a best-effort coercion.

    The exponent must be a finite integer-valued number in
    ``[-MAX_MEASURE_UNIT_EXPONENT, MAX_MEASURE_UNIT_EXPONENT]`` and the
    result must be finite; anything else (huge/NaN/inf/non-integer unit,
    overflowing value) returns ``None`` so the caller counts it as a bad
    measure instead of aborting the pull.
    """
    value = measure.get("value")
    unit = measure.get("unit", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(unit, bool) or not isinstance(unit, (int, float)):
        return None
    if isinstance(unit, float) and (not math.isfinite(unit) or not unit.is_integer()):
        return None
    exponent = int(unit)
    if abs(exponent) > MAX_MEASURE_UNIT_EXPONENT:
        return None
    try:
        unscaled = float(value) * (10.0**exponent)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(unscaled):
        return None
    return unscaled


def _finite_number(value: Any) -> float | None:
    """Strict numeric coercion: booleans, strings and non-finite floats are
    rejected rather than coerced."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _epoch_value(record: Any, key: str) -> int | None:
    if not isinstance(record, dict):
        return None
    raw = record.get(key)
    number = _finite_number(raw)
    if number is None:
        return None
    try:
        return int(number)
    except (OverflowError, ValueError):
        return None


def epoch_field(record: Any, *keys: str) -> int | None:
    """First parseable UTC epoch among ``keys`` (``None`` when absent/invalid)."""
    for key in keys:
        value = _epoch_value(record, key)
        if value is not None:
            return value
    return None


def _datetime_from_epoch(value: int) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _first_datetime(record: dict[str, Any], keys: tuple[str, ...]) -> datetime | None:
    epoch = epoch_field(record, *keys)
    return _datetime_from_epoch(epoch) if epoch is not None else None


def _measure_external_id(grp: dict[str, Any], index: int, mtype: int, effective_epoch: int) -> str:
    grpid = grp.get("grpid")
    if (
        isinstance(grpid, bool)
        or not isinstance(grpid, (int, str))
        or (isinstance(grpid, str) and not grpid.strip())
    ):
        grpid = None
    if grpid is not None:
        return f"withings-measure-{grpid}-{index}-{mtype}"
    created = group_created_epoch(grp)
    if created is not None:
        return f"withings-measure-{created}-{index}-{mtype}"
    return f"withings-measure-{effective_epoch}-{index}-{mtype}"


def _fhir_quantity(
    *,
    obs_id: str,
    code_system: str,
    code: str,
    display: str,
    patient_id: Any,
    effective: datetime,
    value: float,
    unit: str,
    unit_code: str | None = None,
    with_display: bool = True,
) -> dict[str, Any]:
    coding: dict[str, Any] = {"system": code_system, "code": code}
    if with_display:
        coding["display"] = display
    return {
        "resourceType": "Observation",
        "id": obs_id,
        "status": "final",
        "code": {"coding": [coding], "text": display},
        "subject": {"reference": f"Patient/{patient_id}"},
        "effectiveDateTime": effective.isoformat(),
        "valueQuantity": {
            "value": value,
            "unit": unit,
            "system": UCUM_SYSTEM,
            "code": unit_code or unit,
        },
    }


def measuregrp_to_observations(
    grp: dict[str, Any],
    *,
    patient_id: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One Withings measure group → FHIR Observation dicts + typed counters.

    Returns ``(observations, counters)``. Counters (all zero-initialized on
    a clean group): ``excluded_height``, ``unmapped``, ``bad_measures``. A
    group without a parseable date yields no observations (the caller sees
    an empty list) — time-attribution is not fabricatable.
    """
    counters = {"excluded_height": 0, "unmapped": 0, "bad_measures": 0}
    effective = _group_datetime(grp)
    if effective is None:
        counters["bad_measures"] += 1
        return [], counters
    measures = grp.get("measures")
    if not isinstance(measures, list):
        counters["bad_measures"] += 1
        return [], counters

    out: list[dict[str, Any]] = []
    for index, measure in enumerate(measures):
        if not isinstance(measure, dict):
            counters["bad_measures"] += 1
            continue
        mtype = measure.get("type")
        if isinstance(mtype, bool) or not isinstance(mtype, int):
            counters["bad_measures"] += 1
            continue
        value = _unscaled_value(measure)
        if value is None:
            counters["bad_measures"] += 1
            continue
        if mtype in EXCLUDED_MEASURE_TYPES:
            counters["excluded_height"] += 1
            continue
        obs_id = _measure_external_id(grp, index, mtype, int(effective.timestamp()))
        mapped = MEASURE_TYPES.get(mtype)
        if mapped is None:
            counters["unmapped"] += 1
            observation: dict[str, Any] = {
                "resourceType": "Observation",
                "id": obs_id,
                "status": "final",
                "code": {
                    "coding": [
                        {
                            "system": WITHINGS_CODE_SYSTEM,
                            "code": f"withings-measure-type-{mtype}",
                        }
                    ]
                },
                "subject": {"reference": f"Patient/{patient_id}"},
                "effectiveDateTime": effective.isoformat(),
                "valueQuantity": {"value": value},
            }
            out.append(observation)
            continue
        loinc, display, unit = mapped
        observation = _fhir_quantity(
            obs_id=obs_id,
            code_system=LOINC_SYSTEM,
            code=loinc,
            display=display,
            patient_id=patient_id,
            effective=effective,
            value=value,
            unit=unit,
        )
        out.append(observation)
    return out, counters


def _lookup_numeric(mapping: Any, keys: tuple[str, ...]) -> tuple[bool, float | None]:
    """Return ``(present, value_or_None)`` for the first present key."""
    if not isinstance(mapping, dict):
        return False, None
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return True, _finite_number(mapping[key])
    return False, None


def _sleep_stage(state: Any) -> tuple[str, str] | None:
    if isinstance(state, bool):
        return None
    if isinstance(state, int):
        return SLEEP_STAGES.get(state)
    if isinstance(state, float):
        if not math.isfinite(state) or not state.is_integer():
            return None
        return SLEEP_STAGES.get(int(state))
    if isinstance(state, str):
        key = state.strip().lower().replace(" ", "_")
        if key.isdigit():
            return SLEEP_STAGES.get(int(key))
        return _SLEEP_STAGE_BY_NAME.get(key)
    return None


def activity_record_to_observations(
    record: dict[str, Any],
    *,
    patient_id: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One Withings daily activity summary → FHIR Observation dicts.

    Counters: ``bad_records`` (no parseable date), ``bad_fields`` (a mapped
    field carried a non-numeric or negative value) and ``ignored_fields``
    (fields with no catalog mapping, counted rather than silently dropped).
    """
    counters = {"bad_records": 0, "bad_fields": 0, "ignored_fields": 0}
    if not isinstance(record, dict):
        counters["bad_records"] += 1
        return [], counters
    effective = _first_datetime(record, ("date", "startdate"))
    if effective is None:
        counters["bad_records"] += 1
        return [], counters
    ref = str(int(effective.timestamp()))
    base = f"withings-activity-{ref}"
    out: list[dict[str, Any]] = []
    used_keys: set[str] = set()
    for keys, system, code, display, unit, unit_code, suffix in ACTIVITY_FIELDS:
        present, value = _lookup_numeric(record, keys)
        used_keys.update(keys)
        if not present:
            continue
        if value is None or value < 0:
            counters["bad_fields"] += 1
            continue
        out.append(
            _fhir_quantity(
                obs_id=f"{base}:{suffix}",
                code_system=system,
                code=code,
                display=display,
                patient_id=patient_id,
                effective=effective,
                value=value,
                unit=unit,
                unit_code=unit_code,
            )
        )
    for key in record:
        if key in used_keys or key in _ACTIVITY_NON_FIELD_KEYS:
            continue
        counters["ignored_fields"] += 1
    return out, counters


def sleep_summary_to_observations(
    record: dict[str, Any],
    *,
    patient_id: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One Withings sleep summary → FHIR Observation dicts.

    Maps total sleep time (assumed seconds → hours, guarded against
    implausible values), sleep HR average and sleep respiratory-rate average.
    The summary's stage aggregates (when present) are not mapped as
    quantities: the catalog defines ``sleep-stage`` as the categorical STATE
    biomarker supplied by the series endpoint.
    """
    counters = {"bad_records": 0, "bad_fields": 0, "ignored_fields": 0}
    if not isinstance(record, dict):
        counters["bad_records"] += 1
        return [], counters
    effective = _first_datetime(record, ("enddate", "date", "startdate"))
    if effective is None:
        counters["bad_records"] += 1
        return [], counters
    data = record.get("data")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        counters["bad_fields"] += 1
        return [], counters

    start_epoch = epoch_field(record, "startdate")
    end_epoch = epoch_field(record, "enddate", "date") or start_epoch
    if start_epoch is not None and end_epoch is not None:
        ref = f"{start_epoch}-{end_epoch}"
    elif end_epoch is not None:
        ref = str(end_epoch)
    elif start_epoch is not None:
        ref = str(start_epoch)
    else:
        ref = str(int(effective.timestamp()))
    base = f"withings-sleep-{ref}"

    sleep_state = data.get("sleep_state")
    sleep_hr = data.get("sleep_hr")
    sleep_rr = data.get("sleep_rr")
    for value in (sleep_state, sleep_hr, sleep_rr):
        if value is not None and not isinstance(value, dict):
            counters["bad_fields"] += 1

    out: list[dict[str, Any]] = []
    duration_keys = (
        "total_sleep_time",
        "total_sleep_time_seconds",
        "total_sleep",
        "duration",
    )
    present, seconds = _lookup_numeric(sleep_state, duration_keys)
    if not present:
        present, seconds = _lookup_numeric(
            data,
            (
                "total_sleep_time",
                "total_sleep_time_seconds",
                "sleep_duration",
                "sleep_duration_seconds",
            ),
        )
    if present:
        implausible = seconds is None or seconds < 0 or seconds > MAX_PLAUSIBLE_SLEEP_SECONDS
        if not implausible and start_epoch is not None and end_epoch is not None:
            wall_span = end_epoch - start_epoch
            if wall_span > 0 and seconds > wall_span + SLEEP_SPAN_TOLERANCE_SECONDS:
                implausible = True
        if implausible:
            counters["bad_fields"] += 1
        else:
            out.append(
                _fhir_quantity(
                    obs_id=f"{base}:duration",
                    code_system=LOINC_SYSTEM,
                    code="93832-4",
                    display="Sleep duration",
                    patient_id=patient_id,
                    effective=effective,
                    value=seconds / 3600.0,
                    unit="h",
                    unit_code="h",
                )
            )

    present, hr_avg = _lookup_numeric(sleep_hr, ("avg", "average", "mean", "value", "hr_avg"))
    if not present:
        present, hr_avg = _lookup_numeric(data, ("hr_avg", "hr_average", "sleep_hr_avg"))
    if present:
        if hr_avg is None or hr_avg < 0:
            counters["bad_fields"] += 1
        else:
            out.append(
                _fhir_quantity(
                    obs_id=f"{base}:sleep_hr",
                    code_system=LOINC_SYSTEM,
                    code="8867-4",
                    display="Heart rate",
                    patient_id=patient_id,
                    effective=effective,
                    value=hr_avg,
                    unit="bpm",
                    unit_code="bpm",
                )
            )

    present, rr_avg = _lookup_numeric(sleep_rr, ("avg", "average", "mean", "value", "rr_avg"))
    if not present:
        present, rr_avg = _lookup_numeric(
            data,
            (
                "rr_avg",
                "rr_average",
                "respiratory_rate_avg",
                "respiratory_rate",
            ),
        )
    if present:
        if rr_avg is None or rr_avg < 0:
            counters["bad_fields"] += 1
        else:
            out.append(
                _fhir_quantity(
                    obs_id=f"{base}:sleep_rr",
                    code_system=LOINC_SYSTEM,
                    code="9279-1",
                    display="Respiratory rate",
                    patient_id=patient_id,
                    effective=effective,
                    value=rr_avg,
                    unit="breaths/min",
                    unit_code="{breaths}/min",
                )
            )

    accounted = {
        "sleep_state",
        "sleep_hr",
        "sleep_rr",
        "total_sleep_time",
        "total_sleep_time_seconds",
        "sleep_duration",
        "sleep_duration_seconds",
        "hr_avg",
        "hr_average",
        "sleep_hr_avg",
        "rr_avg",
        "rr_average",
        "respiratory_rate_avg",
        "respiratory_rate",
    }
    for key in data:
        if key not in accounted:
            counters["ignored_fields"] += 1
    if isinstance(sleep_state, dict):
        for key in sleep_state:
            if key not in duration_keys:
                counters["ignored_fields"] += 1
    if isinstance(sleep_hr, dict):
        for key in sleep_hr:
            if key not in {"avg", "average", "mean", "value", "hr_avg"}:
                counters["ignored_fields"] += 1
    if isinstance(sleep_rr, dict):
        for key in sleep_rr:
            if key not in {"avg", "average", "mean", "value", "rr_avg"}:
                counters["ignored_fields"] += 1
    return out, counters


def sleep_series_record_to_observations(
    record: dict[str, Any],
    *,
    patient_id: Any,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One Withings sleep-series interval → FHIR Observation dicts.

    The ``state`` interval becomes a categorical ``sleep-stage`` STATE
    observation on the interval start. Optional per-interval ``hr``/``rr``
    become heart-rate / respiratory-rate quantities.
    """
    counters = {"bad_records": 0, "bad_fields": 0, "unknown_state": 0, "ignored_fields": 0}
    if not isinstance(record, dict):
        counters["bad_records"] += 1
        return [], counters
    effective = _first_datetime(record, ("startdate", "date", "enddate"))
    if effective is None:
        counters["bad_records"] += 1
        return [], counters
    source: Any = record
    data = record.get("data")
    if isinstance(data, dict) and not any(key in record for key in ("state", "hr", "rr")):
        source = {**record, **data}

    start_epoch = epoch_field(record, "startdate")
    end_epoch = epoch_field(record, "enddate")
    date_epoch = epoch_field(record, "date")
    if start_epoch is not None and end_epoch is not None:
        ref = f"{start_epoch}-{end_epoch}"
    elif start_epoch is not None:
        ref = str(start_epoch)
    elif date_epoch is not None:
        ref = str(date_epoch)
    elif end_epoch is not None:
        ref = str(end_epoch)
    else:
        ref = str(int(effective.timestamp()))
    base = f"withings-sleep-series-{ref}"

    out: list[dict[str, Any]] = []
    state = source.get("state") if isinstance(source, dict) else None
    if state is not None:
        mapped = _sleep_stage(state)
        if mapped is None:
            counters["unknown_state"] += 1
        else:
            state_code, state_display = mapped
            out.append(
                {
                    "resourceType": "Observation",
                    "id": f"{base}:stage",
                    "status": "final",
                    "code": {
                        "coding": [
                            {
                                "system": CUSTOM_BIOMARKER_SYSTEM,
                                "code": "ha-sleep-stage",
                                "display": "Sleep Stage",
                            }
                        ],
                        "text": "Sleep Stage",
                    },
                    "subject": {"reference": f"Patient/{patient_id}"},
                    "effectiveDateTime": effective.isoformat(),
                    "valueCodeableConcept": {
                        "coding": [
                            {
                                "system": CUSTOM_STATE_SYSTEM,
                                "code": state_code,
                                "display": state_display,
                            }
                        ]
                    },
                }
            )

    if isinstance(source, dict):
        for field_name, obs_suffix, code, display, unit, unit_code in (
            ("hr", "hr", "8867-4", "Heart rate", "bpm", "bpm"),
            (
                "rr",
                "rr",
                "9279-1",
                "Respiratory rate",
                "breaths/min",
                "{breaths}/min",
            ),
        ):
            raw = source.get(field_name)
            if raw is None:
                continue
            value = _finite_number(raw)
            if value is None or value < 0:
                counters["bad_fields"] += 1
                continue
            out.append(
                _fhir_quantity(
                    obs_id=f"{base}:{obs_suffix}",
                    code_system=LOINC_SYSTEM,
                    code=code,
                    display=display,
                    patient_id=patient_id,
                    effective=effective,
                    value=value,
                    unit=unit,
                    unit_code=unit_code,
                )
            )
        mapped_keys = {"state", "hr", "rr"}
        for key in source:
            if key in mapped_keys or key in {
                "startdate",
                "enddate",
                "date",
                "timezone",
                "data",
                "data_fields",
            }:
                continue
            counters["ignored_fields"] += 1
    return out, counters


def group_created_epoch(grp: dict[str, Any]) -> int | None:
    """The group's ``created`` epoch — the Withings delta-sync key."""
    created = grp.get("created")
    if isinstance(created, bool) or not isinstance(created, (int, float)):
        return None
    return int(created)


__all__ = [
    "ACTIVITY_FIELDS",
    "CUSTOM_BIOMARKER_SYSTEM",
    "CUSTOM_STATE_SYSTEM",
    "EXCLUDED_MEASURE_TYPES",
    "LOINC_SYSTEM",
    "MAX_MEASUREGRP_JSON_CHARS",
    "MAX_PLAUSIBLE_SLEEP_SECONDS",
    "MEASURE_TYPES",
    "SLEEP_SPAN_TOLERANCE_SECONDS",
    "SLEEP_STAGES",
    "UCUM_SYSTEM",
    "WITHINGS_CODE_SYSTEM",
    "activity_record_to_observations",
    "epoch_field",
    "group_created_epoch",
    "measuregrp_is_hostile",
    "measuregrp_to_observations",
    "record_is_hostile",
    "sleep_series_record_to_observations",
    "sleep_summary_to_observations",
]
