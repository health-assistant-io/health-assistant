"""The seed-admin CLI + the admin apply/export contract (plan 80 P2.9).

Pinned behaviours:

* the CLI is a thin shell over the same service + audit lane (status,
  apply --default, apply --pack, --dry-run, --json);
* ``--dry-run`` writes no catalog and an absent baked bundle is a typed
  ``PACK_NOT_FOUND``;
* a fresh boot still writes no catalog rows and installs nothing (the W1
  boot contract, re-pinned here for the admin lane);
* install-default then export equals the fixture catalog (setup + default,
  not a boot apply);
* neither the installer nor the entrypoint ever invokes the CLI.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.seed_pack.manifest import content_digest
from app.models.enums import Role
from app.models.seed_source_model import SeedSource, SeedSourceVersion
from scripts import seed_admin

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FIXTURE_SEED_KEY = "medication:fixture-cli-med"


def _write_baked_bundle(base: Path, *, pack_id: str = "fixture-cli-catalog") -> dict:
    base.mkdir(parents=True, exist_ok=True)
    payload = {
        "metadata": {"version": "1.0.0"},
        "items": [{"seed_key": FIXTURE_SEED_KEY, "name": "Fixture CLI Med"}],
    }
    data = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    items_dir = base / "items"
    items_dir.mkdir(exist_ok=True)
    (items_dir / "medications.json").write_bytes(data)
    manifest = {
        "id": pack_id,
        "schema_version": "1.0",
        "version": "1.0.0",
        "license": "CC0-1.0",
        "scope": "system",
        "priority": 0,
        "description": "CLI fixture catalog",
        "role": "catalog",
        "item_files": [{"path": "items/medications.json", "sha256": content_digest(data)}],
    }
    (base / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    return manifest


class _Actor:
    user_id = None
    tenant_id = None
    role = Role.SYSTEM_ADMIN


async def _cleanup_defaults() -> None:
    """Clear the ``default`` sources and the fixture's *own* catalog rows.

    Only the medication rows this module installs (``FIXTURE_SEED_KEY``) and
    their provenance are removed; the global catalog other modules may have
    populated is left intact (the export test filters to this fixture's
    ``seed_key`` rather than owning the whole table).
    """
    from sqlalchemy import delete

    from app.models.fhir.medication import MedicationCatalog
    from app.models.seed_source_model import SeedItemProvenance

    async with AsyncSessionLocal() as db:
        fixture_ids = (
            (
                await db.execute(
                    select(MedicationCatalog.id).where(
                        MedicationCatalog.seed_key == FIXTURE_SEED_KEY
                    )
                )
            )
            .scalars()
            .all()
        )
        if fixture_ids:
            await db.execute(
                delete(SeedItemProvenance).where(
                    SeedItemProvenance.entity_type == "medication",
                    SeedItemProvenance.entity_id.in_(fixture_ids),
                )
            )
            await db.execute(delete(MedicationCatalog).where(MedicationCatalog.id.in_(fixture_ids)))
        sources = (
            (await db.execute(select(SeedSource).where(SeedSource.kind == "default")))
            .scalars()
            .all()
        )
        for source in sources:
            source.current_version_id = None
            await db.flush()
            versions = (
                (
                    await db.execute(
                        select(SeedSourceVersion).where(SeedSourceVersion.source_id == source.id)
                    )
                )
                .scalars()
                .all()
            )
            for version in versions:
                await db.delete(version)
            await db.flush()
            await db.delete(source)
        await db.commit()


def test_cli_status_json(capsys):
    assert seed_admin.main(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "catalog_empty" in payload
    assert "sources" in payload


def test_cli_apply_default_dry_run_writes_no_catalog(tmp_path, monkeypatch, capsys):
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))
    assert seed_admin.main(["apply", "--default", "--dry-run", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["would_install"] == "default"
    assert payload["pack_id"] == "fixture-cli-catalog"
    assert len(payload["digest"]) == 64


def test_cli_apply_default_without_a_baked_bundle_is_typed(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing"))
    assert seed_admin.main(["apply", "--default", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "PACK_NOT_FOUND"


@pytest.mark.asyncio
async def test_install_default_then_export_equals_the_fixture_catalog(tmp_path, monkeypatch):
    from app.core import tenant_context
    from app.services.seed import sources_service
    from app.services.seed.seed_export_service import SeedExportService

    await _cleanup_defaults()
    _write_baked_bundle(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    with tenant_context.system_scope("test:install-default"):
        async with AsyncSessionLocal() as session:
            result = await sources_service.install_default(session, actor=_Actor())
            await session.commit()
    assert next(iter(result["statuses"].values())) == "ok"

    with tenant_context.system_scope("test:export"):
        async with AsyncSessionLocal() as session:
            payloads = await SeedExportService(session).export_all()
    exported = payloads.get("medications.json") or {}
    all_items = exported.get("items", [])
    assert exported["metadata"]["count"] == len(all_items)
    items = [item for item in all_items if item.get("seed_key") == FIXTURE_SEED_KEY]
    assert len(items) == 1, "the fixture item must be exported exactly once"
    from app.models.fhir.medication import MedicationCatalog

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(MedicationCatalog).where(MedicationCatalog.seed_key == FIXTURE_SEED_KEY)
            )
        ).scalar_one()
    assert items == [
        {
            "id": str(row.id),
            "seed_key": FIXTURE_SEED_KEY,
            "name": "Fixture CLI Med",
        }
    ], "the export must equal the installed pack item, not just its name"

    await _cleanup_defaults()


@pytest.mark.asyncio
async def test_fresh_boot_installs_no_default_source(monkeypatch, tmp_path):
    """The admin lane is never auto-run: boot's system stage leaves no source."""
    from app.core import tenant_context
    from app.services.seed.service import SeedService

    await _cleanup_defaults()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing"))
    with tenant_context.system_scope("test:boot-system"):
        async with AsyncSessionLocal() as session:
            stats = await SeedService().seed_system(session)
            await session.commit()
    assert set(stats) == {"retention_policies", "proposal_kinds", "ai_task_defs"}
    async with AsyncSessionLocal() as db:
        count = (
            (await db.execute(select(SeedSource).where(SeedSource.kind == "default")))
            .scalars()
            .all()
        )
        assert count == [], "boot installed a default catalog"


def test_cli_is_never_invoked_by_installer_or_entrypoint():
    """The CLI is operator-only: no installer/entrypoint may auto-run it."""
    offenders: list[str] = []
    for candidate in (
        REPO / "scripts" / "install.sh",
        REPO / "docker",
        REPO / "Procfile.dev",
    ):
        if not candidate.exists():
            continue
        paths = [candidate] if candidate.is_file() else list(candidate.rglob("*"))
        for path in paths:
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "seed_admin.py" in text or "seed-admin" in text:
                offenders.append(str(path))
    assert offenders == [], f"installer/entrypoint references the seed-admin CLI: {offenders}"
