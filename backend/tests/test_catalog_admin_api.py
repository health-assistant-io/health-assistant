"""System-admin catalog API: source, refresh, offline import, reset and audits."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.catalog.canonical import canonical_bytes, loads_strict
from app.models.audit_model import AuditEvent
from app.models.enums import Role
from app.models.extension_catalog_model import load_or_create_catalog_state
from app.services.integration import catalog_service
from app.services.integration.catalog import fetch as catalog_fetch
from app.services.integration.catalog import state as catalog_state
from tests._auth_helpers import make_user_headers
from tests._catalog_testing import (
    clear_catalog_state,
    combined_anchor,
    revocation_record,
    shipped_envelope_bytes,
    shipped_envelope_dict,
    signed_document,
)

REMOTE_URL = "https://catalog-admin.example.test/integrations.json"


@pytest_asyncio.fixture(autouse=True)
async def _clean_catalog_state():
    await clear_catalog_state()
    yield
    await clear_catalog_state()


async def _audits(action: str, limit: int = 100) -> list[AuditEvent]:
    async with AsyncSessionLocal() as db:
        return list(
            (
                await db.execute(
                    select(AuditEvent)
                    .where(AuditEvent.action == action)
                    .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                    .limit(limit)
                )
            ).scalars()
        )


async def _source_status(async_client: AsyncClient, headers: dict[str, str]) -> dict:
    response = await async_client.get("/api/v1/admin/integrations/catalog/source", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_catalog_admin_routes_require_system_admin(async_client: AsyncClient):
    _user, headers = await make_user_headers(role=Role.USER)
    for method, path in (
        ("GET", "/api/v1/admin/integrations/catalog/source"),
        ("POST", "/api/v1/admin/integrations/catalog/source"),
        ("POST", "/api/v1/admin/integrations/catalog/refresh"),
        ("POST", "/api/v1/admin/integrations/catalog/import"),
        ("POST", "/api/v1/admin/integrations/catalog/reset"),
    ):
        response = await async_client.request(method, path, headers=headers)
        assert response.status_code == 403, (method, path)


@pytest.mark.asyncio
async def test_admin_source_get_update_validation_and_audit(
    async_client: AsyncClient, system_admin_headers: dict[str, str]
):
    initial = await _source_status(async_client, system_admin_headers)
    assert initial["source"] == {
        "schemaVersion": 1,
        "mode": "bundled",
        "url": None,
        "autoRefresh": True,
        "refreshIntervalMinutes": 360,
    }
    assert initial["status"]["available"] is True
    assert initial["status"]["catalogVersion"]
    assert initial["status"]["unavailableCode"] is None
    assert "envelope" not in str(initial)

    invalid_http = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "remote",
            "url": "http://catalog-admin.example.test/integrations.json",
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        },
        headers=system_admin_headers,
    )
    assert invalid_http.status_code == 400
    assert invalid_http.json()["detail"]["code"] == "URI_INVALID"

    invalid_bundled = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "bundled",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        },
        headers=system_admin_headers,
    )
    assert invalid_bundled.status_code == 400
    assert invalid_bundled.json()["detail"]["code"] == "catalog_source_invalid"

    updated = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 180,
        },
        headers=system_admin_headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["result"] == "updated"
    assert updated.json()["source"]["mode"] == "remote"
    assert updated.json()["source"]["url"] == REMOTE_URL
    assert updated.json()["source"]["refreshIntervalMinutes"] == 180
    fetched = await _source_status(async_client, system_admin_headers)
    assert fetched["source"]["mode"] == "remote"
    audits = await _audits("integration_catalog.source_updated")
    assert any(
        (row.new_value or {}).get("url") == REMOTE_URL
        and (row.new_value or {}).get("urlChanged") is True
        for row in audits
    )


@pytest.mark.asyncio
async def test_admin_import_wrapper_force_reset_and_state_preservation(
    async_client: AsyncClient, system_admin_headers: dict[str, str]
):
    raw = shipped_envelope_bytes()
    shipped_version = loads_strict(raw)["signed"]["catalogVersion"]
    imported = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        content=raw,
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    assert body["status"] == "imported"
    assert body["source"] == "offline"
    assert body["catalogVersion"] == shipped_version
    assert "envelope" not in imported.text and "signed" not in imported.text
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.state["source"] == "offline"
        assert row.state["envelope"] is not None

    duplicate = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        content=raw,
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "unchanged"

    forced = await async_client.post(
        "/api/v1/admin/integrations/catalog/import?force=true",
        content=raw,
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert forced.status_code == 200, forced.text
    assert forced.json()["status"] == "imported"
    assert forced.json()["forced"] is True
    assert any(
        row.action == "integration_catalog.import_forced"
        for row in await _audits("integration_catalog.imported", limit=200)
    ) or await _audits("integration_catalog.import_forced")

    # Wrapper body {"document": envelope, "force": false} after reset.
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        state = dict(row.state)
        state["baseline"] = {
            "schemaVersion": 1,
            "releaseVersion": "0.17.1",
            "reconciledAt": "2026-12-19T00:00:00Z",
            "snapshotDigest": "0" * 64,
            "manifests": [],
        }
        state["knownRevocations"] = [revocation_record("webhook", reason_key="security_revoked")]
        row.state = state
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

    reset = await async_client.post(
        "/api/v1/admin/integrations/catalog/reset", headers=system_admin_headers
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["result"] == "reset"
    assert reset.json()["source"]["mode"] == "bundled"
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.state["envelope"] is None
        assert row.state["source"] == "bundled"
        assert row.state["baseline"]["releaseVersion"] == "0.17.1"
        assert [item["id"] for item in row.state["knownRevocations"]] == ["webhook"]

    wrapper = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        json={"document": shipped_envelope_dict(), "force": False},
        headers=system_admin_headers,
    )
    assert wrapper.status_code == 200, wrapper.text
    assert wrapper.json()["status"] == "imported"
    assert wrapper.json()["source"] == "offline"

    tampered = loads_strict(raw)
    tampered["signed"] = dict(tampered["signed"])
    tampered["signed"]["catalogVersion"] = "2026-12-20.99"
    rejected = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        content=canonical_bytes(tampered),
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "catalog_signature_invalid"
    assert await _audits("integration_catalog.reset")
    assert await _audits("integration_catalog.imported")
    failures = await _audits("integration_catalog.refresh_failed")
    assert any(
        (row.new_value or {}).get("trigger") == "import"
        and (row.new_value or {}).get("code") == "catalog_signature_invalid"
        for row in failures
    )


@pytest.mark.asyncio
async def test_admin_import_rejects_oversized_body(
    async_client: AsyncClient, system_admin_headers: dict[str, str]
):
    oversize = b"{" + b" " * (catalog_service.MAX_IMPORT_BODY_BYTES + 10) + b"}"
    response = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        content=oversize,
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "catalog_document_oversize"


@pytest.mark.asyncio
async def test_admin_refresh_lock_held_not_configured_and_failure_keep_last_good(
    async_client: AsyncClient, system_admin_headers: dict[str, str], monkeypatch
):
    monkeypatch.setattr(
        catalog_service,
        "acquire_catalog_refresh_lock",
        AsyncMock(return_value=(False, None)),
    )
    release_mock = AsyncMock()
    monkeypatch.setattr(catalog_service, "release_catalog_refresh_lock", release_mock)
    locked = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert locked.status_code == 409
    assert locked.json()["detail"]["code"] == "catalog_refresh_locked"
    release_mock.assert_not_awaited()

    monkeypatch.setattr(
        catalog_service,
        "acquire_catalog_refresh_lock",
        AsyncMock(return_value=(True, "token-1")),
    )
    release_mock = AsyncMock()
    monkeypatch.setattr(catalog_service, "release_catalog_refresh_lock", release_mock)
    not_remote = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert not_remote.status_code == 409
    assert not_remote.json()["detail"]["code"] == "catalog_refresh_not_configured"
    release_mock.assert_awaited_once_with("token-1")

    # Configure remote and seed a last-good cache from the shipped document.
    source = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        },
        headers=system_admin_headers,
    )
    assert source.status_code == 200
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "remote",
            "sourceUrl": REMOTE_URL,
            "envelope": shipped_envelope_dict(),
            "catalogVersion": loads_strict(shipped_envelope_bytes())["signed"]["catalogVersion"],
            "catalogDigest": "sha256:" + "0" * 64,
            "knownRevocations": [],
            "lastCheckedAt": "2026-12-19T00:00:00Z",
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()
        before_envelope = canonical_bytes(row.state["envelope"])

    monkeypatch.setattr(
        catalog_fetch,
        "_fetch_catalog_document",
        AsyncMock(
            return_value=(
                "error",
                {"code": "net-denied", "message": "catalog fetch denied by the network guard"},
            )
        ),
    )
    failed = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert failed.status_code == 400
    assert failed.json()["detail"]["code"] == "net-denied"
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert canonical_bytes(row.state["envelope"]) == before_envelope
        assert row.state["lastError"]["code"] == "net-denied"
    failures = await _audits("integration_catalog.refresh_failed")
    assert any(
        (row.new_value or {}).get("trigger") == "admin"
        and (row.new_value or {}).get("code") == "net-denied"
        for row in failures
    )


@pytest.mark.asyncio
async def test_admin_refresh_success_and_oversize_audit(
    async_client: AsyncClient, system_admin_headers: dict[str, str], monkeypatch
):
    clock = [datetime(2026, 12, 20, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(catalog_state, "_utc_now", lambda: clock[0])
    updated = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        },
        headers=system_admin_headers,
    )
    assert updated.status_code == 200
    verified = catalog_service.verify_catalog_document(shipped_envelope_bytes())
    monkeypatch.setattr(
        catalog_service,
        "acquire_catalog_refresh_lock",
        AsyncMock(return_value=(True, "token-2")),
    )
    release_mock = AsyncMock()
    monkeypatch.setattr(catalog_service, "release_catalog_refresh_lock", release_mock)
    monkeypatch.setattr(
        catalog_fetch,
        "_fetch_catalog_document",
        AsyncMock(
            return_value=(
                "verified",
                {
                    "catalog": verified,
                    "envelope": shipped_envelope_dict(),
                    "etag": '"e1"',
                    "lastModified": None,
                },
            )
        ),
    )
    refreshed = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["status"] == "refreshed"
    assert refreshed.json()["source"] == "remote"
    assert refreshed.json()["catalogVersion"] == verified.catalog_version
    release_mock.assert_awaited_once_with("token-2")
    audits = await _audits("integration_catalog.refreshed")
    assert any(
        (row.new_value or {}).get("trigger") == "admin"
        and (row.new_value or {}).get("catalogVersion") == verified.catalog_version
        for row in audits
    )

    clock[0] = clock[0] + timedelta(seconds=61)
    monkeypatch.setattr(
        catalog_service,
        "acquire_catalog_refresh_lock",
        AsyncMock(return_value=(True, "token-3")),
    )
    monkeypatch.setattr(
        catalog_fetch,
        "_fetch_catalog_document",
        AsyncMock(
            return_value=(
                "error",
                {
                    "code": "catalog_state_oversize",
                    "message": "catalog state exceeds the size cap",
                },
            )
        ),
    )
    capped = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert capped.status_code == 413
    assert capped.json()["detail"]["code"] == "catalog_state_oversize"
    cap_audits = await _audits("integration_catalog.state_cap_refused")
    assert any(
        (row.new_value or {}).get("trigger") == "admin"
        and (row.new_value or {}).get("code") == "catalog_state_oversize"
        for row in cap_audits
    )


@pytest.mark.asyncio
async def test_admin_refresh_min_interval_throttles_rapid_calls(
    async_client: AsyncClient, system_admin_headers: dict[str, str], monkeypatch
):
    clock = [datetime(2026, 12, 20, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(catalog_state, "_utc_now", lambda: clock[0])
    updated = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        },
        headers=system_admin_headers,
    )
    assert updated.status_code == 200
    verified = catalog_service.verify_catalog_document(shipped_envelope_bytes())
    fetch = AsyncMock(
        return_value=(
            "verified",
            {
                "catalog": verified,
                "envelope": shipped_envelope_dict(),
                "etag": None,
                "lastModified": None,
            },
        )
    )
    monkeypatch.setattr(catalog_fetch, "_fetch_catalog_document", fetch)
    acquire = AsyncMock(side_effect=[(True, "tok-a"), (True, "tok-b"), (True, "tok-c")])
    release = AsyncMock()
    monkeypatch.setattr(catalog_service, "acquire_catalog_refresh_lock", acquire)
    monkeypatch.setattr(catalog_service, "release_catalog_refresh_lock", release)

    first = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "refreshed"
    assert fetch.await_count == 1

    throttled = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert throttled.status_code == 429
    assert throttled.json()["detail"]["code"] == "catalog_refresh_rate_limited"
    assert fetch.await_count == 1
    assert release.await_count == 2

    clock[0] = clock[0] + timedelta(seconds=61)
    later = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert later.status_code == 200, later.text
    assert later.json()["status"] == "unchanged"
    assert fetch.await_count == 2
    assert release.await_count == 3


@pytest.mark.asyncio
async def test_offline_import_is_effective_from_bundled_and_after_reset(
    async_client: AsyncClient, system_admin_headers: dict[str, str], monkeypatch
):
    test_anchor = combined_anchor()
    original_load = catalog_state.load_verified_catalog

    def _load_with_test_anchor(source, anchor=None, **kwargs):
        return original_load(source, test_anchor if anchor is None else anchor, **kwargs)

    monkeypatch.setattr(catalog_state, "load_verified_catalog", _load_with_test_anchor)
    raw, signed = signed_document(
        catalog_version="2026-12-20.42", generated_at="2026-12-20T06:00:00Z"
    )
    imported_version = signed["catalogVersion"]
    imported_digest = catalog_service.verify_catalog_document(
        raw, anchor=test_anchor, now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    ).catalog_digest
    patient_id = str(uuid.uuid4())

    async def catalog_view() -> dict:
        response = await async_client.get(
            f"/api/v1/integrations/catalog?patient_id={patient_id}",
            headers=system_admin_headers,
        )
        assert response.status_code == 200, response.text
        return response.json()["catalog"]

    before = await catalog_view()
    assert before["source"] == "bundled"
    assert before["catalogVersion"] != imported_version

    first_import = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        content=raw,
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert first_import.status_code == 200, first_import.text
    assert first_import.json()["status"] == "imported"
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.source["mode"] == "offline"
    after_import = await catalog_view()
    assert after_import["source"] == "offline"
    assert after_import["catalogVersion"] == imported_version
    assert after_import["catalogDigest"] == imported_digest

    reset = await async_client.post(
        "/api/v1/admin/integrations/catalog/reset", headers=system_admin_headers
    )
    assert reset.status_code == 200
    after_reset = await catalog_view()
    assert after_reset["source"] == "bundled"
    assert after_reset["catalogVersion"] != imported_version

    second_import = await async_client.post(
        "/api/v1/admin/integrations/catalog/import",
        content=raw,
        headers={**system_admin_headers, "content-type": "application/json"},
    )
    assert second_import.status_code == 200, second_import.text
    assert second_import.json()["status"] == "imported"
    after_reset_import = await catalog_view()
    assert after_reset_import["source"] == "offline"
    assert after_reset_import["catalogVersion"] == imported_version
    assert after_reset_import["catalogDigest"] == imported_digest


@pytest.mark.asyncio
async def test_admin_refresh_source_changed_during_fetch_returns_typed_409(
    async_client: AsyncClient, system_admin_headers: dict[str, str], monkeypatch
):
    source = await async_client.post(
        "/api/v1/admin/integrations/catalog/source",
        json={
            "mode": "remote",
            "url": REMOTE_URL,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        },
        headers=system_admin_headers,
    )
    assert source.status_code == 200

    async def _flip_source_while_fetching(*_args, **_kwargs):
        async with AsyncSessionLocal() as other:
            row = await load_or_create_catalog_state(other)
            row.source = {
                "schemaVersion": 1,
                "mode": "bundled",
                "url": None,
                "autoRefresh": True,
                "refreshIntervalMinutes": 360,
            }
            from sqlalchemy.orm.attributes import flag_modified

            flag_modified(row, "source")
            await other.commit()
        return ("error", {"code": "unreachable", "message": "unreachable"})

    monkeypatch.setattr(
        catalog_fetch,
        "_fetch_catalog_document",
        AsyncMock(side_effect=_flip_source_while_fetching),
    )
    monkeypatch.setattr(
        catalog_service,
        "acquire_catalog_refresh_lock",
        AsyncMock(return_value=(True, "tok-race")),
    )
    release_mock = AsyncMock()
    monkeypatch.setattr(catalog_service, "release_catalog_refresh_lock", release_mock)

    raced = await async_client.post(
        "/api/v1/admin/integrations/catalog/refresh", headers=system_admin_headers
    )
    assert raced.status_code == 409, raced.text
    assert raced.json()["detail"]["code"] == "catalog_source_changed"
    release_mock.assert_awaited_once_with("tok-race")
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.source["mode"] == "bundled"
        # The stale fetch outcome was discarded, not persisted as a failure.
        assert not row.state.get("lastError")
