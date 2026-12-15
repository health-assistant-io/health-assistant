"""Default-catalog stage failures — the P1.8 install-smoke regression.

A pack whose ``default_catalog`` payload the typed ``CatalogImportPayload``
refuses (an extra biomarker field, e.g. the baked pack's ``system`` /
``attribution``) must:

* close the run ``failed`` (never ``ok``) and surface the stage error;
* write **no** provenance/run items for the rows the stage did not create;
* write no deferred refs for the failed stage and leave the pointer put;
* make the ``seed-admin apply --default``/``apply --pack`` CLI exit non-zero.

The good path stays intact: the same applier creates units + biomarkers and
records their provenance.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.catalog_identity import seed_key_uuid
from app.core.database import AsyncSessionLocal
from app.core.seed_pack.manifest import PACK_SCHEMA_VERSION, parse_pack
from app.models.biomarker_model import BiomarkerDefinition, Unit
from app.models.enums import (
    SeedItemAction,
    SeedItemState,
    SeedRunStatus,
)
from app.models.fhir.medication import Medication, MedicationCatalog
from app.models.fhir.patient import Gender, Patient
from app.models.seed_source_model import (
    SeedDeferredRef,
    SeedImportRun,
    SeedImportRunItem,
    SeedItemProvenance,
    SeedSource,
    SeedSourceVersion,
)
from app.models.user_model import Role
from app.services.seed import sources_service
from app.services.seed.applier import PackApplication, SeedPackApplier
from app.services.seed.concepts import _seed_edge_identity
from tests._auth_helpers import create_tenant
from tests.seed_lane import make_pack, make_source_version, provenance_for

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
async def db():
    async with AsyncSessionLocal() as session:
        yield session


def _pack(
    files: dict[str, dict],
    *,
    pack_id: str = "p2-pack",
    version: str = "1.0.0",
):
    """A validated system pack from ``{path: json-body}`` item files."""
    manifest = {
        "id": pack_id,
        "schema_version": PACK_SCHEMA_VERSION,
        "version": version,
        "license": "CC0-1.0",
        "scope": "system",
        "priority": 100,
        "item_files": [],
    }
    raw_files: dict[str, bytes] = {}
    for path, body in files.items():
        content = json.dumps(body, sort_keys=True).encode("utf-8")
        raw_files[path] = content
        manifest["item_files"].append({"path": path, "sha256": hashlib.sha256(content).hexdigest()})
    parsed, errors = parse_pack(manifest, raw_files)
    assert parsed is not None, errors
    return parsed


def _catalog_pack(
    *,
    units: list[dict] | None = None,
    biomarkers: list[dict] | None = None,
    pack_id: str = "p2-default-catalog",
    version: str = "1.0.0",
):
    """A validated pack carrying one ``default_catalog.json``."""
    return _pack(
        {
            "items/default_catalog.json": {
                "metadata": {"version": "1.0.0"},
                "units": units or [],
                "biomarkers": biomarkers or [],
            }
        },
        pack_id=pack_id,
        version=version,
    )


def _good_unit() -> dict:
    return {
        "seed_key": "unit:p2-good-unit",
        "symbol": "p2-good-unit",
        "name": "P2 good unit",
        "quantity_type": "OTHER",
    }


def _good_biomarker() -> dict:
    return {
        "seed_key": "biomarker:p2-good-biomarker",
        "slug": "p2-good-biomarker",
        "name": "P2 Good Biomarker",
    }


def _bad_biomarker() -> dict:
    """A biomarker with an extra field ``BiomarkerCreate`` forbids."""
    return {
        "seed_key": "biomarker:p2-bad-biomarker",
        "slug": "p2-bad-biomarker",
        "name": "P2 Bad Biomarker",
        "system": "loinc",
        "attribution": "baked-pack",
    }


async def _count(session, model, *filters) -> int:
    return (
        await session.execute(select(func.count()).select_from(model).where(*filters))
    ).scalar_one()


async def _purge_catalog_rows(session) -> None:
    """Remove the fixture's deterministic catalog rows (units + biomarkers)."""
    biomarker_id = seed_key_uuid("biomarker", "p2-good-biomarker")
    unit_id = seed_key_uuid("unit", "p2-good-unit")
    await session.execute(
        SeedItemProvenance.__table__.delete().where(
            SeedItemProvenance.entity_type == "biomarker",
            SeedItemProvenance.entity_id == biomarker_id,
        )
    )
    await session.execute(
        SeedItemProvenance.__table__.delete().where(
            SeedItemProvenance.entity_type == "unit", SeedItemProvenance.entity_id == unit_id
        )
    )
    await session.execute(
        BiomarkerDefinition.__table__.delete().where(BiomarkerDefinition.id == biomarker_id)
    )
    await session.execute(Unit.__table__.delete().where(Unit.id == unit_id))


