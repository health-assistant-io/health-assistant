"""A registered non-enum coding system survives pack -> apply -> export -> API.

Plan 80 §5.15 / P2.7: MONDO is a registry row, not an ``CodingSystem`` enum
member.  An anatomy item carrying ``standard_system: "mondo"`` and a biomarker
carrying ``coding_system: "rxnorm"`` must be **stored** (not silently NULLed by
an enum coercion), **exported** with the same registry id, and **read back**
through the REST API without response-validation errors.

Real Postgres: the pack is applied through :class:`SeedPackApplier` (the same
lane the bundled source uses), then a fresh session exports the rows, then the
HTTP endpoints serialize them.
"""

from __future__ import annotations

import hashlib
import json
import uuid

import pytest
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.core.seed_pack.manifest import PACK_SCHEMA_VERSION, parse_pack
from app.models.anatomy_model import AnatomyStructure
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import SeedRunStatus
from app.models.seed_source_model import (
    SeedImportRun,
    SeedImportRunItem,
    SeedSource,
    SeedSourceVersion,
)
from app.services.seed.applier import PackApplication, SeedPackApplier
from app.services.seed.seed_export_service import SeedExportService
from tests.seed_lane import make_source_version, provenance_for


def _build_pack(files: dict[str, dict], *, pack_id: str):
    """Build a validated in-memory pack from per-file JSON documents."""
    manifest = {
        "id": pack_id,
        "schema_version": PACK_SCHEMA_VERSION,
        "version": "1.0.0",
        "license": "CC0-1.0",
        "scope": "system",
        "priority": 100,
        "item_files": [],
    }
    encoded: dict[str, bytes] = {}
    for filename, document in files.items():
        content = json.dumps(document, sort_keys=True, separators=(",", ":"))
        content_bytes = content.encode("utf-8")
        encoded[f"items/{filename}"] = content_bytes
        manifest["item_files"].append(
            {"path": f"items/{filename}", "sha256": hashlib.sha256(content_bytes).hexdigest()}
        )
    parsed, errors = parse_pack(manifest, encoded)
    assert parsed is not None, errors
    return parsed


async def _cleanup(version_id, source_id, anatomy_slug: str, bio_slug: str) -> None:
    """Remove the rows this test wrote (the session truncate only runs once)."""
    async with AsyncSessionLocal() as db:
        anatomy = (
            await db.execute(select(AnatomyStructure).where(AnatomyStructure.slug == anatomy_slug))
        ).scalar_one_or_none()
        if anatomy is not None:
            prov = await provenance_for(db, "anatomy", anatomy.id)
            if prov is not None:
                await db.delete(prov)
            await db.delete(anatomy)
        bio = (
            await db.execute(
                select(BiomarkerDefinition).where(BiomarkerDefinition.slug == bio_slug)
            )
        ).scalar_one_or_none()
        if bio is not None:
            prov = await provenance_for(db, "biomarker", bio.id)
            if prov is not None:
                await db.delete(prov)
            await db.delete(bio)
        runs = (
            (
                await db.execute(
                    select(SeedImportRun).where(SeedImportRun.source_version_id == version_id)
                )
            )
            .scalars()
            .all()
        )
        for run in runs:
            await db.execute(delete(SeedImportRunItem).where(SeedImportRunItem.run_id == run.id))
            await db.delete(run)
        version = await db.get(SeedSourceVersion, version_id)
        if version is not None:
            await db.delete(version)
        source = await db.get(SeedSource, source_id)
        if source is not None:
            await db.delete(source)
        await db.commit()


@pytest.mark.asyncio
async def test_registered_systems_apply_export_and_read(async_client, system_admin_headers):
    suffix = uuid.uuid4().hex[:8]
    anatomy_slug = f"mondo-probe-{suffix}"
    bio_slug = f"rxnorm-probe-{suffix}"

    pack = _build_pack(
        {
            "anatomy_structures.json": {
                "metadata": {"version": "1.0.0"},
                "items": [
                    {
                        "seed_key": f"anatomy:{anatomy_slug}",
                        "slug": anatomy_slug,
                        "name": "MONDO probe structure",
                        "standard_system": "mondo",
                        "standard_code": "MONDO:0000001",
                    }
                ],
            },
            "default_catalog.json": {
                "metadata": {"version": "1.0.0"},
                "units": [],
                "biomarkers": [
                    {
                        "seed_key": f"biomarker:{bio_slug}",
                        "slug": bio_slug,
                        "name": "RxNorm probe biomarker",
                        "coding_system": "rxnorm",
                        "code": "1234",
                    }
                ],
            },
        },
        pack_id=f"registry-probe-{suffix}",
    )

    async with AsyncSessionLocal() as db:
        source, version = await make_source_version(db, pack, uri=f"test://registry-probe-{suffix}")
    version_id, source_id = version.id, source.id

    try:
        outcome = await SeedPackApplier().apply(
            [PackApplication(source=source, version=version, pack=pack)]
        )
        assert outcome.ok, outcome.plan_docs
        assert outcome.statuses[version_id] is SeedRunStatus.OK

        async with AsyncSessionLocal() as db:
            # 1. Stored: the registry id (lowercase), never a coerced NULL.
            anatomy = (
                await db.execute(
                    select(AnatomyStructure).where(AnatomyStructure.slug == anatomy_slug)
                )
            ).scalar_one()
            assert anatomy.standard_system == "mondo"

            bio = (
                await db.execute(
                    select(BiomarkerDefinition).where(BiomarkerDefinition.slug == bio_slug)
                )
            ).scalar_one()
            assert bio.coding_system == "rxnorm"

            # 2. Exported: the same registry id round-trips.
            export = SeedExportService(db)
            anatomy_export = await export.export_anatomy_structures()
            anatomy_item = next(
                item for item in anatomy_export["items"] if item["slug"] == anatomy_slug
            )
            assert anatomy_item["standard_system"] == "mondo"

            catalog_export = await export.export_default_catalog()
            bio_item = next(
                item for item in catalog_export["biomarkers"] if item["slug"] == bio_slug
            )
            assert bio_item["coding_system"] == "rxnorm"

        # 3. Read through the API: response validation accepts the registry id.
        anatomy_res = await async_client.get(
            f"/api/v1/anatomy/{anatomy_slug}", headers=system_admin_headers
        )
        assert anatomy_res.status_code == 200, anatomy_res.text
        assert anatomy_res.json()["standard_system"] == "mondo"

        bio_res = await async_client.get("/api/v1/biomarkers/", headers=system_admin_headers)
        assert bio_res.status_code == 200, bio_res.text
        row = next(r for r in bio_res.json() if r["slug"] == bio_slug)
        assert row["coding_system"] == "rxnorm"
    finally:
        await _cleanup(version_id, source_id, anatomy_slug, bio_slug)
