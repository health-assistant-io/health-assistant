"""Group blood-pressure observations into one reading (BUG-013).

A blood-pressure reading has two canonical shapes:

* one FHIR panel ``Observation`` (LOINC ``85354-9``) carrying the systolic and
  diastolic values in ``component[]`` (no top-level value), or
* two observations (``8480-6`` systolic / ``8462-4`` diastolic) written by a
  wearable or webhook.

The second shape used to be indistinguishable from two unrelated measurements:
the pair could keep two different timestamps and charts treated it as a
systolic point at 09:00 and a diastolic point at 09:05. This module gives the
rows of one reading a shared ``reading_id`` and one ``effective_datetime``.
**No row is merged or deleted** — both source rows keep their values.

The panel shape needs no grouping; :func:`app.services.analytics.trends`
derives the per-marker views from its components.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

#: LOINC codes for the two markers and their FHIR panel.
BP_PANEL_CODE = "85354-9"
BP_SYSTOLIC_CODE = "8480-6"
BP_DIASTOLIC_CODE = "8462-4"

#: Two marker rows closer together than this are one reading. Withings/webhook
#: pairs share their source timestamp; the window absorbs a clock skew between
#: the two rows without merging genuinely separate readings.
READING_PAIR_WINDOW = timedelta(minutes=15)

_MARKER_BY_CODE = {
    BP_SYSTOLIC_CODE: "systolic",
    BP_DIASTOLIC_CODE: "diastolic",
}

__all__ = [
    "BP_DIASTOLIC_CODE",
    "BP_PANEL_CODE",
    "BP_SYSTOLIC_CODE",
    "READING_PAIR_WINDOW",
    "blood_pressure_markers",
    "group_blood_pressure_readings",
]


def _coding_codes(concept: Any) -> list[str]:
    if not isinstance(concept, dict):
        return []
    codes: list[str] = []
    for coding in concept.get("coding") or []:
        if isinstance(coding, dict) and isinstance(coding.get("code"), str):
            codes.append(coding["code"])
    return codes


def blood_pressure_markers(obs: Any) -> frozenset[str]:
    """Which blood-pressure markers an observation carries.

    Returns a subset of ``{"systolic", "diastolic"}``. A panel observation
    carries both because its ``component[]`` holds the per-marker codings; a
    single-marker observation carries one. An unrelated observation is empty.
    """
    markers: set[str] = set()
    codes = _coding_codes(getattr(obs, "code", None))
    if BP_PANEL_CODE in codes:
        for component in getattr(obs, "component", None) or []:
            if not isinstance(component, dict):
                continue
            for code in _coding_codes(component.get("code")):
                marker = _MARKER_BY_CODE.get(code)
                if marker is not None:
                    markers.add(marker)
        return frozenset(markers)
    for code in codes:
        marker = _MARKER_BY_CODE.get(code)
        if marker is not None:
            markers.add(marker)
    return frozenset(markers)


def _sort_key(entry: tuple[Any, frozenset[str]]) -> tuple[str, datetime]:
    obs = entry[0]
    return str(getattr(obs, "patient_id", "")), obs.effective_datetime


def group_blood_pressure_readings(observations: list[Any]) -> int:
    """Assign one ``reading_id`` + timestamp to each blood-pressure reading.

    Mutates the given ORM observations in place and returns the number of
    readings grouped. Rows without a patient attribution or timestamp cannot be
    grouped and are left untouched; a lone systolic/diastolic row is not a
    reading and keeps ``reading_id`` NULL.
    """
    candidates = [
        (obs, blood_pressure_markers(obs))
        for obs in observations
        if getattr(obs, "effective_datetime", None) is not None
        and getattr(obs, "patient_id", None) is not None
    ]
    candidates = [entry for entry in candidates if entry[1]]
    if not candidates:
        return 0

    candidates.sort(key=_sort_key)
    grouped = 0
    index = 0
    while index < len(candidates):
        patient_id = candidates[index][0].patient_id
        anchor = candidates[index][0].effective_datetime
        cluster: list[tuple[Any, frozenset[str]]] = [candidates[index]]
        markers = set(candidates[index][1])
        cursor = index + 1
        while cursor < len(candidates):
            obs, row_markers = candidates[cursor]
            if obs.patient_id != patient_id:
                break
            if abs(obs.effective_datetime - anchor) > READING_PAIR_WINDOW:
                break
            # A row that adds no marker the cluster lacks is a second
            # measurement of a marker already present (e.g. two systolic rows
            # ten minutes apart): leave it for its own reading instead of
            # merging two measurements into one and losing the second.
            if not (row_markers - markers):
                break
            cluster.append(candidates[cursor])
            markers |= row_markers
            cursor += 1

        if {"systolic", "diastolic"} <= markers:
            reading_id = uuid.uuid4()
            canonical = min(entry[0].effective_datetime for entry in cluster)
            for obs, _row_markers in cluster:
                obs.reading_id = reading_id
                if obs.effective_datetime != canonical:
                    obs.effective_datetime = canonical
            grouped += 1

        index = cursor

    return grouped
