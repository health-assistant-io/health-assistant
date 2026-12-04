"""Update discovery + pin for git seed sources (plan 80 P2.6).

The fixture is a real local git repository with real tags and real pack bytes:
``v2026.12.01`` and ``v2026.12.03`` are separate commits, the index at each tag
publishes the actual pack digest, and the discovery reads them through the
production ``git ls-remote`` / shallow-clone path (only the URL grammar and
SSRF resolver are stubbed so a local path can stand in for the remote).
"""

from __future__ import annotations

import ast
import json
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.seed_pack.canonical import pack_digest
from app.core.seed_pack.manifest import content_digest
from app.models.audit_model import AuditEvent
from app.models.enums import SeedVersionStatus
from app.models.seed_source_model import SeedSource, SeedSourceVersion
from app.models.user_model import Role
from app.services.seed import discovery, sources_service, transport
from tests._auth_helpers import auth_headers, create_tenant, create_user

BACKEND = Path(__file__).resolve().parents[1]
PACK_PATH = "packs/neuronection/health-default-catalog"


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return result.stdout


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    _run_git(path, "config", "user.email", "fixture@example.invalid")
    _run_git(path, "config", "user.name", "Fixture")
    return path


def _pack(version: str, seed_key: str, name: str) -> tuple[dict, dict[str, bytes], str]:
    payload = {
        "metadata": {"version": version},
        "items": [{"seed_key": seed_key, "name": name}],
    }
    item_bytes = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    manifest = {
        "id": "health-default-catalog",
        "schema_version": "1.0",
        "version": version,
        "license": "CC0-1.0",
        "scope": "system",
        "priority": 0,
        "description": "Update discovery fixture",
        "role": "catalog",
        "item_files": [{"path": "items/medications.json", "sha256": content_digest(item_bytes)}],
    }
    files = {"items/medications.json": item_bytes}
    return manifest, files, pack_digest(manifest, files)


def _index(digest: str, version: str) -> dict:
    return {
        "schemaVersion": 1,
        "kind": "seed-repo",
        "publisher": {"id": "neuronection", "name": "Neuronection"},
        "packs": [
            {
                "id": "health-default-catalog",
                "path": PACK_PATH,
                "manifest": f"{PACK_PATH}/manifest.json",
                "itemTypes": ["medications"],
                "license": "CC0-1.0",
                "role": "catalog",
                "version": version,
                "digest": f"sha256:{digest}",
            }
        ],
    }


