"""Backfill ``reading_id`` for existing blood-pressure pairs (BUG-013).

Rows written before the reading grouping shipped may carry a systolic and a
diastolic observation that were stored as two unrelated measurements, often
minutes apart. This script reports those clusters and, only with ``--apply``,
writes the shared ``reading_id`` and the single canonical timestamp.

It never deletes or merges a source row: both observations keep their values.
The write is reversible — the prior timestamp is recorded under
``meta_data["bp_reading_backfill"]`` and ``--revert`` restores it and clears the
reading id. The default is a dry run.

Run from ``backend/``:

    PYTHONPATH=. uv run python scripts/backfill_blood_pressure_reading_ids.py
    PYTHONPATH=. uv run python scripts/backfill_blood_pressure_reading_ids.py --apply
    PYTHONPATH=. uv run python scripts/backfill_blood_pressure_reading_ids.py --revert
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import or_, select
from sqlalchemy.orm.attributes import flag_modified

from app.core.database import AsyncSessionLocal
from app.models.fhir.patient import Observation
from app.services.biomarkers.blood_pressure import (
    BP_DIASTOLIC_CODE,
    BP_PANEL_CODE,
    BP_SYSTOLIC_CODE,
    READING_PAIR_WINDOW,
    blood_pressure_markers,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("backfill_blood_pressure_reading_ids")

_BACKFILL_KEY = "bp_reading_backfill"
_BP_CODES = (BP_SYSTOLIC_CODE, BP_DIASTOLIC_CODE, BP_PANEL_CODE)


def _blood_pressure_query():
    return select(Observation).where(
        or_(
            *(sa.cast(Observation.code, sa.Text).like(f"%{code}%") for code in _BP_CODES)
        )
    )


def _cluster(rows: list[Observation]) -> list[list[Observation]]:
    rows = [
        row
        for row in rows
        if row.effective_datetime is not None
        and row.patient_id is not None
        and getattr(row, "reading_id", None) is None
        and blood_pressure_markers(row)
    ]
    rows.sort(key=lambda row: (str(row.patient_id), row.effective_datetime))
    clusters: list[list[Observation]] = []
    index = 0
    while index < len(rows):
        anchor = rows[index].effective_datetime
        cluster = [rows[index]]
        markers = set(blood_pressure_markers(rows[index]))
        cursor = index + 1
        while cursor < len(rows):
            row = rows[cursor]
            if row.patient_id != rows[index].patient_id:
                break
            if abs(row.effective_datetime - anchor) > READING_PAIR_WINDOW:
                break
            cluster.append(row)
            markers |= blood_pressure_markers(row)
            cursor += 1
        if {"systolic", "diastolic"} <= markers:
            clusters.append(cluster)
        index = cursor
    return clusters


def _prior_timestamp(row: Observation) -> str | None:
    value = row.effective_datetime
    return value.isoformat() if value is not None else None


def _apply(cluster: list[Observation]) -> None:
    reading_id = uuid.uuid4()
    canonical = min(row.effective_datetime for row in cluster)
    for row in cluster:
        meta = dict(row.meta_data or {})
        if _BACKFILL_KEY not in meta:
            meta[_BACKFILL_KEY] = {
                "reading_id_before": str(row.reading_id) if row.reading_id else None,
                "effective_datetime_before": _prior_timestamp(row),
            }
            row.meta_data = meta
            flag_modified(row, "meta_data")
        row.reading_id = reading_id
        row.effective_datetime = canonical


def _revert(row: Observation) -> None:
    meta = dict(row.meta_data or {})
    prior = meta.pop(_BACKFILL_KEY, None)
    if prior is None:
        return
    before = prior.get("effective_datetime_before")
    if isinstance(before, str):
        row.effective_datetime = datetime.fromisoformat(before)
    row.reading_id = None
    row.meta_data = meta or None
    flag_modified(row, "meta_data")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="write the grouping")
    parser.add_argument("--revert", action="store_true", help="undo a prior --apply")
    parser.add_argument("--limit", type=int, default=20, help="sample rows to print")
    args = parser.parse_args()
    if args.apply and args.revert:
        parser.error("--apply and --revert are mutually exclusive")

    async with AsyncSessionLocal() as db:
        rows = (await db.execute(_blood_pressure_query())).scalars().all()

        if args.revert:
            reverted = 0
            for row in rows:
                if isinstance(row.meta_data, dict) and _BACKFILL_KEY in row.meta_data:
                    _revert(row)
                    reverted += 1
            await db.commit()
            logger.info("Reverted %d row(s) written by this backfill.", reverted)
            return 0

        clusters = _cluster(rows)
        logger.info(
            "Scanned %d blood-pressure observation(s); found %d ungrouped reading(s).",
            len(rows),
            len(clusters),
        )
        for cluster in clusters[: args.limit]:
            canonical = min(row.effective_datetime for row in cluster)
            values = [
                row.value_quantity.get("value") if row.value_quantity else None
                for row in cluster
            ]
            logger.info(
                "  patient=%s rows=%d canonical=%s values=%s",
                cluster[0].patient_id,
                len(cluster),
                canonical.isoformat(),
                values,
            )

        if not args.apply:
            logger.info("Dry run — no rows were changed. Re-run with --apply to write.")
            return 0

        for cluster in clusters:
            _apply(cluster)
        await db.commit()
        logger.info("Applied grouping to %d reading(s); both source rows kept.", len(clusters))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
