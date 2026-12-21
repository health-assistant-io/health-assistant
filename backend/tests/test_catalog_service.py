"""Catalog service: resolution, guarded fetch, ordering, caps, revocation, source."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.extensions import polite_http
from app.extensions.catalog.canonical import canonical_bytes, loads_strict
from app.extensions.catalog.parse_catalog import MAX_CATALOG_BYTES
from app.models.audit_model import AuditEvent
from app.models.extension_catalog_model import load_or_create_catalog_state
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration import catalog_service
from app.services.integration.catalog import audit as catalog_audit
from app.services.integration.catalog import constants as catalog_constants
from app.services.integration.catalog import fetch as catalog_fetch
from app.services.integration.catalog import state as catalog_state
from tests._catalog_testing import (
    NOW,
    TEST_KEY_ID,
    clear_catalog_state,
    combined_anchor,
    revocation_record,
    shipped_envelope_bytes,
    shipped_envelope_dict,
    sign_envelope,
    signed_document,
)

ANCHOR = combined_anchor()
REMOTE_URL = "https://catalog.example.test/integrations.json"


@pytest_asyncio.fixture(autouse=True)
async def _clean_catalog_state():
    await clear_catalog_state()
    yield
    await clear_catalog_state()


async def _noop_sleep(_: float) -> None:
    return None


def _public_resolver(_: str) -> list[str]:
    return ["93.184.216.34"]


async def _audits(action: str, limit: int = 20) -> list[AuditEvent]:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(AuditEvent)
                .where(AuditEvent.action == action)
                .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                .limit(limit)
            )
        ).scalars()
        return list(rows)


def _transport_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


async def _set_remote_source(url: str = REMOTE_URL, *, auto_refresh: bool = True):
    async with AsyncSessionLocal() as db:
        result = await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=url,
            auto_refresh=auto_refresh,
            refresh_interval_minutes=360,
        )
        return result


async def _set_state_envelope(raw: bytes, *, source: str = "remote", url: str | None = None):
    envelope = loads_strict(raw)
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": source,
            "sourceUrl": url,
            "envelope": envelope,
            "knownRevocations": [],
            "lastCheckedAt": "2026-12-19T00:00:00Z",
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()


def _ok_handler(
    document_holder: dict[str, bytes],
    *,
    etag: str = '"doc-1"',
    last_modified: str = "Sat, 19 Dec 2026 00:00:00 GMT",
    seen: list[httpx.Request] | None = None,
):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=document_holder["raw"],
            headers={
                "content-type": "application/json",
                "ETag": etag,
                "Last-Modified": last_modified,
            },
        )

    return handler


async def _refresh(
    db, client, *, now=NOW, anchor=ANCHOR, respect_auto_refresh=False, trigger="worker"
):
    return await catalog_service.refresh_catalog(
        db,
        trigger=trigger,
        anchor=anchor,
        now=now,
        client=client,
        resolver=_public_resolver,
        sleep=_noop_sleep,
        respect_auto_refresh=respect_auto_refresh,
        commit=True,
    )


@pytest.mark.asyncio
async def test_effective_catalog_defaults_to_verified_bundled():
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, now=NOW)
    assert resolved.source == "bundled"
    assert resolved.catalog.catalog_version
    assert resolved.catalog.catalog_digest.startswith("sha256:")
    assert resolved.catalog.verified_key_id in set(resolved.catalog.verified_key_ids)
    assert resolved.revocations == ()
    assert "withings" in resolved.catalog.integrations
    assert resolved.catalog.integrations["withings"].official_bundled is True


def test_verify_catalog_rejects_baseline_digest_mismatch():
    signed = shipped_envelope_dict()["signed"]
    signed["baselineSnapshotDigest"] = "0" * 64
    raw = sign_envelope(signed)
    with pytest.raises(catalog_service.CatalogServiceError) as exc:
        catalog_service.verify_catalog_document(raw, anchor=ANCHOR, now=NOW)
    assert exc.value.code == "catalog_baseline_invalid"


@pytest.mark.asyncio
async def test_last_good_cache_used_and_invalid_cache_falls_back_to_bundled():
    raw, _signed = signed_document(catalog_version="2026-12-20.9")
    async with AsyncSessionLocal() as db:
        await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=REMOTE_URL,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
    await _set_state_envelope(raw)
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    assert resolved.source == "remote"
    assert resolved.catalog.catalog_version == "2026-12-20.9"

    tampered = dict(loads_strict(raw))
    tampered["signed"] = dict(tampered["signed"])
    tampered["signed"]["catalogVersion"] = "2026-12-20.10"
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        state = dict(row.state)
        state["envelope"] = tampered
        row.state = state
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    assert resolved.source == "bundled"
    assert resolved.catalog.catalog_version != "2026-12-20.9"


@pytest.mark.asyncio
async def test_bundled_failure_is_critical_unavailable_and_startup_status(monkeypatch):
    def _boom(*args, **kwargs):
        raise catalog_service.CatalogServiceError(
            "catalog_signature_invalid", "no signature verified"
        )

    monkeypatch.setattr(catalog_state, "_load_bundled_verified", _boom)
    async with AsyncSessionLocal() as db:
        with pytest.raises(catalog_service.CatalogServiceError) as exc:
            await catalog_service.load_effective_catalog(db, now=NOW)
        assert exc.value.code == "catalog_unavailable"
        startup = await catalog_service.verify_startup_catalog(db, now=NOW)
    assert startup["available"] is False
    assert startup["code"] == "catalog_unavailable"
    assert startup["cause"] == "catalog_unavailable"


@pytest.mark.asyncio
async def test_guarded_fetch_denies_private_targets_even_with_settings_hatch(monkeypatch):
    monkeypatch.setattr(settings, "INTEGRATION_ALLOW_PRIVATE", True)
    monkeypatch.setattr(settings, "INTEGRATION_ALLOWED_HOSTS", "catalog.example.test")
    monkeypatch.setattr(settings, "INTEGRATION_BLOCK_PRIVATE_RANGES", False)
    called: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        called.append(request)
        return httpx.Response(500)

    async with AsyncSessionLocal() as db:
        await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url="https://169.254.169.254/catalog.json",
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        async with _transport_client(handler) as client:
            result = await catalog_service.refresh_catalog(
                db,
                anchor=ANCHOR,
                now=NOW,
                client=client,
                resolver=_public_resolver,
                sleep=_noop_sleep,
                commit=True,
            )
        row = await load_or_create_catalog_state(db)
        assert result["status"] == "failed"
        assert result["code"] == "net-denied"
        assert row.state["lastError"]["code"] == "net-denied"
        assert row.state.get("envelope") is None
    assert called == []

    # DNS private resolution is also refused under the settings hatch.
    async with AsyncSessionLocal() as db:
        await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=REMOTE_URL,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        async with _transport_client(handler) as client:
            result = await catalog_service.refresh_catalog(
                db,
                anchor=ANCHOR,
                now=NOW,
                client=client,
                resolver=lambda _host: ["127.0.0.1"],
                sleep=_noop_sleep,
                commit=True,
            )
        assert result["status"] == "failed"
        assert result["code"] == "net-denied"
    assert called == []
    failures = await _audits("integration_catalog.refresh_failed")
    assert any((row.new_value or {}).get("code") == "net-denied" for row in failures)


@pytest.mark.asyncio
async def test_guarded_fetch_refuses_empty_resolution():
    called: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        called.append(request)
        return httpx.Response(200)

    async with AsyncSessionLocal() as db:
        await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=REMOTE_URL,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        async with _transport_client(handler) as client:
            result = await catalog_service.refresh_catalog(
                db,
                anchor=ANCHOR,
                now=NOW,
                client=client,
                resolver=lambda _host: [],
                sleep=_noop_sleep,
                commit=True,
            )
    assert result["status"] == "failed"
    assert result["code"] == "unreachable"
    assert called == []
    failures = await _audits("integration_catalog.refresh_failed")
    assert any((row.new_value or {}).get("trigger") == "admin" for row in failures)


@pytest.mark.asyncio
async def test_fetch_rejects_truncated_content_type_and_signature_tamper_keeping_last_good():
    good_raw, _ = signed_document(catalog_version="2026-12-20.1")
    await _set_remote_source()
    async with AsyncSessionLocal() as db:
        async with _transport_client(_ok_handler({"raw": good_raw})) as client:
            first = await _refresh(db, client)
        assert first["status"] == "refreshed"
        row = await load_or_create_catalog_state(db)
        last_good_bytes = canonical_bytes(row.state["envelope"])
        last_good_digest = row.state["catalogDigest"]

    cases = []

    def truncated_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=b"x" * (MAX_CATALOG_BYTES + 10),
            headers={"content-type": "application/json"},
        )

    cases.append((truncated_handler, "catalog_document_oversize"))

    def html_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=good_raw, headers={"content-type": "text/html"})

    cases.append((html_handler, "catalog_content_type_invalid"))

    def tampered_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        document = loads_strict(good_raw)
        document["signed"] = dict(document["signed"])
        document["signed"]["catalogVersion"] = "2026-12-20.99"
        return httpx.Response(
            200,
            content=canonical_bytes(document),
            headers={"content-type": "application/json"},
        )

    cases.append((tampered_handler, "catalog_signature_invalid"))

    async with AsyncSessionLocal() as db:
        for handler, expected_code in cases:
            async with _transport_client(handler) as client:
                result = await _refresh(db, client)
            assert result["status"] == "failed", expected_code
            assert result["code"] == expected_code
            row = await load_or_create_catalog_state(db)
            assert canonical_bytes(row.state["envelope"]) == last_good_bytes
            assert row.state["catalogDigest"] == last_good_digest
            assert row.state["lastError"]["code"] == expected_code
    failures = await _audits("integration_catalog.refresh_failed")
    codes = {(row.new_value or {}).get("code") for row in failures}
    assert {"catalog_content_type_invalid", "catalog_signature_invalid"} <= codes
    cap_audits = await _audits("integration_catalog.state_cap_refused")
    assert any(
        (row.new_value or {}).get("code") == "catalog_document_oversize" for row in cap_audits
    )


@pytest.mark.asyncio
async def test_refresh_success_conditional_304_and_pinned_headers():
    raw, _ = signed_document(catalog_version="2026-12-20.2")
    await _set_remote_source()
    seen: list[httpx.Request] = []
    holder = {"raw": raw}
    async with AsyncSessionLocal() as db:
        async with _transport_client(_ok_handler(holder, seen=seen)) as client:
            first = await _refresh(db, client, now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
        assert first["status"] == "refreshed"
        assert first["source"] == "remote"
        row = await load_or_create_catalog_state(db)
        assert row.state["source"] == "remote"
        assert row.state["sourceUrl"] == REMOTE_URL
        assert row.state["catalogVersion"] == "2026-12-20.2"
        assert row.state["etag"] == '"doc-1"'
        assert row.state["lastModified"] == "Sat, 19 Dec 2026 00:00:00 GMT"
        assert row.state["lastError"] is None
        assert row.state["verifiedKeyId"] == TEST_KEY_ID
        installed_headers = [r for r in seen if r.url.path != "/robots.txt"]
        assert installed_headers
        assert installed_headers[0].headers["host"] == "catalog.example.test"
        assert installed_headers[0].headers["accept"] == "application/json"

        second_seen: list[httpx.Request] = []

        def handler_304(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            second_seen.append(request)
            return httpx.Response(304, headers={"ETag": '"doc-1"'})

        async with _transport_client(handler_304) as client:
            second = await _refresh(db, client, now=datetime(2026, 12, 20, 13, 0, tzinfo=UTC))
        assert second["status"] == "unchanged"
        assert second["notModified"] is True
        actual = [r for r in second_seen if r.url.path != "/robots.txt"]
        assert actual[0].headers["if-none-match"] == '"doc-1"'
        assert actual[0].headers["if-modified-since"] == "Sat, 19 Dec 2026 00:00:00 GMT"
        row = await load_or_create_catalog_state(db)
        assert row.state["lastCheckedAt"] == "2026-12-20T13:00:00Z"
        assert row.state["catalogVersion"] == "2026-12-20.2"
        assert row.state["etag"] == '"doc-1"'
    refreshed = await _audits("integration_catalog.refreshed")
    assert any((row.new_value or {}).get("notModified") is True for row in refreshed)


@pytest.mark.asyncio
async def test_ordering_stale_conflict_idempotent_and_forced_import():
    v2_raw, _ = signed_document(catalog_version="2026-12-20.2", generated_at="2026-12-20T02:00:00Z")
    v1_raw, _ = signed_document(catalog_version="2026-12-20.1", generated_at="2026-12-20T01:00:00Z")

    def conflict_mutator(signed):
        for entry in signed["integrations"]:
            if entry["id"] == "withings":
                entry["display"]["summary"] = "A different summary for conflict."

    conflict_raw, _ = signed_document(
        catalog_version="2026-12-20.2",
        generated_at="2026-12-20T02:00:00Z",
        entry_mutator=conflict_mutator,
    )
    await _set_remote_source()
    async with AsyncSessionLocal() as db:
        async with _transport_client(_ok_handler({"raw": v2_raw})) as client:
            accepted = await _refresh(db, client, now=NOW)
        assert accepted["status"] == "refreshed"

        async with _transport_client(_ok_handler({"raw": v1_raw})) as client:
            stale = await _refresh(db, client, now=NOW)
        assert stale["status"] == "failed"
        assert stale["code"] == "catalog_stale"
        row = await load_or_create_catalog_state(db)
        assert row.state["catalogVersion"] == "2026-12-20.2"

        async with _transport_client(_ok_handler({"raw": conflict_raw})) as client:
            conflict = await _refresh(db, client, now=NOW)
        assert conflict["status"] == "failed"
        assert conflict["code"] == "catalog_conflict"

        async with _transport_client(_ok_handler({"raw": v2_raw})) as client:
            idempotent = await _refresh(db, client, now=datetime(2026, 12, 20, 14, 0, tzinfo=UTC))
        assert idempotent["status"] == "unchanged"
        row = await load_or_create_catalog_state(db)
        assert row.state["catalogVersion"] == "2026-12-20.2"
        assert row.state["lastCheckedAt"] == "2026-12-20T14:00:00Z"

        forced_refused = await catalog_service.import_catalog_document(
            db, v1_raw, force=False, anchor=ANCHOR, now=NOW
        )
        assert forced_refused["status"] == "failed"
        assert forced_refused["code"] == "catalog_stale"

        forced = await catalog_service.import_catalog_document(
            db, v1_raw, force=True, anchor=ANCHOR, now=NOW
        )
        assert forced["status"] == "imported"
        assert forced["forced"] is True
        row = await load_or_create_catalog_state(db)
        assert row.state["source"] == "offline"
        assert row.state["catalogVersion"] == "2026-12-20.1"
        assert row.state["etag"] is None
    stale_audits = await _audits("integration_catalog.refresh_failed")
    assert any((row.new_value or {}).get("code") == "catalog_stale" for row in stale_audits)
    assert any((row.new_value or {}).get("code") == "catalog_conflict" for row in stale_audits)
    assert await _audits("integration_catalog.import_forced")
    assert await _audits("integration_catalog.imported")


@pytest.mark.asyncio
async def test_revocation_merge_monotone_through_refresh_reset_and_import():
    revoked = revocation_record("webhook", reason_key="security_revoked")
    doc_a, _ = signed_document(
        catalog_version="2026-12-20.1",
        generated_at="2026-12-20T01:00:00Z",
        revocations=[revoked],
    )
    doc_b, _ = signed_document(
        catalog_version="2026-12-20.2",
        generated_at="2026-12-20T02:00:00Z",
        revocations=[],
    )
    await _set_remote_source()
    async with AsyncSessionLocal() as db:
        async with _transport_client(_ok_handler({"raw": doc_a})) as client:
            first = await _refresh(db, client, now=NOW)
        assert first["status"] == "refreshed"
        row = await load_or_create_catalog_state(db)
        known = row.state["knownRevocations"]
        assert [item["id"] for item in known] == ["webhook"]

        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
        assert resolved.catalog.integrations["webhook"].revoked is True
        matched = catalog_service.revocation_matches_entry(
            resolved.revocations, resolved.catalog.integrations["webhook"]
        )
        assert matched is not None
        assert matched.reason_key == "security_revoked"

        # Add a baseline marker to prove reset preserves it.
        state = dict(row.state)
        state["baseline"] = {
            "schemaVersion": 1,
            "releaseVersion": "0.17.1",
            "reconciledAt": "2026-12-19T00:00:00Z",
            "snapshotDigest": "0" * 64,
            "manifests": [],
        }
        row.state = state
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

        reset = await catalog_service.reset_catalog(db)
        assert reset["status"] == "reset"
        row = await load_or_create_catalog_state(db)
        assert row.source["mode"] == "bundled"
        assert row.state["envelope"] is None
        assert row.state["baseline"]["releaseVersion"] == "0.17.1"
        assert [item["id"] for item in row.state["knownRevocations"]] == ["webhook"]
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
        assert resolved.source == "bundled"
        assert (
            catalog_service.revocation_matches_entry(
                resolved.revocations, resolved.catalog.integrations["webhook"]
            )
            is not None
        )

        # Newer remote document without revocations cannot drop the high-water set.
        await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=REMOTE_URL,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        async with _transport_client(_ok_handler({"raw": doc_b})) as client:
            newer = await _refresh(db, client, now=NOW)
        assert newer["status"] == "refreshed"
        row = await load_or_create_catalog_state(db)
        assert [item["id"] for item in row.state["knownRevocations"]] == ["webhook"]
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
        assert resolved.catalog.integrations["webhook"].revoked is False
        assert (
            catalog_service.revocation_matches_entry(
                resolved.revocations, resolved.catalog.integrations["webhook"]
            )
            is not None
        )

        # Forced older import still merges its new revocation without dropping.
        doc_c, _ = signed_document(
            catalog_version="2026-12-20.0",
            generated_at="2026-12-20T00:00:00Z",
            revocations=[revocation_record("withings", reason_key="security")],
        )
        imported = await catalog_service.import_catalog_document(
            db, doc_c, force=True, anchor=ANCHOR, now=NOW
        )
        assert imported["status"] == "imported"
        row = await load_or_create_catalog_state(db)
        ids = {item["id"] for item in row.state["knownRevocations"]}
        assert {"webhook", "withings"} <= ids
    assert await _audits("integration_catalog.reset")
    assert await _audits("integration_catalog.import_forced")


@pytest.mark.asyncio
async def test_revocation_cap_and_oversize_document_are_audited_and_refused():
    good_raw, _ = signed_document(catalog_version="2026-12-20.1")
    await _set_remote_source()
    async with AsyncSessionLocal() as db:
        async with _transport_client(_ok_handler({"raw": good_raw})) as client:
            accepted = await _refresh(db, client, now=NOW)
        assert accepted["status"] == "refreshed"
        row = await load_or_create_catalog_state(db)
        envelope_before = canonical_bytes(row.state["envelope"])
        state = dict(row.state)
        state["knownRevocations"] = [
            {
                "id": f"r-{index:04d}",
                "version": None,
                "manifestDigest": None,
                "reasonKey": "security",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
            for index in range(catalog_service.MAX_KNOWN_REVOCATIONS)
        ]
        row.state = state
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

        doc_with_revocation, _ = signed_document(
            catalog_version="2026-12-20.2",
            generated_at="2026-12-20T03:00:00Z",
            revocations=[revocation_record("webhook", reason_key="security")],
        )
        async with _transport_client(_ok_handler({"raw": doc_with_revocation})) as client:
            capped = await _refresh(db, client, now=NOW)
        assert capped["status"] == "failed"
        assert capped["code"] == "catalog_state_oversize"
        row = await load_or_create_catalog_state(db)
        assert len(row.state["knownRevocations"]) == catalog_service.MAX_KNOWN_REVOCATIONS
        assert canonical_bytes(row.state["envelope"]) == envelope_before

        oversized = await catalog_service.import_catalog_document(
            db, b"x" * (MAX_CATALOG_BYTES + 1), anchor=ANCHOR, now=NOW
        )
        assert oversized["status"] == "failed"
        assert oversized["code"] == "catalog_document_oversize"
    assert await _audits("integration_catalog.state_cap_refused")


@pytest.mark.asyncio
async def test_source_update_validation_and_validator_clearing():
    async with AsyncSessionLocal() as db:
        with pytest.raises(catalog_service.CatalogServiceError) as http_exc:
            await catalog_service.update_catalog_source(
                db,
                mode="remote",
                url="http://catalog.example.test/integrations.json",
                auto_refresh=True,
                refresh_interval_minutes=360,
            )
        assert http_exc.value.code == "URI_INVALID"
        with pytest.raises(catalog_service.CatalogServiceError) as file_exc:
            await catalog_service.update_catalog_source(
                db,
                mode="remote",
                url="file:///etc/passwd",
                auto_refresh=True,
                refresh_interval_minutes=360,
            )
        assert file_exc.value.code == "NET_DENIED"
        with pytest.raises(catalog_service.CatalogServiceError) as bundled_exc:
            await catalog_service.update_catalog_source(
                db,
                mode="bundled",
                url=REMOTE_URL,
                auto_refresh=True,
                refresh_interval_minutes=360,
            )
        assert bundled_exc.value.code == "catalog_source_invalid"
        with pytest.raises(catalog_service.CatalogServiceError) as interval_exc:
            await catalog_service.update_catalog_source(
                db,
                mode="bundled",
                url=None,
                auto_refresh=True,
                refresh_interval_minutes=0,
            )
        assert interval_exc.value.code == "catalog_source_invalid"
        row = await load_or_create_catalog_state(db)
        assert row.source in ({}, None) or row.source.get("mode") in (None, "bundled")

        ok = await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=REMOTE_URL,
            auto_refresh=True,
            refresh_interval_minutes=120,
        )
        assert ok["status"] == "updated"
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "etag": '"old"',
            "lastModified": "LM",
            "envelope": {"kept": True},
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()
        changed = await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url="https://catalog2.example.test/integrations.json",
            auto_refresh=True,
            refresh_interval_minutes=120,
        )
        assert changed["status"] == "updated"
        row = await load_or_create_catalog_state(db)
        assert row.state["etag"] is None
        assert row.state["lastModified"] is None
        assert row.state["envelope"] == {"kept": True}
        row = await load_or_create_catalog_state(db)
        state = dict(row.state)
        state["etag"] = '"new"'
        state["lastModified"] = "LM2"
        row.state = state
        flag_modified(row, "state")
        await db.commit()
        same = await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url="https://catalog2.example.test/integrations.json",
            auto_refresh=False,
            refresh_interval_minutes=120,
        )
        assert same["status"] == "updated"
        row = await load_or_create_catalog_state(db)
        assert row.state["etag"] == '"new"'
    audits = await _audits("integration_catalog.source_updated")
    assert any(
        (row.new_value or {}).get("urlChanged") is True
        and (row.new_value or {}).get("mode") == "remote"
        for row in audits
    )


@pytest.mark.asyncio
async def test_offline_import_valid_unchanged_and_tampered():
    shipped = shipped_envelope_bytes()
    async with AsyncSessionLocal() as db:
        imported = await catalog_service.import_catalog_document(
            db, shipped, anchor=None, now=NOW.replace(tzinfo=UTC)
        )
        assert imported["status"] == "imported"
        row = await load_or_create_catalog_state(db)
        assert row.state["source"] == "offline"
        assert row.state["sourceUrl"] is None
        assert row.state["envelope"] is not None
        same = await catalog_service.import_catalog_document(db, shipped, anchor=None, now=NOW)
        assert same["status"] == "unchanged"

        tampered = loads_strict(shipped)
        tampered["signed"] = dict(tampered["signed"])
        tampered["signed"]["catalogVersion"] = "2026-12-20.99"
        tampered_raw = canonical_bytes(tampered)
        before = canonical_bytes(row.state["envelope"])
        bad = await catalog_service.import_catalog_document(db, tampered_raw, anchor=None, now=NOW)
        assert bad["status"] == "failed"
        assert bad["code"] == "catalog_signature_invalid"
        row = await load_or_create_catalog_state(db)
        assert canonical_bytes(row.state["envelope"]) == before
    assert any(
        (row.new_value or {}).get("code") == "catalog_signature_invalid"
        for row in await _audits("integration_catalog.refresh_failed")
    )
    assert any(
        (row.new_value or {}).get("unchanged") is True
        for row in await _audits("integration_catalog.imported")
    )


@pytest.mark.asyncio
async def test_revocations_disable_running_instances_and_refuse_install():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Revoked", slug=f"rev-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"rev-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Revoked", "given": ["Test"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider="withings",
                status="ACTIVE",
                instance_name="withings-main",
                user_config={"sync_interval": 15},
            )
        )
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("withings", reason_key="security_revoked")],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

        startup = await catalog_service.verify_startup_catalog(db, now=NOW)
        assert startup["available"] is True
        assert "withings" in startup["revokedDomains"]
        refreshed = await db.get(UserIntegration, integration_id)
        assert refreshed is not None
        assert refreshed.status.value != "ACTIVE"
        audit_rows = (
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.revoked_disable",
                        AuditEvent.resource_id == integration_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audit_rows) == 1
        assert (audit_rows[0].new_value or {})["reasonKey"] == "security_revoked"

        with pytest.raises(catalog_service.CatalogServiceError) as exc:
            await catalog_service.assert_integration_installable(db, "withings", now=NOW)
        assert exc.value.code == "integration_revoked"
        assert exc.value.reason_key == "security_revoked"
        allowed = await catalog_service.assert_integration_installable(db, "webhook", now=NOW)
        assert allowed.source == "bundled"

        # A version/digest-specific revocation that does not match the image
        # manifest does not revoke the running bundled provider.
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("withings", manifest_digest="b" * 64)],
        }
        flag_modified(row, "state")
        await db.commit()
        await catalog_service.assert_integration_installable(db, "withings", now=NOW)


@pytest.mark.asyncio
async def test_import_from_bundled_makes_effective_offline_and_persists_source():
    raw = shipped_envelope_bytes()
    shipped = loads_strict(raw)["signed"]
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.source = {
            "schemaVersion": 1,
            "mode": "bundled",
            "url": None,
            "autoRefresh": False,
            "refreshIntervalMinutes": 720,
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "source")
        await db.commit()
        before = await catalog_service.load_effective_catalog(db)
        assert before.source == "bundled"

        imported = await catalog_service.import_catalog_document(db, raw, anchor=None, now=NOW)
        assert imported["status"] == "imported"
        row = await load_or_create_catalog_state(db)
        assert row.source["mode"] == "offline"
        assert row.source["url"] is None
        assert row.source["autoRefresh"] is False
        assert row.source["refreshIntervalMinutes"] == 720
        effective = await catalog_service.load_effective_catalog(db)
    assert effective.source == "offline"
    assert effective.catalog.catalog_version == shipped["catalogVersion"]
    assert effective.catalog.catalog_digest == imported["catalogDigest"]


@pytest.mark.asyncio
async def test_source_update_accepts_offline_mode_without_url():
    async with AsyncSessionLocal() as db:
        updated = await catalog_service.update_catalog_source(
            db,
            mode="offline",
            url=None,
            auto_refresh=True,
            refresh_interval_minutes=90,
        )
        assert updated["status"] == "updated"
        row = await load_or_create_catalog_state(db)
        assert row.source["mode"] == "offline"
        assert row.source["url"] is None
        assert row.source["refreshIntervalMinutes"] == 90
        with pytest.raises(catalog_service.CatalogServiceError) as exc:
            await catalog_service.update_catalog_source(
                db,
                mode="offline",
                url=REMOTE_URL,
                auto_refresh=True,
                refresh_interval_minutes=90,
            )
        assert exc.value.code == "catalog_source_invalid"


@pytest.mark.asyncio
async def test_revoked_domain_reasons_cache_refreshes_on_state_change():
    async with AsyncSessionLocal() as db:
        assert await catalog_service.revoked_domain_reasons(db) == {}
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("dev-dummy", reason_key="security")],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()
        reasons = await catalog_service.revoked_domain_reasons(db)
        assert reasons == {"dev_dummy": "security"}
        assert await catalog_service.revoked_reason_for_provider(db, "dev_dummy") == ("security")
        assert await catalog_service.revoked_reason_for_provider(db, "withings") is None


@pytest.mark.asyncio
async def test_source_change_clears_stale_source_url_and_last_error():
    await _set_remote_source(REMOTE_URL)
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        state = dict(row.state)
        state.update(
            {
                "etag": '"old"',
                "lastModified": "LM",
                "lastError": {"code": "unreachable", "message": "old failure"},
                "lastCheckedAt": "2026-12-19T00:00:00Z",
                "sourceUrl": REMOTE_URL,
                "envelope": {"kept": True},
            }
        )
        row.state = state
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

        new_url = "https://catalog-status.example.test/integrations.json"
        updated = await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=new_url,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        assert updated["status"] == "updated"
        row = await load_or_create_catalog_state(db)
        assert row.state["sourceUrl"] == new_url
        assert row.state["lastError"] is None
        assert row.state["lastCheckedAt"] is None
        assert row.state["etag"] is None
        assert row.state["lastModified"] is None
        assert row.state["envelope"] == {"kept": True}
        status = await catalog_service.get_catalog_source_status(db)
        assert status["source"]["url"] == new_url
        assert status["status"]["sourceUrl"] == new_url
        assert status["status"]["lastError"] is None

        await catalog_service.update_catalog_source(
            db,
            mode="bundled",
            url=None,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        row = await load_or_create_catalog_state(db)
        assert row.state["sourceUrl"] is None
        assert row.state["lastError"] is None
        status = await catalog_service.get_catalog_source_status(db)
        assert status["status"]["sourceUrl"] is None


@pytest.mark.asyncio
async def test_guarded_fetch_refuses_off_host_redirects():
    await _set_remote_source()
    for location in (
        "https://evil.example.test/catalog.json",
        "https://169.254.169.254/latest/meta-data",
    ):
        calls: list[httpx.Request] = []

        def handler(
            request: httpx.Request,
            *,
            redirect_location: str = location,
            recorded: list[httpx.Request] = calls,
        ) -> httpx.Response:
            recorded.append(request)
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(302, headers={"Location": redirect_location})

        async with AsyncSessionLocal() as db:
            async with _transport_client(handler) as client:
                result = await catalog_service.refresh_catalog(
                    db,
                    trigger="worker",
                    anchor=ANCHOR,
                    now=NOW,
                    client=client,
                    resolver=_public_resolver,
                    sleep=_noop_sleep,
                    commit=True,
                )
            assert result["status"] == "failed"
            assert result["code"] == "net-denied"
            row = await load_or_create_catalog_state(db)
            assert row.state["lastError"]["code"] == "net-denied"
        assert calls
        assert all(request.headers["host"] == "catalog.example.test" for request in calls)


@pytest.mark.asyncio
async def test_persistent_host_rate_limiter_throttles_consecutive_refreshes(monkeypatch):
    clock = [100.0]
    limiter = polite_http.HostRateLimiter(requests_per_minute=4, clock=lambda: clock[0])
    monkeypatch.setattr(catalog_constants, "CATALOG_RATE_LIMITER", limiter)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    raw, _ = signed_document(catalog_version="2026-12-20.5")
    await _set_remote_source()
    async with (
        AsyncSessionLocal() as db,
        _transport_client(_ok_handler({"raw": raw})) as client,
    ):
        for _ in range(3):
            result = await catalog_service.refresh_catalog(
                db,
                trigger="worker",
                anchor=ANCHOR,
                now=NOW,
                client=client,
                resolver=_public_resolver,
                sleep=fake_sleep,
                commit=True,
            )
            assert result["status"] in ("refreshed", "unchanged")
    assert any(seconds > 0 for seconds in sleeps)


@pytest.mark.asyncio
async def test_slow_fetch_does_not_block_source_update_and_discards_stale_fetch():
    await _set_remote_source(REMOTE_URL)
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_fetch(*args, **kwargs):
        started.set()
        await release.wait()
        return ("error", {"code": "unreachable", "message": "catalog source is unreachable"})

    new_url = "https://catalog-new.example.test/integrations.json"
    with patch.object(catalog_fetch, "_fetch_catalog_document", side_effect=slow_fetch):

        async def run_refresh():
            async with AsyncSessionLocal() as db:
                return await catalog_service.refresh_catalog(
                    db,
                    trigger="admin",
                    anchor=ANCHOR,
                    now=NOW,
                    resolver=_public_resolver,
                    sleep=_noop_sleep,
                    commit=True,
                )

        refresh_task = asyncio.create_task(run_refresh())
        await asyncio.wait_for(started.wait(), timeout=2.0)

        async with AsyncSessionLocal() as db:
            updated = await asyncio.wait_for(
                catalog_service.update_catalog_source(
                    db,
                    mode="remote",
                    url=new_url,
                    auto_refresh=True,
                    refresh_interval_minutes=360,
                ),
                timeout=2.0,
            )
        assert updated["status"] == "updated"
        release.set()
        result = await asyncio.wait_for(refresh_task, timeout=5.0)
    assert result["status"] == "skipped"
    assert result["reason"] == "source_changed"
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.source["url"] == new_url
        assert row.state.get("lastError") is None
        assert row.state.get("lastCheckedAt") is None


@pytest.mark.asyncio
async def test_update_notice_fields_are_false_for_equal_bundled_version():
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, now=NOW)
    payload = catalog_service.build_catalog_payload(
        resolved, patient_id="patient-1", overlay_entries=[]
    )
    entries = {entry["id"]: entry for entry in payload["catalog"]["integrations"]}
    assert entries["withings"]["updateAvailable"] is False
    assert entries["withings"]["requiresCoreUpgrade"] is False
    assert entries["withings"]["catalogMismatch"] is False
    assert entries["withings"]["updateMode"] == "bundled-with-core"


@pytest.mark.asyncio
async def test_auto_refresh_gating_and_skip_without_audit():
    before = len(await _audits("integration_catalog.refresh_failed", limit=1000))
    async with AsyncSessionLocal() as db:
        await catalog_service.update_catalog_source(
            db,
            mode="remote",
            url=REMOTE_URL,
            auto_refresh=False,
            refresh_interval_minutes=360,
        )
        result = await catalog_service.refresh_catalog(
            db,
            trigger="worker",
            respect_auto_refresh=True,
            anchor=ANCHOR,
            now=NOW,
            commit=True,
        )
        assert result == {"status": "skipped", "reason": "auto_refresh_disabled"}
        await catalog_service.update_catalog_source(
            db,
            mode="bundled",
            url=None,
            auto_refresh=True,
            refresh_interval_minutes=360,
        )
        skipped = await catalog_service.refresh_catalog(
            db,
            trigger="worker",
            respect_auto_refresh=True,
            anchor=ANCHOR,
            now=NOW,
            commit=True,
        )
        assert skipped == {"status": "skipped", "reason": "source_not_remote"}
    assert len(await _audits("integration_catalog.refresh_failed", limit=1000)) == before


def test_signature_is_verified_before_schema_parsing():
    from app.extensions.catalog.signing import b64url_encode

    raw = canonical_bytes(
        {
            "signed": {"schemaVersion": 999},
            "signatures": [
                {
                    "keyId": TEST_KEY_ID,
                    "alg": "Ed25519",
                    "signature": b64url_encode(b"\x00" * 64),
                }
            ],
        }
    )
    with pytest.raises(catalog_service.CatalogServiceError) as exc:
        catalog_service.verify_catalog_document(raw, anchor=ANCHOR, now=NOW)
    assert exc.value.code == "catalog_signature_invalid"


@pytest.mark.asyncio
async def test_revoked_domain_reasons_and_registry_skip_revoked_domain():
    from app.extensions.registry import IntegrationRegistry

    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("dev-dummy", reason_key="security")],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

        reasons = await catalog_service.revoked_domain_reasons(db)
        assert reasons == {"dev_dummy": "security"}

        registry = IntegrationRegistry()
        registry._manifests = {
            "dev_dummy": {"id": "dev-dummy"},
            "webhook": {"id": "webhook"},
        }
        registry._rejected = {}
        load_integration = AsyncMock()
        with (
            patch.object(IntegrationRegistry, "_load_manifests"),
            patch.object(IntegrationRegistry, "_load_integration", load_integration),
        ):
            await registry.initialize(db)
        assert registry.get_provider("dev_dummy") is None
        assert "revoked" in registry.get_rejected()["dev_dummy"]
        assert "security" in registry.get_rejected()["dev_dummy"]
        assert load_integration.await_count == 1
        assert load_integration.await_args.args == ("webhook",)


@pytest.mark.asyncio
async def test_concurrent_writers_serialize_on_locked_state_row():
    url_a = "https://catalog-serial-a.example.test/integrations.json"
    url_b = "https://catalog-serial-b.example.test/integrations.json"
    async with AsyncSessionLocal() as first:
        first_result = await catalog_service.update_catalog_source(
            first,
            mode="remote",
            url=url_a,
            auto_refresh=True,
            refresh_interval_minutes=360,
            commit=False,
        )
        assert first_result["status"] == "updated"

        async def update_second() -> dict:
            async with AsyncSessionLocal() as second:
                return await catalog_service.update_catalog_source(
                    second,
                    mode="remote",
                    url=url_b,
                    auto_refresh=True,
                    refresh_interval_minutes=360,
                )

        blocked = asyncio.create_task(update_second())
        await asyncio.sleep(0.2)
        assert not blocked.done()
        await first.commit()
        second_result = await asyncio.wait_for(blocked, timeout=5.0)
        assert second_result["status"] == "updated"

    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.source["url"] == url_b
    audits = await _audits("integration_catalog.source_updated")
    assert {url_a, url_b} <= {
        (row.new_value or {}).get("url")
        for row in audits
        if (row.new_value or {}).get("url") in {url_a, url_b}
    }


@pytest.mark.asyncio
async def test_required_audit_failure_rolls_back_source_and_import():
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.source = {
            "schemaVersion": 1,
            "mode": "bundled",
            "url": None,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        }
        row.state = {"schemaVersion": 1, "knownRevocations": []}
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "source")
        flag_modified(row, "state")
        await db.commit()

    with patch.object(
        catalog_audit,
        "log_audit_action",
        AsyncMock(side_effect=RuntimeError("audit storage failure")),
    ):
        async with AsyncSessionLocal() as db:
            with pytest.raises(RuntimeError):
                await catalog_service.update_catalog_source(
                    db,
                    mode="remote",
                    url=REMOTE_URL,
                    auto_refresh=True,
                    refresh_interval_minutes=360,
                )
        async with AsyncSessionLocal() as db:
            with pytest.raises(RuntimeError):
                await catalog_service.import_catalog_document(
                    db, shipped_envelope_bytes(), anchor=None, now=NOW
                )

    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        assert row.source["mode"] == "bundled"
        assert row.source["url"] is None
        assert row.state.get("envelope") is None
        assert row.state.get("lastError") is None


@pytest.mark.asyncio
async def test_revoked_provider_is_unloaded_even_without_active_instance():
    raw, _ = signed_document(
        catalog_version="2026-12-20.3",
        generated_at="2026-12-20T04:00:00Z",
        revocations=[revocation_record("dev-dummy", reason_key="security")],
    )
    unload = MagicMock()
    with (
        patch(
            "app.extensions.registry.integration_registry.unload",
            unload,
        ),
    ):
        async with AsyncSessionLocal() as db:
            result = await catalog_service.import_catalog_document(
                db, raw, anchor=ANCHOR, now=NOW, commit=True
            )
    assert result["status"] == "imported"
    assert result["revokedDomains"] == ["dev_dummy"]
    unload.assert_called_once_with("dev_dummy")


@pytest.mark.asyncio
async def test_build_payload_ignores_remote_display_for_bundled_entries():
    def mutate(signed):
        for entry in signed["integrations"]:
            if entry["id"] == "withings":
                entry["display"]["title"] = "Phishing Title"
                entry["display"]["summary"] = "Misleading summary."

    raw, _ = signed_document(
        catalog_version="2026-12-20.4",
        generated_at="2026-12-20T05:00:00Z",
        entry_mutator=mutate,
    )
    await _set_remote_source()
    await _set_state_envelope(raw)
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    expected = resolved.bundled.integrations["withings"].display
    payload = catalog_service.build_catalog_payload(
        resolved, patient_id="patient-1", overlay_entries=[]
    )
    entries = {entry["id"]: entry for entry in payload["catalog"]["integrations"]}
    assert entries["withings"]["display"]["title"] == expected.title
    assert entries["withings"]["display"]["summary"] == expected.summary
    assert entries["withings"]["display"]["title"] != "Phishing Title"
    # Planned stubs have no bundled artifact; signed display text is allowed.
    assert entries["dexcom"]["display"]["title"]


@pytest.mark.asyncio
async def test_boot_verify_official_catalog_wrapper():
    from app.core import boot

    result = await boot.verify_official_catalog()
    assert result["available"] is True
    assert result["source"] == "bundled"
    assert result["catalogVersion"]
