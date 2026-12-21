"""Neutral biomarker report availability registry.

Maps report identifiers to pure availability predicates over a definition's
``(code, slug)`` fields. No database, request, or patient context is involved,
so catalog serializers can compute ``available_reports`` without depending on
the analytics domain.
"""

from __future__ import annotations

from collections.abc import Callable

from app.services.analytics.cgm_family import CGM_REPORT_ID, is_cgm_family

ReportPredicate = Callable[[object, object], bool]

REPORT_DEFINITIONS: tuple[tuple[str, ReportPredicate], ...] = ((CGM_REPORT_ID, is_cgm_family),)


def available_reports_for(code: object, slug: object) -> list[str]:
    """Server-computed report identifiers available for a definition.

    Returns report ids in the order declared by :data:`REPORT_DEFINITIONS`.
    """
    return [report_id for report_id, predicate in REPORT_DEFINITIONS if predicate(code, slug)]
