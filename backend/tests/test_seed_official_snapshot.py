"""The app-shipped official snapshot + the index/snapshot writer (plan 80 P2.4).

Pinned behaviours:

* the committed snapshot validates and carries the published tag's pack
  id/version/licence/digest (``v2026.12.04.2``, non-provisional);
* the Sources page synthesises a discovery-only tile from the snapshot when no
  baked bundle exists, creates **no DB row**, never fetches and is **not
  installable** (the baked-bundle tile stays installable);
* an absent snapshot yields no tile; a corrupt baked bundle is a typed refusal,
  never silently replaced by the snapshot;
* ``scripts/sync_official_index.py`` writes a deterministic snapshot from a
  validated index and its ``--check`` mode refuses drift/provisional snapshots.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.core.database import AsyncSessionLocal
from app.core.seed_pack.bundled import write_bundled_pack
from app.models.seed_source_model import SeedSource
from app.models.user_model import Role
from app.services.seed import catalog_admin_service, official_index
from app.services.seed.sources_service import SeedSourceError
from scripts import sync_official_index
from tests._auth_helpers import auth_headers, create_tenant, create_user


def _index(pack_id: str = "health-default-catalog", digest: str | None = None) -> dict:
    digest = digest or f"sha256:{'a' * 64}"
    return {
        "schemaVersion": 1,
        "kind": "seed-repo",
        "publisher": {"id": "neuronection", "name": "Neuronection"},
        "packs": [
            {
                "id": pack_id,
                "path": f"packs/neuronection/{pack_id}",
                "manifest": f"packs/neuronection/{pack_id}/manifest.json",
                "itemTypes": ["medications"],
                "license": "CC0-1.0",
                "role": "catalog",
                "version": "2026.12.03",
                "digest": digest,
            }
        ],
    }


async def _delete_default_sources() -> None:
    from app.models.seed_source_model import SeedSourceVersion

    async with AsyncSessionLocal() as db:
        rows = (
            (await db.execute(select(SeedSource).where(SeedSource.kind == "default")))
            .scalars()
            .all()
        )
        for row in rows:
            row.current_version_id = None
            await db.flush()
            versions = (
                (
                    await db.execute(
                        select(SeedSourceVersion).where(SeedSourceVersion.source_id == row.id)
                    )
                )
                .scalars()
                .all()
            )
            for version in versions:
                await db.delete(version)
            await db.flush()
            await db.delete(row)
        await db.commit()


async def _default_source_count() -> int:
    async with AsyncSessionLocal() as db:
        return int(
            (
                await db.execute(
                    select(func.count()).select_from(SeedSource).where(SeedSource.kind == "default")
                )
            ).scalar_one()
        )


def test_committed_snapshot_is_valid_and_publishes_the_tag():
    snapshot = official_index.load_official_snapshot()
    assert snapshot is not None
    assert snapshot["repository"] == "https://github.com/health-assistant-io/health-assistant-seeds"
    assert snapshot["tag"] == "v2026.12.04.2"
    assert snapshot["commit"] == "a5367ebe5e56fdd5024f4ba4ac8b116cefd8240b"
    assert not snapshot.get("provisional"), (
        "The official snapshot must carry the published tag, not a provisional marker. "
        "Regenerate it with sync_official_index.py against the tagged seeds checkout."
    )
    assert official_index.is_release_tag(snapshot["tag"])
    assert len(snapshot["commit"]) == 40
    assert snapshot["packs"]
    catalog = official_index.select_pack(snapshot["packs"])
    assert catalog is not None
    assert catalog["id"] == "health-core-catalog"
    assert catalog["version"] == "1.0.1"
    assert catalog["license"] == "CC-BY-4.0"
    expected_digest = "sha256:424cc6a1a4cacf558058fa38fd1f3db9851416a9d8ed01dc4bd34f0a82cfccbc"
    assert catalog["digest"] == expected_digest
    for pack in snapshot["packs"]:
        assert pack["digest"].startswith("sha256:")
        assert len(pack["digest"]) == len("sha256:") + 64
        assert pack["role"] in official_index.PACK_ROLES


@pytest.mark.asyncio
async def test_available_tile_is_synthesised_from_the_snapshot_without_a_row(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_sources()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing-bundle"))
    monkeypatch.setenv("HA_SEED_OFFICIAL_SNAPSHOT", str(official_index.snapshot_path()))

    response = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
    assert response.status_code == 200, response.text
    tiles = [source for source in response.json() if source.get("synthetic")]
    assert len(tiles) == 1
    tile = tiles[0]
    assert tile["id"] is None
    assert tile["kind"] == "default"
    assert tile["snapshot"] is True
    assert tile["available"] is True
    assert tile["provisional"] is False
    assert tile["installable"] is False
    assert tile["install_endpoint"] is None
    assert tile["ref_spec"] == "v2026.12.04.2"
    assert tile["subpath"] == "packs/neuronection/health-core-catalog"
    assert tile["pack_id"] == "health-core-catalog"
    assert tile["pack_version"] == "1.0.1"
    assert len(tile["digest"]) == 64
    assert tile["published_digest"].startswith("sha256:")
    assert await _default_source_count() == 0, "the tile must not create a DB row"


@pytest.mark.asyncio
async def test_absent_snapshot_yields_no_tile(
    async_client: AsyncClient, system_admin_headers, tmp_path, monkeypatch
):
    await _delete_default_sources()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing-bundle"))
    monkeypatch.setenv("HA_SEED_OFFICIAL_SNAPSHOT", str(tmp_path / "missing-snapshot.json"))

    response = await async_client.get("/api/v1/admin/seed-sources", headers=system_admin_headers)
    assert response.status_code == 200
    assert not any(source.get("synthetic") for source in response.json())


def test_baked_bundle_tile_stays_installable(tmp_path, monkeypatch):
    """A real baked bundle is the published lane: its tile keeps Install."""
    write_bundled_pack(tmp_path / "bundle")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "bundle"))

    tile = catalog_admin_service.available_default_tile()

    assert tile is not None
    assert tile["snapshot"] is False
    assert tile["installable"] is True
    assert tile["install_endpoint"].endswith("/install-default")
    assert tile["pack_version"] == "1.0.0"


def test_corrupt_baked_bundle_is_not_masked_as_the_snapshot(tmp_path, monkeypatch):
    """A present-but-broken bundle is a typed refusal, not "no bundle"."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "manifest.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(bundle))

    with pytest.raises(SeedSourceError) as excinfo:
        catalog_admin_service.available_default_tile()

    assert excinfo.value.code == "PACK_INVALID"


