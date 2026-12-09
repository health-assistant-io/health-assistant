"""Dry-run report: which stored observations the unit chokepoint would change.

BUG-008 left history as-is on purpose: rows written before the chokepoint may
carry ``normalized_value == raw_value`` (or a value normalized with the retired
``units.conversion_multiplier`` pair). This script reads only — it never writes.

Run from ``backend/`` with the dev DB configured:

    PYTHONPATH=. uv run python scripts/report_unit_normalization.py [--limit N]

For every numeric observation with a mapped biomarker it recomputes the
chokepoint outcome and prints counts plus a sample:

* ``would_convert``  — a declared conversion reaches the preferred unit;
* ``would_flag``     — no declared conversion; the row would be marked
  ``unit_unconverted`` and left unscored;
* ``unchanged``      — already in the preferred unit (or no preferred unit);
* ``already_flagged`` — carries the marker already.

Repairing history is a separate decision: the supported paths are
re-extraction of the examination (OCR rows) or restoring a corrected export, so
a before/after sample can be signed off first. If a targeted rewrite is ever
approved, it must be a new migration or script with its own downgrade/undo.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections import Counter

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.fhir.patient import Observation
from app.services.biomarkers.observation_normalizer import is_unit_unconverted
from app.services.biomarkers.unit_conversion import normalize_measurement

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("report_unit_normalization")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20, help="sample rows to print")
    args = parser.parse_args()

    counts: Counter[str] = Counter()
    samples: list[str] = []

    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Observation, BiomarkerDefinition)
                .join(BiomarkerDefinition, Observation.biomarker_id == BiomarkerDefinition.id)
                .where(Observation.value_quantity.is_not(None))
            )
        ).all()

        for obs, biomarker in rows:
            value_quantity = obs.value_quantity or {}
            if value_quantity.get("value") is None:
                continue
            if is_unit_unconverted(obs):
                counts["already_flagged"] += 1
                continue
            unit = value_quantity.get("unit") or value_quantity.get("code")
            preferred = getattr(getattr(biomarker, "preferred_unit", None), "symbol", None)
            measurement = normalize_measurement(
                value=float(value_quantity["value"]),
                unit=unit,
                preferred_unit=preferred,
                analyte=biomarker.slug,
            )
            if measurement.converted:
                counts["would_convert"] += 1
            elif measurement.reason is not None:
                counts["would_flag"] += 1
            else:
                counts["unchanged"] += 1
            if len(samples) < args.limit and (
                measurement.converted or measurement.reason is not None
            ):
                samples.append(
                    f"  obs {obs.id} biomarker={biomarker.slug} "
                    f"{value_quantity.get('value')} {unit} -> "
                    f"{measurement.value} {measurement.unit} "
                    f"({measurement.reason or 'converted'})"
                )

        logger.info("Scanned %d mapped numeric observation(s).", len(rows))
        for key in ("would_convert", "would_flag", "unchanged", "already_flagged"):
            logger.info("  %-15s %d", key, counts[key])
        if samples:
            logger.info("Sample:")
            for line in samples:
                logger.info(line)
        logger.info("Dry run — no rows were changed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
