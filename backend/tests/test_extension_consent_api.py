"""The consent surface API (plan 7 W3) — pending inbox, the 8C delta and
the echo-verified decision write, over HTTP."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.enums import ExtensionVersionStatus
from app.models.extension_source_model import (
    ExtensionConsent,
    ExtensionSource,
    ExtensionSourceVersion,
)
from tests._auth_helpers import auth_headers, create_tenant, create_user


def _source_manifest(extension_id: str, version: str, capabilities: list[str]) -> dict:
    return {
        "apiVersion": "extension/v1",
        "kindVersion": 1,
        "entry": "extension.py",
        "mcp": {"transport": "stdio"},
        "kind": "connector",
        "supportsIncremental": True,
        "id": extension_id,
        "version": version,
        "author": "Example Corp",
        "license": "MIT",
        "repository": f"https://git.example.com/ext/{extension_id}",
        "capabilities": capabilities,
        "itemSchema": {"type": "object", "properties": {"external-id": {"type": "string"}}},
        "i18n": {
            "defaultLocale": "en",
            "locales": {"en": {"title": "Demo T3 MCP", "summary": "A demo external connector"}},
        },
    }


async def _seed_source_version(
    *,
    tenant_id: uuid.UUID | None,
    extension_id: str,
    version: str = "1.0.0",
    capabilities: list[str] | None = None,
    source_id: str | None = None,
    status: ExtensionVersionStatus = ExtensionVersionStatus.APPROVED,
) -> tuple[str, str, str, dict]:
    caps = capabilities or ["sync"]
    manifest = _source_manifest(extension_id, version, caps)
    digest = hashlib.sha256(f"{extension_id}-{version}-{uuid.uuid4().hex}".encode()).hexdigest()
    async with AsyncSessionLocal() as db:
        if source_id is None:
            source = ExtensionSource(
                tenant_id=tenant_id,
                kind="git",
                uri=f"https://git.example.com/ext/{uuid.uuid4().hex[:8]}.git",
                ref_spec='{"strategy": "branch", "value": "main"}',
                trust_tier="T3",
                enabled=True,
            )
            db.add(source)
            await db.flush()
            resolved_source_id = source.id
        else:
            resolved_source_id = uuid.UUID(source_id)
        row = ExtensionSourceVersion(
            source_id=resolved_source_id,
            digest=digest,
            manifest_digest=hashlib.sha256(
                json.dumps(manifest, sort_keys=True).encode()
            ).hexdigest(),
            envelope=manifest,
            status=status,
            contract_version="extension/v1",
        )
        db.add(row)
        await db.commit()
        return str(resolved_source_id), str(row.id), digest, manifest


def _source_echo(digest: str, manifest: dict) -> dict:
    return {
        "digest": digest,
        "capabilities": manifest["capabilities"],
        "version": manifest["version"],
    }


@pytest_asyncio.fixture
async def lane_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HA_APP_ENV", "development")
    monkeypatch.setattr(settings, "HA_EXTENSION_LOCAL_SOURCE_ROOTS", str(tmp_path))
    monkeypatch.setattr(settings, "HA_UPLOAD_DIR", str(tmp_path / "data"))
    return tmp_path


def _bundle(root: Path, version: str, capabilities: list[str]) -> Path:
    manifest = {
        "apiVersion": "extension/v1",
        "kindVersion": 1,
        "entry": "extension.py",
        "mcp": {"transport": "stdio"},
        "kind": "connector",
        "supportsIncremental": True,
        "id": "demo-t3-mcp",
        "version": version,
        "author": "Example Corp",
        "license": "MIT",
        "repository": "https://git.example.com/ext/demo-t3-mcp",
        "capabilities": capabilities,
        "itemSchema": {"type": "object", "properties": {"external-id": {"type": "string"}}},
        "i18n": {
            "defaultLocale": "en",
            "locales": {"en": {"title": "Demo T3 MCP", "summary": "A demo external MCP connector"}},
        },
    }
    root.mkdir(parents=True, exist_ok=True)
    (root / "extension.py").write_text("# demo entry\n", encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


async def _approve_version(
    async_client: AsyncClient, headers: dict, bundle: Path, version: str, capabilities: list[str]
) -> dict:
    add = await async_client.post(
        "/api/v1/extensions/sources",
        headers=headers,
        json={
            "document": {
                "local": {"path": str(bundle)},
                "ref": {"strategy": "branch", "value": "main"},
            },
            "trust_tier": "T3",
        },
    )
    assert add.status_code == 200, add.text
    source = add.json()
    sync = await async_client.post(
        f"/api/v1/extensions/sources/{source['id']}/sync",
        headers=headers,
        json={"content_path": str(bundle)},
    )
    assert sync.status_code == 200, sync.text
    version_row = sync.json()["versions"][0]
    approve = await async_client.post(
        f"/api/v1/extensions/sources/versions/{version_row['id']}/approve", headers=headers
    )
    assert approve.status_code == 200, approve.text
    return approve.json()


async def test_pending_delta_decide_round_trip(
    async_client: AsyncClient, system_admin_headers: dict[str, str], lane_env
):
    headers = system_admin_headers
    v1 = await _approve_version(
        async_client, headers, _bundle(lane_env / "v1", "1.0.0", ["sync"]), "1.0.0", ["sync"]
    )

    pending = await async_client.get("/api/v1/integrations/consents/pending", headers=headers)
    assert pending.status_code == 200, pending.text
    assert any(row["versionId"] == v1["id"] for row in pending.json())
    first = next(row for row in pending.json() if row["versionId"] == v1["id"])
    assert first["disclosureKey"] == "t3PerimeterDisclosure"
    assert first["disclosure"].startswith("This extension runs as a separate process")

    delta = await async_client.get(
        f"/api/v1/integrations/consents/versions/{v1['id']}/delta", headers=headers
    )
    assert delta.status_code == 200, delta.text
    body = delta.json()
    assert body["capabilitiesAdded"] == ["sync"]
    assert body["requiresReConsent"] is True

    good_echo = {"digest": v1["digest"], "capabilities": ["sync"], "version": "1.0.0"}
    forged = {**good_echo, "digest": "0" * 64}
    forged_response = await async_client.post(
        f"/api/v1/integrations/consents/versions/{v1['id']}",
        headers=headers,
        json={"decisions": {"sync": "granted"}, "echo": forged},
    )
    assert forged_response.status_code == 409, forged_response.text
    assert forged_response.json()["detail"]["code"] == "invalid"

    ok = await async_client.post(
        f"/api/v1/integrations/consents/versions/{v1['id']}",
        headers=headers,
        json={"decisions": {"sync": "granted"}, "echo": good_echo},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["decisions"] == {"sync": "granted"}

    pending_after = await async_client.get("/api/v1/integrations/consents/pending", headers=headers)
    assert all(row["versionId"] != v1["id"] for row in pending_after.json())

    undeclared = await async_client.post(
        f"/api/v1/integrations/consents/versions/{v1['id']}",
        headers=headers,
        json={"decisions": {"net": "granted"}, "echo": good_echo},
    )
    assert undeclared.status_code == 409
    assert undeclared.json()["detail"]["code"] == "invalid"


async def test_secret_slots_endpoint(
    async_client: AsyncClient, system_admin_headers: dict[str, str], lane_env
):
    bundle = _bundle(lane_env / "secrets", "1.0.0", ["sync"])
    manifest = json.loads((bundle / "manifest.json").read_text())
    manifest["secrets"] = [
        {"id": "api-token", "purpose": "Upstream token", "domains": ["api.example.com"]}
    ]
    manifest["configSchema"] = {
        "type": "object",
        "properties": {"board-token": {"type": "string", "title": "Board token", "x-secret": True}},
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    version = await _approve_version(async_client, system_admin_headers, bundle, "1.0.0", ["sync"])

    response = await async_client.get(
        f"/api/v1/integrations/consents/versions/{version['id']}/secrets",
        headers=system_admin_headers,
    )
    assert response.status_code == 200, response.text
    slots = response.json()["slots"]
    assert {slot["slot"] for slot in slots} == {"api-token", "board-token"}
    assert all("value" not in slot for slot in slots), "slot names + destinations, never values"


async def test_system_source_allowed_for_pending_delta_and_decide(async_client: AsyncClient):
    tenant_id = await create_tenant(name="System Source Tenant")
    user = await create_user(role="USER", tenant_id=tenant_id)
    headers = await auth_headers(user)
    extension_id = f"system-demo-{uuid.uuid4().hex[:6]}"
    source_id, version_id, digest, manifest = await _seed_source_version(
        tenant_id=None,
        extension_id=extension_id,
        capabilities=["sync"],
    )

    pending = await async_client.get("/api/v1/integrations/consents/pending", headers=headers)
    assert pending.status_code == 200, pending.text
    assert any(row["versionId"] == version_id for row in pending.json())

    delta = await async_client.get(
        f"/api/v1/integrations/consents/versions/{version_id}/delta", headers=headers
    )
    assert delta.status_code == 200, delta.text
    assert delta.json()["capabilitiesAdded"] == ["sync"]

    decided = await async_client.post(
        f"/api/v1/integrations/consents/versions/{version_id}",
        headers=headers,
        json={"decisions": {"sync": "granted"}, "echo": _source_echo(digest, manifest)},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["decisions"] == {"sync": "granted"}
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.version_id == uuid.UUID(version_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert rows and all(row.tenant_id == tenant_id for row in rows)

    _source_id, v2_id, _next_digest, _next_manifest = await _seed_source_version(
        tenant_id=None,
        source_id=source_id,
        extension_id=extension_id,
        version="1.1.0",
        capabilities=["sync", "push"],
        status=ExtensionVersionStatus.PENDING,
    )
    next_delta = await async_client.get(
        f"/api/v1/integrations/consents/versions/{v2_id}/delta", headers=headers
    )
    assert next_delta.status_code == 200, next_delta.text
    next_body = next_delta.json()
    assert next_body["capabilitiesUnchanged"] == ["sync"]
    assert next_body["capabilitiesAdded"] == ["push"]
    assert next_body["keptGrants"] == ["sync"]
    assert next_body["requiresReConsent"] is True


async def test_foreign_tenant_source_version_404_before_delta_or_write(async_client: AsyncClient):
    tenant_a = await create_tenant(name="Consent Tenant A")
    tenant_b = await create_tenant(name="Consent Tenant B")
    user_a = await create_user(role="USER", tenant_id=tenant_a)
    headers_a = await auth_headers(user_a)
    _foreign_source, foreign_version, foreign_digest, foreign_manifest = await _seed_source_version(
        tenant_id=tenant_b,
        extension_id=f"foreign-demo-{uuid.uuid4().hex[:6]}",
    )
    foreign_echo = _source_echo(foreign_digest, foreign_manifest)

    delta = await async_client.get(
        f"/api/v1/integrations/consents/versions/{foreign_version}/delta", headers=headers_a
    )
    assert delta.status_code == 404, delta.text
    assert delta.json()["detail"]["code"] == "not_found"

    decide = await async_client.post(
        f"/api/v1/integrations/consents/versions/{foreign_version}",
        headers=headers_a,
        json={"decisions": {"sync": "granted"}, "echo": foreign_echo},
    )
    assert decide.status_code == 404, decide.text
    assert decide.json()["detail"]["code"] == "not_found"

    secrets = await async_client.get(
        f"/api/v1/integrations/consents/versions/{foreign_version}/secrets", headers=headers_a
    )
    assert secrets.status_code == 404, secrets.text
    assert secrets.json()["detail"]["code"] == "not_found"

    pending = await async_client.get("/api/v1/integrations/consents/pending", headers=headers_a)
    assert pending.status_code == 200
    assert all(row["versionId"] != foreign_version for row in pending.json())
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.version_id == uuid.UUID(foreign_version)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert rows == []

    _own_source, own_version, own_digest, own_manifest = await _seed_source_version(
        tenant_id=tenant_a,
        extension_id=f"own-demo-{uuid.uuid4().hex[:6]}",
    )
    own_delta = await async_client.get(
        f"/api/v1/integrations/consents/versions/{own_version}/delta", headers=headers_a
    )
    assert own_delta.status_code == 200, own_delta.text
    own_decide = await async_client.post(
        f"/api/v1/integrations/consents/versions/{own_version}",
        headers=headers_a,
        json={"decisions": {"sync": "granted"}, "echo": _source_echo(own_digest, own_manifest)},
    )
    assert own_decide.status_code == 200, own_decide.text