def _write_state(
    repo: Path, *, version: str, seed_key: str, name: str, index_digest: str | None = None
) -> str:
    manifest, files, digest = _pack(version, seed_key, name)
    pack_dir = repo / PACK_PATH
    (pack_dir / "items").mkdir(parents=True, exist_ok=True)
    (pack_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    for path, data in files.items():
        target = pack_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (repo / "seed-repo.json").write_text(
        json.dumps(_index(index_digest or digest, version), indent=2), encoding="utf-8"
    )
    return digest


def _commit(repo: Path, message: str, tag: str, *, force: bool = False) -> None:
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-m", message)
    if force:
        _run_git(repo, "tag", "-f", tag)
    else:
        _run_git(repo, "tag", tag)


@pytest.fixture
def local_git(monkeypatch):
    """Let the production git path run against a local fixture repository."""

    async def _no_guard(url, *, guard, resolver=None):
        return ["127.0.0.1"]

    def _passthrough(url, *, purpose="uri"):
        return url

    monkeypatch.setattr(transport, "validate_https_url", _passthrough)
    monkeypatch.setattr(transport, "_check_and_resolve", _no_guard)


def _two_tag_repo(base: Path) -> tuple[Path, str, str]:
    repo = _init_repo(base / "seeds")
    first = _write_state(
        repo, version="2026.12.01", seed_key="medication:fixture-one", name="Fixture One"
    )
    _commit(repo, "first pack", "v2026.12.01")
    second = _write_state(
        repo, version="2026.12.03", seed_key="medication:fixture-two", name="Fixture Two"
    )
    _commit(repo, "second pack", "v2026.12.03")
    _run_git(repo, "tag", "nightly")
    return repo, first, second


async def _create_source(client, headers, *, ref: str = "v2026.12.01", uri: str) -> dict:
    response = await client.post(
        "/api/v1/admin/seed-sources",
        headers=headers,
        json={
            "kind": "git",
            "priority": 0,
            "scope": "system",
            "uri": uri,
            "ref_spec": ref,
            "subpath": PACK_PATH,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _cleanup_source(source_id: str) -> None:
    async with AsyncSessionLocal() as db:
        row = await db.get(SeedSource, uuid.UUID(source_id))
        if row is None:
            return
        row.current_version_id = None
        await db.flush()
        versions = (
            (
                await db.execute(
                    select(SeedSourceVersion).where(
                        SeedSourceVersion.source_id == uuid.UUID(source_id)
                    )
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


@pytest.mark.asyncio
async def test_check_lists_a_newer_tag_without_a_release(
    async_client: AsyncClient, system_admin_headers, tmp_path, local_git
):
    _repo, _first, second = _two_tag_repo(tmp_path)
    source = await _create_source(async_client, system_admin_headers, uri=str(_repo))

    response = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/check-updates",
        headers=system_admin_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["current_ref"] == "v2026.12.01"
    assert [candidate["tag"] for candidate in body["candidates"]] == ["v2026.12.03"]
    candidate = body["candidates"][0]
    assert candidate["digest"] == second
    assert candidate["published_digest"] == f"sha256:{second}"
    assert candidate["version"] == "2026.12.03"
    assert candidate["same_version"] is False
    # A non-release tag is ignored by discovery.
    assert all(candidate["tag"] != "nightly" for candidate in body["candidates"])

    async with AsyncSessionLocal() as db:
        actions = (
            (
                await db.execute(
                    select(AuditEvent.action).where(
                        AuditEvent.resource_id == uuid.UUID(source["id"]),
                        AuditEvent.action == "seed.source.check",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert "seed.source.check" in actions

    await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_check_updates_is_a_hidden_404_for_a_tenant_admin(
    async_client: AsyncClient, system_admin_headers, tmp_path, local_git
):
    _two_tag_repo(tmp_path)
    source = await _create_source(async_client, system_admin_headers, uri=str(tmp_path / "seeds"))
    tenant_id = await create_tenant()
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    headers = await auth_headers(admin)

    response = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/check-updates", headers=headers
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "SOURCE_NOT_FOUND"
    await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_pin_registers_the_tag_index_digest_as_pending(
    async_client: AsyncClient, system_admin_headers, tmp_path, local_git
):
    _repo, _first, second = _two_tag_repo(tmp_path)
    source = await _create_source(async_client, system_admin_headers, uri=str(_repo))

    response = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/pin",
        headers=system_admin_headers,
        json={"ref": "v2026.12.03", "digest": second, "pack_id": "health-default-catalog"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"]["ref_spec"] == "v2026.12.03"
    assert body["version"]["status"] == "pending"
    assert body["version"]["digest"] == second
    assert body["digest"] == second

    async with AsyncSessionLocal() as db:
        row = await db.get(SeedSource, uuid.UUID(source["id"]))
        assert row is not None and row.ref_spec == "v2026.12.03"
        version = (
            await db.execute(select(SeedSourceVersion).where(SeedSourceVersion.source_id == row.id))
        ).scalar_one()
        assert version.status.value == "pending"
        assert version.digest == second
        actions = (
            (
                await db.execute(
                    select(AuditEvent.action).where(
                        AuditEvent.resource_id == row.id,
                        AuditEvent.action == "seed.source.pin",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert "seed.source.pin" in actions

    await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_pin_refuses_a_moved_tag_digest_mismatch(
    async_client: AsyncClient, system_admin_headers, tmp_path, local_git
):
    repo, _first, _second = _two_tag_repo(tmp_path)
    # The v2026.12.03 index advertises a digest its pack does not have.
    _write_state(
        repo,
        version="2026.12.03",
        seed_key="medication:fixture-two",
        name="Fixture Two",
        index_digest="d" * 64,
    )
    _commit(repo, "moved tag", "v2026.12.03", force=True)
    source = await _create_source(async_client, system_admin_headers, uri=str(repo))

    response = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/pin",
        headers=system_admin_headers,
        json={"ref": "v2026.12.03", "digest": "d" * 64, "pack_id": "health-default-catalog"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "DIGEST_DRIFT"

    async with AsyncSessionLocal() as db:
        row = await db.get(SeedSource, uuid.UUID(source["id"]))
        assert row is not None
        assert row.ref_spec == "v2026.12.01", "a refused pin keeps every previous pin"
        assert row.current_version_id is None
        count = (
            (
                await db.execute(
                    select(SeedSourceVersion).where(SeedSourceVersion.source_id == row.id)
                )
            )
            .scalars()
            .all()
        )
        assert count == [], "the rolled-back sync registers no version"

    await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_check_signals_a_same_version_different_digest(
    async_client: AsyncClient, system_admin_headers, tmp_path, local_git
):
    repo, first, _second = _two_tag_repo(tmp_path)
    source = await _create_source(async_client, system_admin_headers, uri=str(repo))
    synced = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/sync", headers=system_admin_headers
    )
    assert synced.status_code == 200, synced.text
    version = synced.json()["versions"][0]
    async with AsyncSessionLocal() as db:
        row = await db.get(SeedSource, uuid.UUID(source["id"]))
        current = await db.get(SeedSourceVersion, uuid.UUID(version["id"]))
        assert row is not None and current is not None
        current.status = SeedVersionStatus.APPROVED
        row.current_version_id = current.id
        await db.commit()
        assert current.digest == first

    # Move the current tag to a new pack with the same version, new digest.
    replacement = _write_state(
        repo,
        version="2026.12.01",
        seed_key="medication:fixture-moved",
        name="Fixture Moved",
    )
    _commit(repo, "moved current tag", "v2026.12.01", force=True)

    response = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/check-updates",
        headers=system_admin_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["digest_drift"] is True
    moved = next(candidate for candidate in body["candidates"] if candidate["tag"] == "v2026.12.01")
    assert moved["same_version"] is True
    assert moved["digest_changed"] is True
    assert moved["digest"] == replacement

    await _cleanup_source(source["id"])


@pytest.mark.asyncio
async def test_check_reports_a_source_behind_a_published_baseline(
    async_client: AsyncClient, system_admin_headers, tmp_path, local_git, monkeypatch
):
    repo, first, _second = _two_tag_repo(tmp_path)
    source = await _create_source(async_client, system_admin_headers, uri=str(repo))
    synced = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/sync", headers=system_admin_headers
    )
    assert synced.status_code == 200, synced.text
    version = synced.json()["versions"][0]
    async with AsyncSessionLocal() as db:
        row = await db.get(SeedSource, uuid.UUID(source["id"]))
        current = await db.get(SeedSourceVersion, uuid.UUID(version["id"]))
        assert row is not None and current is not None
        current.status = SeedVersionStatus.APPROVED
        row.current_version_id = current.id
        await db.commit()
        assert current.digest == first

    async def published_baseline():
        return {
            "id": "health-default-catalog",
            "version": "2026.12.03",
            "digest": "f" * 64,
            "tag": "v2026.12.03",
            "commit": "e" * 40,
            "provisional": False,
            "baked": True,
            "role": "catalog",
            "notices": [],
            "third_party": [],
        }

    monkeypatch.setattr(sources_service, "_baked_default_fact", published_baseline)
    response = await async_client.post(
        f"/api/v1/admin/seed-sources/{source['id']}/check-updates",
        headers=system_admin_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["baseline"]["provisional"] is False
    assert body["behind_baseline"] is True
    assert body["behind_baseline_reason"] == "newer_version"

    await _cleanup_source(source["id"])


def test_provisional_baseline_is_skipped_by_the_behind_fact():
    """An unpublished placeholder must not flag an installed source as behind."""
    view = {
        "current_version_id": "v1",
        "versions": [
            {"id": "v1", "pack_version": "2026.12.01", "digest": "a" * 64},
        ],
    }
    assert sources_service._behind_baseline_fact(
        view,
        {
            "version": "2026.12.03",
            "digest": "b" * 64,
            "tag": "v2026.12.03",
            "provisional": True,
        },
    ) == (False, None)


def test_comparator_newer_version_and_approved_at_fallback():
    behind, reason = discovery.is_behind(
        baseline_version="2026.12.03",
        current_version="2026.12.01",
        baseline_digest="a" * 64,
        current_digest="b" * 64,
    )
    assert (behind, reason) == (True, "newer_version")

    # Non-numeric versions fall back to the approved timestamp vs the tag date.
    behind, reason = discovery.is_behind(
        baseline_version="baseline-next",
        current_version="source-custom",
        baseline_digest="a" * 64,
        current_digest="b" * 64,
        baseline_tag="v2026.12.03",
        current_approved_at="2026-12-01T00:00:00Z",
    )
    assert (behind, reason) == (True, "newer_version")

    behind, reason = discovery.is_behind(
        baseline_version="baseline-next",
        current_version="source-custom",
        baseline_digest="a" * 64,
        current_digest="b" * 64,
        baseline_tag="v2026.12.01",
        current_approved_at=datetime(2026, 12, 3, tzinfo=UTC),
    )
    assert (behind, reason) == (False, None)


def test_select_candidates_orders_release_tags_and_caps(monkeypatch):
    tags = [
        discovery.parse_release_tag("v2026.12.01", "a"),
        discovery.parse_release_tag("v2026.12.03.2", "b"),
        discovery.parse_release_tag("v2026.12.03", "c"),
        discovery.parse_release_tag("nightly", "d"),
    ]
    parsed = [tag for tag in tags if tag is not None]
    ordered = discovery.select_candidates(parsed, current_ref="v2026.12.01", limit=2)
    assert [tag.name for tag in ordered] == ["v2026.12.03.2", "v2026.12.03"]
    assert discovery.compare_versions("2026.12.03", "2026.12.01") == 1
    behind, reason = discovery.is_behind(
        baseline_version="1.0.0",
        current_version="1.0.0",
        baseline_digest="a" * 64,
        current_digest="b" * 64,
    )
    assert behind is True
    assert reason == "same_version_digest_change"


def test_boot_never_calls_discovery():
    """No lifespan/boot call runs a check, pin or network fetch."""
    tree = ast.parse((BACKEND / "app" / "main.py").read_text(encoding="utf-8"))
    lifespan = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "lifespan"
    )

    def callee_name(call: ast.Call) -> str:
        if isinstance(call.func, ast.Attribute):
            return call.func.attr
        if isinstance(call.func, ast.Name):
            return call.func.id
        return ""

    called = {callee_name(call) for call in ast.walk(lifespan) if isinstance(call, ast.Call)}
    assert not called & {"ls_remote_tags", "fetch_repo_index", "check_updates", "pin_source"}