def test_committed_snapshot_passes_the_check_gate_from_its_published_packs(tmp_path):
    """The committed snapshot must be exactly what the writer produces.

    The release check runs ``--check`` against the tagged seeds checkout; this
    offline guard catches a hand-edited snapshot by rebuilding the index from
    the snapshot's own published pack entries and running the same gate.
    """
    snapshot = official_index.load_official_snapshot()
    assert snapshot is not None
    index = {
        "schemaVersion": 1,
        "kind": "seed-repo",
        "publisher": {"id": "neuronection", "name": "Neuronection"},
        "packs": [
            {
                key: pack[key]
                for key in (
                    "id",
                    "path",
                    "manifest",
                    "itemTypes",
                    "license",
                    "role",
                    "version",
                    "digest",
                )
            }
            for pack in snapshot["packs"]
        ],
    }
    index_path = tmp_path / "seed-repo.json"
    index_path.write_text(json.dumps(index), encoding="utf-8")

    args = [
        "--index",
        str(index_path),
        "--repository",
        snapshot["repository"],
        "--tag",
        snapshot["tag"],
        "--commit",
        snapshot["commit"],
        "--out",
        str(official_index.snapshot_path()),
        "--check",
    ]
    assert sync_official_index.main(args) == 0, (
        "the committed snapshot drifted from its published pack entries — "
        "regenerate it with sync_official_index.py against the tagged seeds checkout"
    )


@pytest.mark.asyncio
async def test_tenant_admin_never_sees_the_snapshot_tile(
    async_client: AsyncClient, tmp_path, monkeypatch
):
    await _delete_default_sources()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(tmp_path / "missing-bundle"))
    monkeypatch.setenv("HA_SEED_OFFICIAL_SNAPSHOT", str(official_index.snapshot_path()))
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)

    response = await async_client.get("/api/v1/admin/seed-sources", headers=headers)
    assert response.status_code == 200
    assert not any(source.get("synthetic") for source in response.json())


def test_sync_official_index_writes_and_checks(tmp_path):
    index_path = tmp_path / "seed-repo.json"
    index_path.write_text(json.dumps(_index()), encoding="utf-8")
    out = tmp_path / "official-snapshot.json"
    args = [
        "--index",
        str(index_path),
        "--repository",
        "https://github.com/health-assistant-io/health-assistant-seeds",
        "--tag",
        "v2026.12.03",
        "--commit",
        "b" * 40,
        "--out",
        str(out),
    ]
    assert sync_official_index.main(args) == 0
    snapshot = official_index.load_official_snapshot(out)
    assert snapshot is not None
    assert snapshot["packs"][0]["digest"] == f"sha256:{'a' * 64}"

    assert sync_official_index.main([*args, "--check"]) == 0

    tampered = json.loads(out.read_text(encoding="utf-8"))
    tampered["packs"][0]["digest"] = f"sha256:{'c' * 64}"
    out.write_text(json.dumps(tampered), encoding="utf-8")
    assert sync_official_index.main([*args, "--check"]) == 1


def test_sync_official_index_refuses_a_provisional_snapshot_in_check_mode(tmp_path):
    index_path = tmp_path / "seed-repo.json"
    index_path.write_text(json.dumps(_index()), encoding="utf-8")
    out = tmp_path / "official-snapshot.json"
    args = [
        "--index",
        str(index_path),
        "--repository",
        "https://github.com/health-assistant-io/health-assistant-seeds",
        "--tag",
        "v2026.12.03",
        "--commit",
        "b" * 40,
        "--out",
        str(out),
        "--provisional",
    ]
    assert sync_official_index.main(args) == 0
    assert sync_official_index.main([*args, "--check"]) == 1
    assert sync_official_index.main([*args, "--check", "--allow-provisional"]) == 0


def test_index_validation_refuses_duplicates_and_bad_digests():
    duplicate = _index()
    duplicate["packs"].append(dict(duplicate["packs"][0]))
    with pytest.raises(official_index.SeedIndexError) as duplicate_error:
        official_index.parse_repo_index(duplicate)
    assert duplicate_error.value.code == "INDEX_DUPLICATE_PACK"

    bad_digest = _index(digest="sha256:not-hex")
    with pytest.raises(official_index.SeedIndexError) as digest_error:
        official_index.parse_repo_index(bad_digest)
    assert digest_error.value.code == "INDEX_PACK_INVALID"


def test_snapshot_rejects_an_unknown_contract():
    with pytest.raises(official_index.SeedIndexError) as excinfo:
        official_index.validate_snapshot({"contract": "something-else", "schema": 1})
    assert excinfo.value.code == "SNAPSHOT_INVALID"