async def _cleanup(session, *, version, source) -> None:
    runs = (
        (
            await session.execute(
                select(SeedImportRun).where(SeedImportRun.source_version_id == version.id)
            )
        )
        .scalars()
        .all()
    )
    for run in runs:
        await session.execute(
            SeedImportRunItem.__table__.delete().where(SeedImportRunItem.run_id == run.id)
        )
        await session.delete(run)
    await session.execute(
        SeedDeferredRef.__table__.delete().where(SeedDeferredRef.source_version_id == version.id)
    )
    await session.execute(
        SeedItemProvenance.__table__.delete().where(
            SeedItemProvenance.source_version_id == version.id
        )
    )
    await _purge_catalog_rows(session)
    await session.delete(version)
    await session.delete(source)
    await session.commit()


@pytest.mark.asyncio
async def test_bad_default_catalog_fails_run_without_orphan_provenance(db):
    """The P1.8 bad pack: validation refuses the payload → the stage writes
    nothing, the run is ``failed`` and no provenance/run items/deferred refs
    are recorded for rows that do not exist."""
    pack = _catalog_pack(units=[_good_unit()], biomarkers=[_bad_biomarker()])
    source, version = await make_source_version(db, pack, uri="test://p2-bad-catalog")

    outcome = await SeedPackApplier().apply(
        [PackApplication(source=source, version=version, pack=pack)]
    )
    try:
        assert outcome.statuses[version.id] is SeedRunStatus.FAILED, outcome.plan_docs
        assert outcome.ok is False
        run = await db.get(SeedImportRun, outcome.runs[version.id])
        assert run.status is SeedRunStatus.FAILED
        assert "default_catalog" in (run.error or "")
        assert "Extra inputs" in (run.error or ""), run.error
        assert outcome.stats[str(version.id)]["status"] == "failed"

        assert (
            await _count(
                db,
                SeedImportRunItem,
                SeedImportRunItem.run_id == outcome.runs[version.id],
            )
            == 0
        ), "no run items for rows the failed stage never created"
        assert (
            await _count(
                db,
                SeedItemProvenance,
                SeedItemProvenance.source_version_id == version.id,
            )
            == 0
        ), "no orphan provenance for the failed stage"
        assert (
            await _count(
                db,
                SeedDeferredRef,
                SeedDeferredRef.source_version_id == version.id,
            )
            == 0
        ), "a failed stage writes no deferred refs"

        await db.refresh(source)
        assert source.current_version_id is None, "a failed stage does not advance the pointer"
    finally:
        await _cleanup(db, version=version, source=source)


@pytest.mark.asyncio
async def test_good_default_catalog_creates_rows_and_provenance(db):
    """The good path: units + biomarkers land and both carry provenance."""
    pack = _catalog_pack(units=[_good_unit()], biomarkers=[_good_biomarker()])
    source, version = await make_source_version(db, pack, uri="test://p2-good-catalog")

    outcome = await SeedPackApplier().apply(
        [PackApplication(source=source, version=version, pack=pack)]
    )
    try:
        assert outcome.statuses[version.id] is SeedRunStatus.OK, outcome.plan_docs
        unit_id = seed_key_uuid("unit", "p2-good-unit")
        biomarker_id = seed_key_uuid("biomarker", "p2-good-biomarker")
        for entity_type, entity_id in (("unit", unit_id), ("biomarker", biomarker_id)):
            prov = (
                await db.execute(
                    select(SeedItemProvenance).where(
                        SeedItemProvenance.entity_type == entity_type,
                        SeedItemProvenance.entity_id == entity_id,
                    )
                )
            ).scalar_one_or_none()
            assert prov is not None, f"{entity_type} provenance missing"
            assert prov.source_version_id == version.id
        assert (
            await _count(
                db,
                SeedImportRunItem,
                SeedImportRunItem.run_id == outcome.runs[version.id],
            )
            == 2
        )
        await db.refresh(source)
        assert source.current_version_id == version.id
    finally:
        await _cleanup(db, version=version, source=source)


@pytest.mark.asyncio
async def test_uncreated_edge_is_not_recorded_as_provenance(db):
    """A planned edge the stage could not create (unresolved endpoint) is
    deferred, never recorded as an orphan provenance/run item."""
    pack = _pack(
        {
            "items/default_catalog.json": {
                "metadata": {"version": "1.0.0"},
                "units": [_good_unit()],
                "biomarkers": [_good_biomarker()],
            },
            "items/concept_edges.json": {
                "metadata": {"version": "1.0.0"},
                "items": [
                    {
                        "src_type": "biomarker",
                        "src_slug": "p2-good-biomarker",
                        "dst_type": "concept",
                        "dst_slug": "p2-missing-c",
                        "relation": "CORRELATES_WITH",
                    }
                ],
            },
        },
        pack_id="p2-orphan-edge",
    )
    source, version = await make_source_version(db, pack, uri="test://p2-orphan-edge")
    outcome = await SeedPackApplier().apply(
        [PackApplication(source=source, version=version, pack=pack)]
    )
    try:
        assert outcome.statuses[version.id] is SeedRunStatus.OK, outcome.plan_docs
        edge_id = _seed_edge_identity(
            ("biomarker", "p2-good-biomarker"),
            ("concept", "p2-missing-c"),
            "CORRELATES_WITH",
        )
        assert await provenance_for(db, "concept-edge", edge_id) is None
        assert (
            await _count(
                db,
                SeedImportRunItem,
                SeedImportRunItem.run_id == outcome.runs[version.id],
                SeedImportRunItem.entity_type == "concept-edge",
            )
            == 0
        ), "a planned edge the stage did not create has no run item"
        assert (
            await _count(
                db,
                SeedDeferredRef,
                SeedDeferredRef.source_version_id == version.id,
            )
            == 1
        ), "the unresolved endpoint is deferred, never silently skipped"
    finally:
        await _cleanup(db, version=version, source=source)


def _write_cli_pack(base: Path, *, pack_id: str, bad: bool) -> dict:
    body = {
        "metadata": {"version": "1.0.0"},
        "units": [_good_unit()],
        "biomarkers": [_bad_biomarker() if bad else _good_biomarker()],
    }
    content = json.dumps(body, sort_keys=True).encode("utf-8")
    items_dir = base / "items"
    items_dir.mkdir(parents=True, exist_ok=True)
    (items_dir / "default_catalog.json").write_bytes(content)
    manifest = {
        "id": pack_id,
        "schema_version": PACK_SCHEMA_VERSION,
        "version": "1.0.0",
        "license": "CC0-1.0",
        "scope": "system",
        "priority": 0,
        "description": "p2 default catalog CLI fixture",
        "role": "catalog",
        "item_files": [
            {"path": "items/default_catalog.json", "sha256": hashlib.sha256(content).hexdigest()}
        ],
    }
    (base / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    return manifest


def _cleanup_cli_source(uri: str) -> None:
    """Delete a CLI-created source through a plain sync connection.

    The CLI runs its own ``asyncio.run`` loop; reusing the app's pooled async
    engine from a second loop would bind a fresh query to a closed loop, so
    the teardown deliberately bypasses it.
    """
    import psycopg2

    from app.core.config import settings

    conn = psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        dbname=settings.POSTGRES_DB,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM seed_sources WHERE uri = %s", (uri,))
            row = cur.fetchone()
            if row is None:
                conn.commit()
                return
            source_id = row[0]
            cur.execute("SELECT id FROM seed_source_versions WHERE source_id = %s", (source_id,))
            version_ids = [r[0] for r in cur.fetchall()]
            for version_id in version_ids:
                cur.execute(
                    "DELETE FROM seed_import_run_items WHERE run_id IN "
                    "(SELECT id FROM seed_import_runs WHERE source_version_id = %s)",
                    (version_id,),
                )
                cur.execute(
                    "DELETE FROM seed_import_runs WHERE source_version_id = %s", (version_id,)
                )
                cur.execute(
                    "DELETE FROM seed_deferred_refs WHERE source_version_id = %s",
                    (version_id,),
                )
                cur.execute(
                    "DELETE FROM seed_item_provenance WHERE source_version_id = %s",
                    (version_id,),
                )
            cur.execute(
                "UPDATE seed_sources SET current_version_id = NULL WHERE id = %s", (source_id,)
            )
            cur.execute("DELETE FROM seed_source_versions WHERE source_id = %s", (source_id,))
            cur.execute("DELETE FROM seed_sources WHERE id = %s", (source_id,))
            biomarker_id = str(seed_key_uuid("biomarker", "p2-good-biomarker"))
            unit_id = str(seed_key_uuid("unit", "p2-good-unit"))
            cur.execute(
                "DELETE FROM seed_item_provenance WHERE "
                "(entity_type = 'biomarker' AND entity_id = %s) OR "
                "(entity_type = 'unit' AND entity_id = %s)",
                (biomarker_id, unit_id),
            )
            cur.execute("DELETE FROM biomarker_definitions WHERE id = %s", (biomarker_id,))
            cur.execute("DELETE FROM units WHERE id = %s", (unit_id,))
        conn.commit()
    finally:
        conn.close()


def _run_cli(args: list[str]) -> tuple[int, dict]:
    """Run the real CLI entrypoint in a subprocess (its own event loop)."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "DEBUG": "false"}
    result = subprocess.run(
        [sys.executable, str(BACKEND / "scripts" / "seed_admin.py"), *args],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    out = result.stdout.strip()
    try:
        payload = json.loads(out)
    except json.JSONDecodeError:
        marker = out.rfind("\n{")
        payload = json.loads(out[marker + 1 :]) if marker >= 0 else {}
    return result.returncode, payload


def test_cli_apply_pack_bad_default_catalog_exits_non_zero(tmp_path):
    """The CLI must not report ``applied``/exit zero when the stage failed."""
    pack_id = f"p2-bad-cli-{uuid.uuid4().hex[:8]}"
    _write_cli_pack(tmp_path / "pack", pack_id=pack_id, bad=True)
    uri = f"cli://seed-admin/{pack_id}"
    try:
        code, payload = _run_cli(["apply", "--pack", str(tmp_path / "pack"), "--json"])
    finally:
        _cleanup_cli_source(uri)
    assert code == 1, payload
    assert payload["status"] == "failed"
    assert payload["failed"] is True
    stage_errors = payload["stage_errors"] or {}
    assert any("default_catalog" in (entry.get("stages") or {}) for entry in stage_errors.values())
    assert any("default_catalog" in (entry.get("error") or "") for entry in stage_errors.values())
    assert next(iter(payload["statuses"].values())) == "failed"


def test_cli_apply_pack_good_default_catalog_exits_zero(tmp_path):
    """The same CLI path installs the good catalog and exits zero."""
    pack_id = f"p2-good-cli-{uuid.uuid4().hex[:8]}"
    _write_cli_pack(tmp_path / "pack", pack_id=pack_id, bad=False)
    uri = f"cli://seed-admin/{pack_id}"
    try:
        code, payload = _run_cli(["apply", "--pack", str(tmp_path / "pack"), "--json"])
    finally:
        _cleanup_cli_source(uri)
    assert code == 0, payload
    assert payload["status"] == "applied"
    assert next(iter(payload["statuses"].values())) == "ok"


def test_cli_apply_default_plan_prints_the_plan_and_installs_nothing(
    tmp_path, monkeypatch
):
    """``apply --default --plan`` is the UI preview: no catalog row is written."""
    import psycopg2

    from app.core.config import settings
    from app.services.seed.default_source import DEFAULT_SOURCE_URI

    _write_cli_pack(tmp_path / "bundle", pack_id=f"p2-plan-{uuid.uuid4().hex[:8]}", bad=False)
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    _cleanup_cli_source(DEFAULT_SOURCE_URI)
    try:
        code, payload = _run_cli(["apply", "--default", "--plan", "--json"])
        assert code == 0, payload
        assert payload["status"] == "preview"
        assert payload["plan"]["summary"]
        assert payload["version"]["status"] == "pending"
        assert payload["version"]["digest"]

        conn = psycopg2.connect(
            host=settings.POSTGRES_HOST,
            port=settings.POSTGRES_PORT,
            user=settings.POSTGRES_USER,
            password=settings.POSTGRES_PASSWORD,
            dbname=settings.POSTGRES_DB,
        )
        try:
            with conn.cursor() as cur:
                biomarker_id = str(seed_key_uuid("biomarker", "p2-good-biomarker"))
                unit_id = str(seed_key_uuid("unit", "p2-good-unit"))
                cur.execute(
                    "SELECT count(*) FROM biomarker_definitions WHERE id = %s",
                    (biomarker_id,),
                )
                assert cur.fetchone()[0] == 0, "the plan wrote a biomarker row"
                cur.execute("SELECT count(*) FROM units WHERE id = %s", (unit_id,))
                assert cur.fetchone()[0] == 0, "the plan wrote a unit row"
        finally:
            conn.close()
    finally:
        _cleanup_cli_source(DEFAULT_SOURCE_URI)


# -- install-default reports a failed apply (P1) -----------------------------


async def _delete_default_source_rows() -> None:
    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(SeedSource).where(SeedSource.kind == "default")))
            .scalars()
            .all()
        )
        for row in rows:
            await db.delete(row)
        await db.commit()


@pytest.mark.asyncio
async def test_install_default_failed_apply_is_a_typed_failure(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    """A baked pack the default_catalog stage refuses must not report installed."""
    await _delete_default_source_rows()
    _write_cli_pack(tmp_path / "bundle", pack_id="p2-bad-install", bad=True)
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    response = await async_client.post(
        "/api/v1/admin/seed-sources/install-default", headers=system_admin_headers
    )
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "APPLY_FAILED"
    assert "failed" in detail["message"]
    assert "statuses" in detail["message"]

    async with AsyncSessionLocal() as db:
        source = (
            await db.execute(select(SeedSource).where(SeedSource.kind == "default"))
        ).scalar_one()
        version = (
            await db.execute(
                select(SeedSourceVersion)
                .where(SeedSourceVersion.source_id == source.id)
                .order_by(SeedSourceVersion.created_at.desc())
                .limit(1)
            )
        ).scalar_one()
        run = (
            await db.execute(
                select(SeedImportRun)
                .where(
                    SeedImportRun.source_version_id == version.id,
                    SeedImportRun.mode == "apply",
                )
                .order_by(SeedImportRun.started_at.desc())
                .limit(1)
            )
        ).scalar_one()
        assert run.status is SeedRunStatus.FAILED

    await _delete_default_source_rows()


# -- retire keeps a patient-referenced row (P2) ------------------------------


@pytest.mark.asyncio
async def test_retire_source_keeps_a_patient_referenced_row(db):
    """The service's retire door applies the applier's patient-reference guard."""
    tenant_id = await create_tenant()
    patient = Patient(tenant_id=tenant_id, name=[{"text": "Retire Guard"}], gender=Gender.FEMALE)
    db.add(patient)
    await db.flush()

    key = f"retire-guard-med-{uuid.uuid4().hex[:8]}"
    pack = make_pack(
        {"medications.json": [{"seed_key": f"medication:{key}", "name": "Retire Guard Med"}]},
        pack_id=f"retire-guard-{key}",
        version="1.0.0",
    )
    source, version = await make_source_version(db, pack, uri=f"test://retire-guard-{key}")
    outcome = await SeedPackApplier().apply(
        [PackApplication(source=source, version=version, pack=pack)]
    )
    assert outcome.statuses[version.id] is SeedRunStatus.OK

    med = (
        await db.execute(
            select(MedicationCatalog).where(MedicationCatalog.seed_key == f"medication:{key}")
        )
    ).scalar_one()
    statement = Medication(
        tenant_id=tenant_id,
        patient_id=patient.id,
        code={"text": "Retire Guard Med"},
        medication_catalog_id=med.id,
    )
    db.add(statement)
    await db.commit()

    admin = SimpleNamespace(role=Role.SYSTEM_ADMIN, user_id=uuid.uuid4(), tenant_id=None)
    try:
        result = await sources_service.retire_source(db, source, actor=admin)
        assert result == {"retired": 0, "kept": 1}

        prov = await provenance_for(db, "medication", med.id)
        assert prov is not None and prov.state is SeedItemState.ACTIVE
        skip_items = (
            (
                await db.execute(
                    select(SeedImportRunItem).where(
                        SeedImportRunItem.entity_id == med.id,
                        SeedImportRunItem.action == SeedItemAction.SKIP,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(skip_items) == 1
        assert skip_items[0].conflict == {"reason": "patient_referenced"}
    finally:
        await db.delete(statement)
        await db.flush()
        await db.execute(
            SeedImportRunItem.__table__.delete().where(SeedImportRunItem.entity_id == med.id)
        )
        await db.execute(
            SeedItemProvenance.__table__.delete().where(
                SeedItemProvenance.entity_type == "medication",
                SeedItemProvenance.entity_id == med.id,
            )
        )
        await db.delete(med)
        await db.delete(patient)
        await db.commit()
        await _cleanup(db, version=version, source=source)
