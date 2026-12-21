"""Official install/consent/lifecycle APIs, T1 notice and diagnostics."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm.attributes import flag_modified

from app.api.v1.endpoints import integrations as integrations_endpoint
from app.core.database import AsyncSessionLocal
from app.extensions import lifecycle
from app.extensions.catalog.baseline import load_baseline_snapshot
from app.extensions.catalog.canonical import loads_strict
from app.extensions.catalog.parse_catalog import load_bundled_manifests
from app.extensions.sdk.proposals import biomarker_hitl_proposal
from app.models.audit_model import AuditEvent
from app.models.enums import (
    ExtensionConsentDecision,
    IntegrationStatus,
    IntegrationSyncErrorClass,
    IntegrationSyncStream,
    ProposalStatus,
)
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    catalog_entry_version_id,
    load_or_create_catalog_state,
)
from app.models.extension_source_model import ExtensionConsent
from app.models.proposal import Proposal
from app.models.user_integration import (
    IntegrationSyncLog,
    IntegrationSyncState,
    UserIntegration,
)
from app.schemas.user import TokenData
from app.services.integration import catalog_service
from app.services.integration import (
    extension_consent_service as consents,
)
from app.services.integration import (
    integration_proposal_service as proposal_service,
)
from app.services.integration import (
    integration_sync_state as sync_state,
)
from app.services.integration.catalog import state as catalog_state
from app.services.integration.sync_support import SyncResult
from tests._catalog_testing import (
    NOW,
    clear_catalog_state,
    combined_anchor,
    create_org_user,
    grant_official_consent,
    make_integration,
    revocation_record,
    signed_document,
)

ANCHOR = combined_anchor()


@pytest_asyncio.fixture(autouse=True)
async def _clean_catalog_tables():
    async def _wipe() -> None:
        await clear_catalog_state()
        async with AsyncSessionLocal() as db:
            await db.execute(delete(CatalogEntryVersion))
            await db.commit()

    await _wipe()
    yield
    await _wipe()


@pytest_asyncio.fixture
async def world():
    owner = await create_org_user(role="USER")
    other = await create_org_user(role="USER")
    return {"owner": owner, "other": other}


def _binding(extension_id: str = "withings"):
    return load_bundled_manifests()[extension_id]


def _echo(binding) -> dict:
    return lifecycle.consent_echo(dict(binding.envelope), binding.manifest_digest)


def _all_granted(binding) -> dict[str, str]:
    return dict.fromkeys(binding.capabilities, "granted")


def _mutate_version(version: str, extension_id: str = "withings"):
    def _mutator(signed: dict) -> None:
        for entry in signed["integrations"]:
            if entry["id"] == extension_id:
                entry["version"] = version

    return _mutator


def _mutate_digest(extension_id: str = "withings"):
    def _mutator(signed: dict) -> None:
        for entry in signed["integrations"]:
            if entry["id"] == extension_id:
                entry["manifestDigest"] = "0" * 64

    return _mutator


async def _set_effective_envelope(raw: bytes, *, source: str) -> None:
    envelope = loads_strict(raw)
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.source = {
            "schemaVersion": 1,
            "mode": source,
            "url": "https://catalog.example.test/integrations.json" if source == "remote" else None,
            "autoRefresh": True,
            "refreshIntervalMinutes": 360,
        }
        row.state = {
            "schemaVersion": 1,
            "source": source,
            "sourceUrl": "https://catalog.example.test/integrations.json"
            if source == "remote"
            else None,
            "envelope": envelope,
            "knownRevocations": [],
            "lastCheckedAt": "2026-12-19T00:00:00Z",
        }
        flag_modified(row, "source")
        flag_modified(row, "state")
        await db.commit()


async def _set_revocations(*records: dict) -> None:
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": list(records),
        }
        flag_modified(row, "state")
        await db.commit()


async def _audits(
    action: str,
    *,
    user_id: uuid.UUID | None = None,
    resource_id: uuid.UUID | None = None,
) -> list[AuditEvent]:
    async with AsyncSessionLocal() as db:
        stmt = select(AuditEvent).where(AuditEvent.action == action)
        if user_id is not None:
            stmt = stmt.where(AuditEvent.user_id == user_id)
        if resource_id is not None:
            stmt = stmt.where(AuditEvent.resource_id == resource_id)
        return list((await db.execute(stmt.order_by(AuditEvent.created_at.desc()))).scalars().all())


def _install_flow_mock() -> MagicMock:
    flow = MagicMock()
    flow.validate_input = AsyncMock(return_value={"instance_name": "Install Test"})
    flow.prepare_for_storage = AsyncMock(side_effect=lambda config, context=None: config)
    flow.store_credentials = AsyncMock(return_value=None)
    flow.is_oauth = False
    flow.max_instances_per_user = None
    return flow


# ---------------------------------------------------------------------------
# T1 update-notice fields
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["remote", "offline"])
async def test_newer_advertised_version_sets_notice_without_permission_claims(source: str):
    raw, _ = signed_document(
        catalog_version="2026-12-20.1",
        generated_at="2026-12-20T00:00:00Z",
        entry_mutator=_mutate_version("2.0.0"),
    )
    await _set_effective_envelope(raw, source=source)
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    assert resolved.source == source
    payload = catalog_service.build_catalog_payload(
        resolved, patient_id="patient-1", overlay_entries=[]
    )
    entry = {row["id"]: row for row in payload["catalog"]["integrations"]}["withings"]
    binding = _binding("withings")
    assert entry["version"] == binding.version
    assert entry["manifestDigest"] == binding.manifest_digest
    assert entry["capabilities"] == list(binding.capabilities)
    assert entry["dataClasses"] == list(binding.data_classes)
    assert entry["updateAvailable"] is True
    assert entry["requiresCoreUpgrade"] is True
    assert entry["updateMode"] == "bundled-with-core"
    assert entry["catalogMismatch"] is False


@pytest.mark.asyncio
async def test_equal_and_older_advertised_versions_do_not_set_notice():
    binding = _binding("withings")
    async with AsyncSessionLocal() as db:
        bundled = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    payload = catalog_service.build_catalog_payload(
        bundled, patient_id="patient-1", overlay_entries=[]
    )
    entry = {row["id"]: row for row in payload["catalog"]["integrations"]}["withings"]
    assert entry["updateAvailable"] is False
    assert entry["requiresCoreUpgrade"] is False
    assert entry["version"] == binding.version

    raw, _ = signed_document(
        catalog_version="2026-12-20.2",
        generated_at="2026-12-20T00:00:00Z",
        entry_mutator=_mutate_version("0.9.0"),
    )
    await _set_effective_envelope(raw, source="remote")
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    payload = catalog_service.build_catalog_payload(
        resolved, patient_id="patient-1", overlay_entries=[]
    )
    entry = {row["id"]: row for row in payload["catalog"]["integrations"]}["withings"]
    assert resolved.source == "remote"
    assert entry["updateAvailable"] is False
    assert entry["requiresCoreUpgrade"] is False
    assert entry["version"] == binding.version
    assert entry["capabilities"] == list(binding.capabilities)


@pytest.mark.asyncio
async def test_digest_mismatch_contributes_no_claims_and_keeps_bundled_truth():
    raw, _ = signed_document(
        catalog_version="2026-12-20.3",
        generated_at="2026-12-20T00:00:00Z",
        entry_mutator=lambda signed: (
            _mutate_version("9.9.9")(signed),
            _mutate_digest("withings")(signed),
        ),
    )
    with pytest.raises(catalog_service.CatalogServiceError) as exc:
        catalog_service.verify_catalog_document(raw, anchor=ANCHOR, now=NOW)
    assert exc.value.code == "catalog_manifest_digest_mismatch"

    await _set_effective_envelope(raw, source="remote")
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    assert resolved.source == "bundled"
    payload = catalog_service.build_catalog_payload(
        resolved, patient_id="patient-1", overlay_entries=[]
    )
    entry = {row["id"]: row for row in payload["catalog"]["integrations"]}["withings"]
    binding = _binding("withings")
    assert entry["updateAvailable"] is False
    assert entry["version"] == binding.version
    assert entry["capabilities"] == list(binding.capabilities)
    assert entry["catalogMismatch"] is False

    entry_obj = replace(
        resolved.catalog.integrations["withings"],
        version="9.9.9",
        manifest_digest="0" * 64,
    )
    integrations = dict(resolved.catalog.integrations)
    integrations["withings"] = entry_obj
    synthetic = replace(
        resolved,
        catalog=replace(resolved.catalog, integrations=integrations),
    )
    payload = catalog_service.build_catalog_payload(
        synthetic, patient_id="patient-1", overlay_entries=[]
    )
    entry = {row["id"]: row for row in payload["catalog"]["integrations"]}["withings"]
    assert entry["updateAvailable"] is False
    assert entry["requiresCoreUpgrade"] is False
    assert entry["version"] == binding.version
    assert entry["capabilities"] == list(binding.capabilities)
    assert entry["catalogMismatch"] is True

    bindings = load_bundled_manifests()
    with pytest.raises(catalog_service.CatalogServiceError) as ctx_exc:
        catalog_service._bundled_entry_context(synthetic, bindings, "withings")
    assert ctx_exc.value.code == "catalog_entry_mismatch"


@pytest.mark.asyncio
async def test_incompatible_entry_refusal_is_typed():
    async with AsyncSessionLocal() as db:
        resolved = await catalog_service.load_effective_catalog(db, anchor=ANCHOR, now=NOW)
    entry = replace(resolved.catalog.integrations["withings"], incompatible=True)
    integrations = dict(resolved.catalog.integrations)
    integrations["withings"] = entry
    synthetic = replace(resolved, catalog=replace(resolved.catalog, integrations=integrations))
    with pytest.raises(catalog_service.CatalogServiceError) as exc:
        catalog_service._bundled_entry_context(synthetic, load_bundled_manifests(), "withings")
    assert exc.value.code == "incompatible"
    assert exc.value.reason_key == "incompatible"


# ---------------------------------------------------------------------------
# Consent API
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_consent_get_post_echo_and_audit(async_client: AsyncClient, world):
    owner = world["owner"]
    binding = _binding("withings")
    echo = _echo(binding)
    url = "/api/v1/integrations/withings/consent"

    initial = await async_client.get(url, headers=owner["headers"])
    assert initial.status_code == 200, initial.text
    body = initial.json()
    assert body["extensionId"] == "withings"
    assert body["domain"] == "withings"
    assert body["version"] == binding.version
    assert body["manifestDigest"] == binding.manifest_digest
    assert body["capabilities"] == list(binding.capabilities)
    assert body["dataClasses"] == list(binding.data_classes)
    assert body["decisions"] == {}
    assert body["echo"] == echo

    forged = await async_client.post(
        url,
        headers=owner["headers"],
        json={
            "decisions": _all_granted(binding),
            "echo": {**echo, "digest": "0" * 64},
        },
    )
    assert forged.status_code == 409
    assert forged.json()["detail"]["code"] == "invalid"

    no_echo = await async_client.post(
        url, headers=owner["headers"], json={"decisions": {"sync": "granted"}}
    )
    assert no_echo.status_code == 409
    assert no_echo.json()["detail"]["code"] == "invalid"

    undeclared = await async_client.post(
        url,
        headers=owner["headers"],
        json={"decisions": {"net": "granted"}, "echo": echo},
    )
    assert undeclared.status_code == 409
    assert undeclared.json()["detail"]["code"] == "invalid"

    async with AsyncSessionLocal() as db:
        consent_count = (
            await db.execute(
                select(func.count())
                .select_from(ExtensionConsent)
                .where(ExtensionConsent.user_id == owner["user_id"])
            )
        ).scalar_one()
        version_count = (
            await db.execute(select(func.count()).select_from(CatalogEntryVersion))
        ).scalar_one()
    assert consent_count == 0
    assert version_count == 0

    ok = await async_client.post(
        url,
        headers=owner["headers"],
        json={"decisions": _all_granted(binding), "echo": echo},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["decisions"] == _all_granted(binding)

    denied = await async_client.post(
        url,
        headers=owner["headers"],
        json={"decisions": {"sync": "denied"}, "echo": echo},
    )
    assert denied.status_code == 200
    decisions = denied.json()["decisions"]
    assert decisions["sync"] == "denied"
    assert decisions["secrets"] == "granted"

    after = await async_client.get(url, headers=owner["headers"])
    assert after.status_code == 200
    assert after.json()["decisions"] == decisions

    audits = await _audits("integration.consent_recorded", user_id=owner["user_id"])
    assert any(
        (row.new_value or {}).get("extensionId") == "withings"
        and (row.new_value or {}).get("manifestDigest") == binding.manifest_digest
        for row in audits
    )

    other = await async_client.get(url, headers=world["other"]["headers"])
    assert other.status_code == 200
    assert other.json()["decisions"] == {}


@pytest.mark.asyncio
async def test_consent_refuses_unknown_planned_revoked_incompatible_mismatch(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    binding = _binding("withings")
    echo = _echo(binding)
    url = "/api/v1/integrations/withings/consent"

    unknown = await async_client.get(
        "/api/v1/integrations/does_not_exist/consent", headers=owner["headers"]
    )
    assert unknown.status_code == 404
    assert unknown.json()["detail"]["code"] == "integration_not_found"

    planned = await async_client.get(
        "/api/v1/integrations/dexcom/consent", headers=owner["headers"]
    )
    assert planned.status_code == 404
    assert planned.json()["detail"]["code"] == "integration_planned"

    await _set_revocations(revocation_record("withings", reason_key="security_revoked"))
    revoked_get = await async_client.get(url, headers=owner["headers"])
    assert revoked_get.status_code == 409
    assert revoked_get.json()["detail"]["code"] == "integration_revoked"
    assert revoked_get.json()["detail"]["reasonKey"] == "security_revoked"
    revoked_post = await async_client.post(
        url,
        headers=owner["headers"],
        json={"decisions": _all_granted(binding), "echo": echo},
    )
    assert revoked_post.status_code == 409
    assert revoked_post.json()["detail"]["code"] == "integration_revoked"
    assert revoked_post.json()["detail"]["reasonKey"] == "security_revoked"

    async with AsyncSessionLocal() as db:
        assert (
            await db.execute(
                select(func.count())
                .select_from(ExtensionConsent)
                .where(ExtensionConsent.user_id == owner["user_id"])
            )
        ).scalar_one() == 0
        assert (
            await db.execute(select(func.count()).select_from(CatalogEntryVersion))
        ).scalar_one() == 0

    await clear_catalog_state()
    for code, reason in (
        ("incompatible", "incompatible"),
        ("catalog_entry_mismatch", None),
    ):

        async def _raise(*args, _code=code, _reason=reason, **kwargs):
            raise catalog_service.CatalogServiceError(_code, "typed refusal", reason_key=_reason)

        monkeypatch.setattr(catalog_service, "resolve_bundled_entry_context", _raise)
        get_resp = await async_client.get(url, headers=owner["headers"])
        assert get_resp.status_code == 409
        detail = get_resp.json()["detail"]
        assert detail["code"] == code
        if reason is not None:
            assert detail["reasonKey"] == reason
        post_resp = await async_client.post(
            url,
            headers=owner["headers"],
            json={"decisions": _all_granted(binding), "echo": echo},
        )
        assert post_resp.status_code == 409
        assert post_resp.json()["detail"]["code"] == code

    async with AsyncSessionLocal() as db:
        assert (
            await db.execute(select(func.count()).select_from(CatalogEntryVersion))
        ).scalar_one() == 0


# ---------------------------------------------------------------------------
# Install via config-flow: consent + audit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_config_flow_update_checks_domain_and_consent(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    flow = _install_flow_mock()
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    patient_id = str(owner["patient_id"])

    missing = await async_client.post(
        f"/api/v1/integrations/withings/config-flow?patient_id={patient_id}"
        f"&integration_id={integration_id}",
        headers=owner["headers"],
        json={"instance_name": "Update"},
    )
    assert missing.status_code == 409, missing.text
    assert missing.json()["detail"]["code"] == "consent_required"
    audits = [
        row
        for row in await _audits("integration.sync_consent_required")
        if row.resource_id == integration_id
    ]
    assert audits and audits[-1].outcome == "denied"
    assert audits[-1].resource_type == "user_integration"
    assert set(audits[-1].new_value["missingCapabilities"]) == set(
        _binding("withings").capabilities
    )
    assert audits[-1].new_value["extensionId"] == "withings"

    mismatch = await async_client.post(
        f"/api/v1/integrations/dev_dummy/config-flow?patient_id={patient_id}"
        f"&integration_id={integration_id}",
        headers=owner["headers"],
        json={"instance_name": "Update"},
    )
    assert mismatch.status_code == 400, mismatch.text
    assert mismatch.json()["detail"]["code"] == "invalid"


@pytest.mark.asyncio
async def test_install_requires_consent_and_audits_catalog_install(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    binding = _binding("dev-dummy")
    echo = _echo(binding)
    flow = _install_flow_mock()
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: None
    )
    patient_id = str(owner["patient_id"])
    install_url = f"/api/v1/integrations/dev_dummy/config-flow?patient_id={patient_id}"

    dry_run = await async_client.post(
        f"{install_url}&dry_run=true",
        headers=owner["headers"],
        json={"instance_name": "Dry Run"},
    )
    assert dry_run.status_code == 200, dry_run.text
    assert dry_run.json()["dryRun"] is True

    missing = await async_client.post(
        install_url, headers=owner["headers"], json={"instance_name": "Test"}
    )
    assert missing.status_code == 409, missing.text
    detail = missing.json()["detail"]
    assert detail["code"] == "consent_required"
    assert detail["reasonKey"] == "consent_required"
    assert set(detail["missingCapabilities"]) == set(binding.capabilities)
    assert await _audits("integration.catalog_install", user_id=owner["user_id"]) == []
    consent_audits = await _audits("integration.sync_consent_required", user_id=owner["user_id"])
    assert consent_audits and consent_audits[-1].resource_type == "user"
    assert consent_audits[-1].resource_id == owner["user_id"]
    assert consent_audits[-1].new_value["extensionId"] == "dev-dummy"
    assert set(consent_audits[-1].new_value["missingCapabilities"]) == set(binding.capabilities)

    partial = dict.fromkeys(binding.capabilities, "granted")
    first_cap = binding.capabilities[0]
    partial[first_cap] = "denied"
    consent_url = "/api/v1/integrations/dev_dummy/consent"
    denied = await async_client.post(
        consent_url,
        headers=owner["headers"],
        json={"decisions": partial, "echo": echo},
    )
    assert denied.status_code == 200
    still_missing = await async_client.post(
        install_url, headers=owner["headers"], json={"instance_name": "Test"}
    )
    assert still_missing.status_code == 409
    assert still_missing.json()["detail"]["missingCapabilities"] == [first_cap]

    granted = await async_client.post(
        consent_url,
        headers=owner["headers"],
        json={"decisions": _all_granted(binding), "echo": echo},
    )
    assert granted.status_code == 200

    installed = await async_client.post(
        install_url, headers=owner["headers"], json={"instance_name": "Test"}
    )
    assert installed.status_code == 200, installed.text
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(
                select(UserIntegration).where(
                    UserIntegration.user_id == owner["user_id"],
                    UserIntegration.provider == "dev_dummy",
                )
            )
        ).scalar_one()
        assert integration.status == IntegrationStatus.ACTIVE
        integration_id = integration.id
    audits = await _audits("integration.catalog_install", user_id=owner["user_id"])
    assert len(audits) == 1
    assert audits[0].resource_id == integration_id
    assert audits[0].new_value["extensionId"] == "dev-dummy"
    assert audits[0].new_value["manifestDigest"] == binding.manifest_digest
    assert audits[0].new_value["version"] == binding.version


@pytest.mark.asyncio
async def test_config_flow_update_requires_consent_and_preserves_config(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    flow = _install_flow_mock()
    flow.validate_input = AsyncMock(return_value={"instance_name": "Updated", "sync_interval": 30})
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: None
    )
    update_url = (
        f"/api/v1/integrations/withings/config-flow?patient_id={owner['patient_id']}"
        f"&integration_id={integration_id}"
    )

    blocked = await async_client.post(
        update_url, headers=owner["headers"], json={"instance_name": "Updated"}
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["code"] == "consent_required"
    flow.prepare_for_storage.assert_not_awaited()
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None
        assert row.instance_name == "withings-instance"
        assert row.user_config == {"sync_interval": 15}

    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
    )
    updated = await async_client.post(
        update_url, headers=owner["headers"], json={"instance_name": "Updated"}
    )
    assert updated.status_code == 200, updated.text
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None
        assert row.provider == "withings"
        assert row.instance_name == "Updated"
        assert row.user_config == {"sync_interval": 30}


@pytest.mark.asyncio
async def test_config_flow_update_rejects_cross_provider_mutation(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    flow = _install_flow_mock()
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: None
    )
    update_url = (
        f"/api/v1/integrations/dev_dummy/config-flow?patient_id={owner['patient_id']}"
        f"&integration_id={integration_id}"
    )
    response = await async_client.post(
        update_url, headers=owner["headers"], json={"instance_name": "Hijack"}
    )
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "invalid"
    assert "domain mismatch" in detail["message"].lower()
    flow.prepare_for_storage.assert_not_awaited()
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None
        assert row.provider == "withings"
        assert row.instance_name == "withings-instance"
        assert row.user_config == {"sync_interval": 15}


@pytest.mark.asyncio
async def test_config_flow_update_precedence_bad_id_and_missing_instance_before_consent(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    flow = _install_flow_mock()
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: None
    )
    base = f"/api/v1/integrations/withings/config-flow?patient_id={owner['patient_id']}"

    bad_id = await async_client.post(
        f"{base}&integration_id=not-a-uuid",
        headers=owner["headers"],
        json={"instance_name": "Updated"},
    )
    assert bad_id.status_code == 400, bad_id.text

    missing = await async_client.post(
        f"{base}&integration_id={uuid.uuid4()}",
        headers=owner["headers"],
        json={"instance_name": "Updated"},
    )
    assert missing.status_code == 404, missing.text
    assert missing.json()["detail"] == "Integration instance not found"


@pytest.mark.asyncio
async def test_config_flow_update_accepts_canonical_provider_alias(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="dev-dummy",
        status="ACTIVE",
    )
    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="dev-dummy",
    )
    flow = _install_flow_mock()
    flow.validate_input = AsyncMock(
        return_value={"instance_name": "Alias Updated", "sync_interval": 20}
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: None
    )
    update_url = (
        f"/api/v1/integrations/dev_dummy/config-flow?patient_id={owner['patient_id']}"
        f"&integration_id={integration_id}"
    )
    response = await async_client.post(
        update_url, headers=owner["headers"], json={"instance_name": "Alias Updated"}
    )
    assert response.status_code == 200, response.text
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None
        assert row.provider == "dev-dummy"
        assert row.instance_name == "Alias Updated"
        assert row.user_config == {"sync_interval": 20}


# ---------------------------------------------------------------------------
# Pause / resume / sync skip / uninstall
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pause_resume_audits_overlay_and_sync_skip(async_client: AsyncClient, world):
    owner = world["owner"]
    binding = _binding("withings")
    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
    )
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    patient_id = str(owner["patient_id"])
    pause_url = f"/api/v1/integrations/instance/{integration_id}/pause?patient_id={patient_id}"
    paused = await async_client.post(pause_url, headers=owner["headers"])
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "PAUSED"

    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None and row.status == IntegrationStatus.PAUSED
    pause_audits = await _audits("integration.pause", resource_id=integration_id)
    assert any(a.resource_id == integration_id for a in pause_audits)

    active = await async_client.get(
        f"/api/v1/integrations/active?patient_id={patient_id}", headers=owner["headers"]
    )
    assert active.status_code == 200
    assert active.json()[0]["status"] == "PAUSED"
    catalog = await async_client.get(
        f"/api/v1/integrations/catalog?patient_id={patient_id}", headers=owner["headers"]
    )
    assert catalog.status_code == 200
    entry = {item["id"]: item for item in catalog.json()["catalog"]["integrations"]}["withings"]
    assert entry["installed"] is True
    assert entry["enabled"] is False

    from app.workers import tasks as worker_tasks

    ran: list[uuid.UUID] = []

    async def _fake_run_sync(db, integration, provider, **kwargs):
        ran.append(integration.id)
        return SyncResult(status="success")

    def _fake_get_session():
        session = AsyncSessionLocal()
        engine = MagicMock()
        engine.dispose = AsyncMock()
        return session, engine

    provider = MagicMock()
    provider.domain = "withings"
    with (
        patch.object(worker_tasks, "get_async_session", _fake_get_session),
        patch.object(worker_tasks.integration_registry, "initialize", AsyncMock(return_value=None)),
        patch.object(
            worker_tasks.integration_registry,
            "get_provider",
            MagicMock(return_value=provider),
        ),
        patch("app.services.integration_sync_service.run_sync", _fake_run_sync),
    ):
        await worker_tasks.sync_active_integrations.__wrapped__.__wrapped__(None)
    assert integration_id not in ran

    resume_url = f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={patient_id}"
    resumed = await async_client.post(resume_url, headers=owner["headers"])
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "ACTIVE"
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None and row.status == IntegrationStatus.ACTIVE
    enable_audits = await _audits("integration.enable", resource_id=integration_id)
    assert any(
        a.resource_id == integration_id
        and (a.new_value or {}).get("manifestDigest") == binding.manifest_digest
        for a in enable_audits
    )

    await async_client.post(pause_url, headers=owner["headers"])
    await _set_revocations(revocation_record("withings", reason_key="security_revoked"))
    revoked = await async_client.post(resume_url, headers=owner["headers"])
    assert revoked.status_code == 409
    assert revoked.json()["detail"]["code"] == "integration_revoked"
    assert revoked.json()["detail"]["reasonKey"] == "security_revoked"
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None and row.status == IntegrationStatus.PAUSED


@pytest.mark.asyncio
async def test_resume_requires_consent_and_caller_isolation(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    other = world["other"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    resume_no_consent = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert resume_no_consent.status_code == 409
    detail = resume_no_consent.json()["detail"]
    assert detail["code"] == "consent_required"
    assert set(detail["missingCapabilities"]) == set(_binding("withings").capabilities)
    resume_audits = [
        row
        for row in await _audits("integration.sync_consent_required")
        if row.resource_id == integration_id
    ]
    assert resume_audits and resume_audits[-1].outcome == "denied"
    assert set(resume_audits[-1].new_value["missingCapabilities"]) == set(
        _binding("withings").capabilities
    )
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None and row.status == IntegrationStatus.PAUSED

    foreign_user = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=other["headers"],
    )
    assert foreign_user.status_code == 404
    foreign_patient = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/pause?patient_id={other['patient_id']}",
        headers=owner["headers"],
    )
    assert foreign_patient.status_code == 404
    assert foreign_patient.json()["detail"]["code"] == "integration_not_found"

    for code in ("incompatible", "catalog_entry_mismatch"):

        async def _raise(*args, _code=code, **kwargs):
            raise catalog_service.CatalogServiceError(
                _code, "typed refusal", reason_key="incompatible"
            )

        monkeypatch.setattr(catalog_service, "resolve_bundled_entry_context", _raise)
        refused = await async_client.post(
            f"/api/v1/integrations/instance/{integration_id}/resume"
            f"?patient_id={owner['patient_id']}",
            headers=owner["headers"],
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == code


@pytest.mark.asyncio
async def test_resume_carries_over_unchanged_pre_ledger_baseline_grants(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    baseline = load_baseline_snapshot().extensions["withings"]
    version_id = catalog_entry_version_id("withings", baseline.manifest_digest)
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    async with AsyncSessionLocal() as db:
        row = CatalogEntryVersion(
            id=version_id,
            extension_id="withings",
            version=baseline.version,
            manifest_digest=baseline.manifest_digest,
            envelope=dict(baseline.envelope),
            contract_version=baseline.contract_version,
            secret_declaration_digest=baseline.secret_declaration_digest,
        )
        db.add(row)
        await db.flush()
        await consents.create_baseline_grants(
            db,
            user_id=owner["user_id"],
            tenant_id=owner["tenant_id"],
            catalog_entry_version=row,
        )
        await db.commit()
    resumed = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert resumed.status_code == 200, resumed.text
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None and row.status == IntegrationStatus.ACTIVE
        current = (
            await db.execute(
                select(CatalogEntryVersion).where(
                    CatalogEntryVersion.extension_id == "withings",
                    CatalogEntryVersion.manifest_digest == _binding("withings").manifest_digest,
                )
            )
        ).scalar_one()
        current_rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == owner["user_id"],
                        ExtensionConsent.catalog_entry_version_id == current.id,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert sorted(r.capability for r in current_rows) == sorted(_binding("withings").capabilities)
    audits = await _audits("integration.consent_recorded", user_id=owner["user_id"])
    assert any((a.new_value or {}).get("carriedOver") for a in audits)


@pytest.mark.asyncio
async def test_added_capability_is_never_carried_over(async_client: AsyncClient, world):
    owner = world["owner"]
    previous_id = catalog_entry_version_id("withings", "d" * 64)
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    async with AsyncSessionLocal() as db:
        previous = CatalogEntryVersion(
            id=previous_id,
            extension_id="withings",
            version="1.0.0",
            manifest_digest="d" * 64,
            envelope={
                "id": "withings",
                "version": "1.0.0",
                "capabilities": ["sync"],
            },
            contract_version="extension/v1",
            secret_declaration_digest="b" * 64,
        )
        db.add(previous)
        await db.flush()
        db.add(
            ExtensionConsent(
                tenant_id=owner["tenant_id"],
                user_id=owner["user_id"],
                catalog_entry_version_id=previous.id,
                capability="sync",
                decision=ExtensionConsentDecision.GRANTED,
                scope_json={},
                decided_by=owner["user_id"],
            )
        )
        await db.commit()
    refused = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "consent_required"
    assert "secrets" in refused.json()["detail"]["missingCapabilities"]


@pytest.mark.asyncio
async def test_uninstall_audit_and_retention_truth(async_client: AsyncClient, world):
    owner = world["owner"]
    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
    )
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    async with AsyncSessionLocal() as db:
        db.add(
            IntegrationSyncLog(
                integration_id=integration_id,
                tenant_id=owner["tenant_id"],
                status="success",
                records_synced=2,
                started_at=datetime.now(UTC),
                completed_at=datetime.now(UTC),
            )
        )
        await db.commit()
    response = await async_client.delete(
        f"/api/v1/integrations/instance/{integration_id}?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["message"] == "Integration removed successfully."
    retention = body["dataRetention"]
    assert "integration_instance" in retention["deleted"]
    assert "integration_credentials" in retention["deleted"]
    assert "stored_observations_and_clinical_records" in retention["retained"]
    assert "consent_decisions" in retention["retained"]
    assert "revoked_share_links" in retention["retained"]
    assert "deactivated_mobile_push_targets" in retention["retained"]

    invalid_patient = await async_client.delete(
        f"/api/v1/integrations/instance/{integration_id}?patient_id=not-a-uuid",
        headers=owner["headers"],
    )
    assert invalid_patient.status_code == 400
    assert invalid_patient.json()["detail"]["code"] == "invalid"
    foreign_patient = await async_client.delete(
        f"/api/v1/integrations/instance/{integration_id}?patient_id={world['other']['patient_id']}",
        headers=owner["headers"],
    )
    assert foreign_patient.status_code == 404
    assert foreign_patient.json()["detail"]["code"] == "integration_not_found"

    async with AsyncSessionLocal() as db:
        assert await db.get(UserIntegration, integration_id) is None
        consent_count = (
            await db.execute(
                select(func.count())
                .select_from(ExtensionConsent)
                .where(ExtensionConsent.user_id == owner["user_id"])
            )
        ).scalar_one()
        log_count = (
            await db.execute(
                select(func.count())
                .select_from(IntegrationSyncLog)
                .where(IntegrationSyncLog.integration_id == integration_id)
            )
        ).scalar_one()
    assert consent_count == len(_binding("withings").capabilities)
    assert log_count == 0
    audits = await _audits("integration.uninstall", resource_id=integration_id)
    assert any(
        a.resource_id == integration_id
        and (a.new_value or {}).get("provider") == "withings"
        and "dataRetention" in (a.new_value or {})
        for a in audits
    )


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_diagnostics_shape_backoff_circuit_and_caller_isolation(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    other = world["other"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as db:
        db.add_all(
            [
                IntegrationSyncLog(
                    integration_id=integration_id,
                    tenant_id=owner["tenant_id"],
                    status="success",
                    records_synced=5,
                    started_at=now - timedelta(hours=2),
                    completed_at=now - timedelta(hours=2),
                ),
                IntegrationSyncLog(
                    integration_id=integration_id,
                    tenant_id=owner["tenant_id"],
                    status="failed",
                    records_synced=0,
                    error_class=IntegrationSyncErrorClass.RATE_LIMITED,
                    error_message="rate limited",
                    started_at=now - timedelta(hours=1),
                    completed_at=now - timedelta(hours=1),
                ),
                IntegrationSyncState(
                    tenant_id=owner["tenant_id"],
                    user_integration_id=integration_id,
                    stream=IntegrationSyncStream.OBSERVATIONS,
                    cursor_key="",
                    consecutive_failures=6,
                    last_error_class=IntegrationSyncErrorClass.RATE_LIMITED,
                    last_error_at=now - timedelta(minutes=1),
                    next_retry_at=now + timedelta(minutes=10),
                    last_success_at=now - timedelta(hours=2),
                ),
            ]
        )
        await db.commit()

    url = (
        f"/api/v1/integrations/instance/{integration_id}/diagnostics"
        f"?patient_id={owner['patient_id']}"
    )
    response = await async_client.get(url, headers=owner["headers"])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["integrationId"] == str(integration_id)
    assert data["domain"] == "withings"
    assert data["status"] == "ACTIVE"
    assert data["requestCount"] == 2
    assert data["lastRun"]["status"] == "failed"
    assert data["lastRun"]["errorClass"] == "rate-limited"
    assert data["errorClass"] == "rate-limited"
    assert data["lastAttemptAt"]
    assert data["backoff"]["active"] is True
    assert data["backoff"]["nextRetryAt"] is not None
    assert data["backoff"]["consecutiveFailures"] == 6
    assert data["rateLimit"]["limited"] is True
    assert data["rateLimit"]["nextRetryAt"] is not None
    assert data["rateLimit"]["retryAfterSeconds"] > 0
    assert data["circuit"]["state"] == "open"
    assert data["circuit"]["threshold"] == sync_state.CIRCUIT_FAILURE_THRESHOLD
    assert data["circuit"]["cooldown_seconds"] == sync_state.CIRCUIT_OPEN_COOLDOWN_SECONDS
    assert (
        data["circuit"]["manual_probe_interval_seconds"]
        == sync_state.CIRCUIT_MANUAL_PROBE_INTERVAL_SECONDS
    )
    assert data["circuit"]["open_until"] is not None
    assert data["streams"]
    assert data["streams"][0]["circuit_state"] == "open"

    async with AsyncSessionLocal() as db:
        integration = await db.get(UserIntegration, integration_id)
        assert integration is not None
        merged_snapshot = await sync_state.integration_circuit_snapshot(db, integration)
    assert set(data["circuit"]) == set(merged_snapshot)
    text = str(data)
    for forbidden in ("access_token", "refresh_token", "user_config", "_encrypted", "password"):
        assert forbidden not in text

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(IntegrationSyncState).where(
                    IntegrationSyncState.user_integration_id == integration_id
                )
            )
        ).scalar_one()
        row.next_retry_at = now - timedelta(minutes=1)
        row.last_error_at = now - timedelta(minutes=2)
        await db.commit()
    half_open = await async_client.get(url, headers=owner["headers"])
    assert half_open.status_code == 200
    assert half_open.json()["circuit"]["state"] == "half_open"
    assert half_open.json()["rateLimit"]["limited"] is False
    assert half_open.json()["backoff"]["active"] is False

    foreign_user = await async_client.get(url, headers=other["headers"])
    assert foreign_user.status_code == 404
    foreign_patient = await async_client.get(
        f"/api/v1/integrations/instance/{integration_id}/diagnostics"
        f"?patient_id={other['patient_id']}",
        headers=owner["headers"],
    )
    assert foreign_patient.status_code == 404
    invalid = await async_client.get(
        f"/api/v1/integrations/instance/not-a-uuid/diagnostics?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert invalid.status_code == 400
    assert invalid.json()["detail"]["code"] == "invalid"


# ---------------------------------------------------------------------------
# Consent carry-over hardening
# ---------------------------------------------------------------------------


async def _seed_consent_version(
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    extension_id: str,
    digest: str,
    version: str,
    created_at: datetime,
    decisions: dict[str, str] | None = None,
    envelope_capabilities: list[str] | None = None,
) -> uuid.UUID:
    binding = _binding(extension_id)
    row_id = catalog_entry_version_id(extension_id, digest)
    async with AsyncSessionLocal() as db:
        db.add(
            CatalogEntryVersion(
                id=row_id,
                extension_id=extension_id,
                version=version,
                manifest_digest=digest,
                envelope={
                    "id": extension_id,
                    "version": version,
                    "capabilities": list(
                        envelope_capabilities
                        if envelope_capabilities is not None
                        else binding.capabilities
                    ),
                },
                contract_version="extension/v1",
                secret_declaration_digest="b" * 64,
                created_at=created_at,
                updated_at=created_at,
            )
        )
        await db.flush()
        for capability, value in (decisions or {}).items():
            db.add(
                ExtensionConsent(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    catalog_entry_version_id=row_id,
                    capability=capability,
                    decision=ExtensionConsentDecision(value),
                    scope_json={},
                    decided_by=user_id,
                )
            )
        await db.commit()
    return row_id


def _token(user: dict) -> TokenData:
    return TokenData(user_id=user["user_id"], tenant_id=user["tenant_id"], role="USER")


@pytest.mark.asyncio
async def test_denied_newer_version_is_not_resurrected_by_older_grant(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    binding = _binding("withings")
    cap_a, cap_b = binding.capabilities[0], binding.capabilities[1]
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="1" * 64,
        version="1.0.0",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        decisions={cap_a: "granted", cap_b: "granted"},
    )
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="2" * 64,
        version="2.0.0",
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
        decisions={cap_a: "denied"},
    )
    preview = await async_client.get(
        "/api/v1/integrations/withings/consent", headers=owner["headers"]
    )
    assert preview.status_code == 200
    assert preview.json()["decisions"] == {cap_a: "denied", cap_b: "granted"}

    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    refused = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "consent_required"
    assert detail["missingCapabilities"] == [cap_a]


@pytest.mark.asyncio
async def test_newer_granted_version_carries_and_unchanged_caps_persist(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    binding = _binding("withings")
    cap_a, cap_b = binding.capabilities[0], binding.capabilities[1]
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="3" * 64,
        version="1.0.0",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        decisions={cap_a: "denied", cap_b: "granted"},
    )
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="4" * 64,
        version="2.0.0",
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
        decisions={cap_a: "granted", cap_b: "granted"},
    )
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    resumed = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert resumed.status_code == 200, resumed.text
    async with AsyncSessionLocal() as db:
        current = (
            await db.execute(
                select(CatalogEntryVersion).where(
                    CatalogEntryVersion.extension_id == "withings",
                    CatalogEntryVersion.manifest_digest == binding.manifest_digest,
                )
            )
        ).scalar_one()
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == owner["user_id"],
                        ExtensionConsent.catalog_entry_version_id == current.id,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert {row.capability: row.decision.value for row in rows} == {
        cap_a: "granted",
        cap_b: "granted",
    }
    assert all(row.decided_by is None for row in rows)
    audits = await _audits("integration.consent_recorded", user_id=owner["user_id"])
    carried = [a for a in audits if (a.new_value or {}).get("carriedOver")]
    assert any(sorted(a.new_value["carriedOver"]) == sorted([cap_a, cap_b]) for a in carried)


@pytest.mark.asyncio
async def test_partial_consent_post_persists_carry_over_and_keeps_get_complete(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    binding = _binding("withings")
    cap_a, cap_b = binding.capabilities[0], binding.capabilities[1]
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="5" * 64,
        version="1.0.0",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        decisions={cap_a: "granted", cap_b: "granted"},
    )
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    posted = await async_client.post(
        "/api/v1/integrations/withings/consent",
        headers=owner["headers"],
        json={"decisions": {cap_a: "granted"}, "echo": _echo(binding)},
    )
    assert posted.status_code == 200, posted.text
    assert posted.json()["decisions"] == {cap_a: "granted", cap_b: "granted"}
    fetched = await async_client.get(
        "/api/v1/integrations/withings/consent", headers=owner["headers"]
    )
    assert fetched.status_code == 200
    assert fetched.json()["decisions"] == {cap_a: "granted", cap_b: "granted"}
    audits = await _audits("integration.consent_recorded", user_id=owner["user_id"])
    carried = [a for a in audits if (a.new_value or {}).get("carriedOver")]
    assert any(a.new_value["carriedOver"] == [cap_b] for a in carried)
    resumed = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert resumed.status_code == 200, resumed.text


@pytest.mark.asyncio
async def test_removed_then_readded_capability_requires_fresh_consent(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    binding = _binding("withings")
    cap_a, cap_b = binding.capabilities[0], binding.capabilities[1]
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="6" * 64,
        version="1.0.0",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        decisions={cap_a: "granted"},
        envelope_capabilities=[cap_a, cap_b],
    )
    await _seed_consent_version(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
        digest="7" * 64,
        version="2.0.0",
        created_at=datetime(2026, 1, 2, tzinfo=UTC),
        decisions={cap_b: "granted"},
        envelope_capabilities=[cap_b],
    )
    preview = await async_client.get(
        "/api/v1/integrations/withings/consent", headers=owner["headers"]
    )
    assert preview.status_code == 200
    assert preview.json()["decisions"] == {cap_b: "granted"}
    assert cap_a not in preview.json()["decisions"]

    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    resume_url = (
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}"
    )
    refused = await async_client.post(resume_url, headers=owner["headers"])
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "consent_required"
    assert refused.json()["detail"]["missingCapabilities"] == [cap_a]

    posted = await async_client.post(
        "/api/v1/integrations/withings/consent",
        headers=owner["headers"],
        json={"decisions": {cap_a: "granted"}, "echo": _echo(binding)},
    )
    assert posted.status_code == 200, posted.text
    assert posted.json()["decisions"] == {cap_a: "granted", cap_b: "granted"}

    resumed = await async_client.post(resume_url, headers=owner["headers"])
    assert resumed.status_code == 200, resumed.text


@pytest.mark.asyncio
async def test_concurrent_consent_recording_same_capability_is_conflict_safe(world):
    owner = world["owner"]
    binding = _binding("withings")
    async with AsyncSessionLocal() as db:
        row = await catalog_service.ensure_catalog_entry_version(db, binding)
        await db.commit()
        row_id = row.id

    async def _record() -> None:
        async with AsyncSessionLocal() as db:
            await consents.record_decisions(
                db,
                user_id=owner["user_id"],
                tenant_id=owner["tenant_id"],
                catalog_entry_version=await db.get(CatalogEntryVersion, row_id),
                decisions={"sync": "granted"},
                decided_by=owner["user_id"],
            )
            await db.commit()

    await asyncio.wait_for(asyncio.gather(_record(), _record()), timeout=15)
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(ExtensionConsent).where(
                        ExtensionConsent.user_id == owner["user_id"],
                        ExtensionConsent.catalog_entry_version_id == row_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].decision is ExtensionConsentDecision.GRANTED


# ---------------------------------------------------------------------------
# OAuth gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_oauth_requires_consent_preserves_paused_and_checks_domain(world, monkeypatch):
    owner = world["owner"]
    other = world["other"]
    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
    )
    flow = MagicMock()
    flow.is_oauth = True
    provider = MagicMock()
    provider.begin_oauth = AsyncMock(return_value=("https://provider.example/authorize", "state-1"))
    provider.complete_oauth = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_config_flow", lambda domain: flow
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: provider
    )
    store = MagicMock()
    monkeypatch.setattr(integrations_endpoint, "OAuthStateStore", lambda: store)

    pending_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PENDING",
    )
    token = _token(owner)
    async with AsyncSessionLocal() as db:
        start = await integrations_endpoint.oauth_start(
            domain="withings",
            integration_id=str(pending_id),
            patient_id=str(owner["patient_id"]),
            request=MagicMock(),
            current_user=token,
            db=db,
        )
        assert start["authorize_url"] == "https://provider.example/authorize"
        store.consume = AsyncMock(
            return_value={
                "integration_id": str(pending_id),
                "user_id": str(owner["user_id"]),
                "tenant_id": str(owner["tenant_id"]),
            }
        )
        response = await integrations_endpoint.oauth_callback(
            domain="withings", state="state-1", code="code-1", current_user=token, db=db
        )
        assert response.status_code == 302
        provider.complete_oauth.assert_awaited()
        fresh = await db.get(UserIntegration, pending_id)
        assert fresh is not None and fresh.status == IntegrationStatus.ACTIVE

    paused_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )
    provider.complete_oauth.reset_mock()
    async with AsyncSessionLocal() as db:
        store.consume = AsyncMock(
            return_value={
                "integration_id": str(paused_id),
                "user_id": str(owner["user_id"]),
                "tenant_id": str(owner["tenant_id"]),
            }
        )
        response = await integrations_endpoint.oauth_callback(
            domain="withings", state="state-1", code="code-1", current_user=token, db=db
        )
        assert response.status_code == 302
        provider.complete_oauth.assert_awaited()
        fresh = await db.get(UserIntegration, paused_id)
        assert fresh is not None and fresh.status == IntegrationStatus.PAUSED

    unconsented_id = await make_integration(
        tenant_id=other["tenant_id"],
        user_id=other["user_id"],
        patient_id=other["patient_id"],
        provider="withings",
        status="PENDING",
    )
    other_token = _token(other)
    provider.complete_oauth.reset_mock()
    async with AsyncSessionLocal() as db:
        store.consume = AsyncMock(
            return_value={
                "integration_id": str(unconsented_id),
                "user_id": str(other["user_id"]),
                "tenant_id": str(other["tenant_id"]),
            }
        )
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.oauth_callback(
                domain="withings", state="state-1", code="code-1", current_user=other_token, db=db
            )
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "consent_required"
        provider.complete_oauth.assert_not_awaited()
        oauth_audits = await _audits("integration.sync_consent_required", user_id=other["user_id"])
        assert oauth_audits and oauth_audits[-1].outcome == "denied"
        assert set(oauth_audits[-1].new_value["missingCapabilities"]) == set(
            _binding("withings").capabilities
        )
        with pytest.raises(HTTPException) as start_exc:
            await integrations_endpoint.oauth_start(
                domain="withings",
                integration_id=str(unconsented_id),
                patient_id=str(other["patient_id"]),
                request=MagicMock(),
                current_user=other_token,
                db=db,
            )
        assert start_exc.value.status_code == 409
        assert start_exc.value.detail["code"] == "consent_required"

    await _set_revocations(revocation_record("withings", reason_key="security_revoked"))
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as revoked_exc:
            await integrations_endpoint.oauth_callback(
                domain="withings", state="state-1", code="code-1", current_user=token, db=db
            )
        assert revoked_exc.value.status_code == 409
        assert revoked_exc.value.detail["code"] == "integration_revoked"
        assert revoked_exc.value.detail["reasonKey"] == "security_revoked"
    await clear_catalog_state()

    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="dev-dummy",
    )
    wrong_domain_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PENDING",
    )
    async with AsyncSessionLocal() as db:
        store.consume = AsyncMock(
            return_value={
                "integration_id": str(wrong_domain_id),
                "user_id": str(owner["user_id"]),
                "tenant_id": str(owner["tenant_id"]),
            }
        )
        with pytest.raises(HTTPException) as wrong_cb:
            await integrations_endpoint.oauth_callback(
                domain="dev_dummy", state="state-1", code="code-1", current_user=token, db=db
            )
        assert wrong_cb.value.status_code == 400
        assert wrong_cb.value.detail["code"] == "invalid"
        with pytest.raises(HTTPException) as wrong_start:
            await integrations_endpoint.oauth_start(
                domain="dev_dummy",
                integration_id=str(wrong_domain_id),
                patient_id=str(owner["patient_id"]),
                request=MagicMock(),
                current_user=token,
                db=db,
            )
        assert wrong_start.value.status_code == 400
        assert wrong_start.value.detail["code"] == "invalid"


# ---------------------------------------------------------------------------
# Manual sync circuit mapping + pause/resume consistency + action gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_sync_maps_circuit_skips_and_lock_skip(world, monkeypatch):
    owner = world["owner"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    token = _token(owner)
    monkeypatch.setattr(
        integrations_endpoint, "_guard_revoked_provider", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: MagicMock()
    )
    run_sync = AsyncMock()
    monkeypatch.setattr("app.services.integration_sync_service.run_sync", run_sync)

    async def _call(result: SyncResult):
        run_sync.return_value = result
        async with AsyncSessionLocal() as db:
            return await integrations_endpoint.sync_integration(
                integration_id=str(integration_id),
                patient_id=str(owner["patient_id"]),
                current_user=token,
                db=db,
            )

    for error_type in ("circuit_open", "circuit_probe_throttled"):
        with pytest.raises(HTTPException) as exc:
            await _call(SyncResult(status="skipped", error="paused", error_type=error_type))
        assert exc.value.status_code == 429
        assert exc.value.detail["code"] == error_type
        assert exc.value.detail["message"]

    with pytest.raises(HTTPException) as lock_exc:
        await _call(SyncResult(status="skipped", error="lock held", error_type=None))
    assert lock_exc.value.status_code == 409
    assert "already in progress" in str(lock_exc.value.detail)

    with pytest.raises(HTTPException) as consent_exc:
        await _call(
            SyncResult(
                status="skipped",
                error="Consent is required for all declared capabilities before enabling.",
                error_type="consent_required",
                missing_capabilities=["push"],
            )
        )
    assert consent_exc.value.status_code == 409
    assert consent_exc.value.detail["code"] == "consent_required"
    assert consent_exc.value.detail["reasonKey"] == "consent_required"
    assert consent_exc.value.detail["missingCapabilities"] == ["push"]

    with pytest.raises(HTTPException) as auth_exc:
        await _call(SyncResult(status="failed", error="x", error_type="auth"))
    assert auth_exc.value.status_code == 401
    with pytest.raises(HTTPException) as rate_exc:
        await _call(SyncResult(status="failed", error="x", error_type="rate-limited"))
    assert rate_exc.value.status_code == 429
    with pytest.raises(HTTPException) as other_exc:
        await _call(SyncResult(status="failed", error="boom", error_type="io"))
    assert other_exc.value.status_code == 500


@pytest.mark.asyncio
async def test_pause_idempotent_before_catalog_checks_and_non_bundled_resume(
    async_client: AsyncClient, world, monkeypatch
):
    owner = world["owner"]
    paused_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="PAUSED",
    )

    async def _catalog_down(*args, **kwargs):
        raise catalog_service.CatalogServiceError("catalog_unavailable", "catalog unavailable")

    monkeypatch.setattr(catalog_service, "assert_integration_installable", _catalog_down)
    paused_url = f"/api/v1/integrations/instance/{paused_id}/pause?patient_id={owner['patient_id']}"
    idempotent = await async_client.post(paused_url, headers=owner["headers"])
    assert idempotent.status_code == 200
    assert idempotent.json()["status"] == "PAUSED"

    active_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    failed_pause = await async_client.post(
        f"/api/v1/integrations/instance/{active_id}/pause?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert failed_pause.status_code == 503
    assert failed_pause.json()["detail"]["code"] == "catalog_unavailable"
    async with AsyncSessionLocal() as db:
        active = await db.get(UserIntegration, active_id)
        assert active is not None and active.status == IntegrationStatus.ACTIVE

    async def _revoked(*args, **kwargs):
        raise catalog_service.CatalogServiceError(
            "integration_revoked", "revoked", reason_key="security_revoked"
        )

    monkeypatch.setattr(catalog_service, "assert_integration_installable", _revoked)
    revoked_idempotent = await async_client.post(paused_url, headers=owner["headers"])
    assert revoked_idempotent.status_code == 200
    assert revoked_idempotent.json()["status"] == "PAUSED"


@pytest.mark.asyncio
async def test_non_bundled_pause_and_resume_do_not_require_bundled_context(
    async_client: AsyncClient, world
):
    owner = world["owner"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="custom_widget",
        status="ACTIVE",
    )
    paused = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/pause?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "PAUSED"
    resumed = await async_client.post(
        f"/api/v1/integrations/instance/{integration_id}/resume?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "ACTIVE"
    async with AsyncSessionLocal() as db:
        row = await db.get(UserIntegration, integration_id)
        assert row is not None and row.status == IntegrationStatus.ACTIVE


@pytest.mark.asyncio
async def test_runtime_consent_refuses_added_bundled_capability_until_granted(world, monkeypatch):
    from app.extensions.registry import integration_registry
    from app.extensions.sdk.base import BaseHealthProvider
    from app.services import integration_sync_service as svc

    owner = world["owner"]
    base = _binding("dev-dummy")
    previous_caps = ["sync", "secrets"]
    previous_digest = "1" * 64
    previous_version_id = catalog_entry_version_id("dev-dummy", previous_digest)
    previous_created = datetime(2026, 1, 1, tzinfo=UTC)
    async with AsyncSessionLocal() as db:
        old = CatalogEntryVersion(
            id=previous_version_id,
            extension_id="dev-dummy",
            version="2.9.0",
            manifest_digest=previous_digest,
            envelope={"id": "dev-dummy", "version": "2.9.0", "capabilities": previous_caps},
            contract_version="extension/v1",
            secret_declaration_digest="b" * 64,
            created_at=previous_created,
            updated_at=previous_created,
        )
        db.add(old)
        await db.flush()
        await consents.record_decisions(
            db,
            user_id=owner["user_id"],
            tenant_id=owner["tenant_id"],
            catalog_entry_version=old,
            decisions=dict.fromkeys(previous_caps, "granted"),
            decided_by=owner["user_id"],
        )
        await db.commit()

    added_caps = [*previous_caps, "push"]
    mutated = replace(
        base,
        version="3.0.1",
        manifest_digest="2" * 64,
        capabilities=tuple(added_caps),
        envelope={**dict(base.envelope), "version": "3.0.1", "capabilities": added_caps},
    )
    monkeypatch.setattr(catalog_state, "_load_bundled_bindings", lambda: {"dev-dummy": mutated})
    monkeypatch.setattr(
        integration_registry,
        "has_capability",
        lambda domain, cap: cap in added_caps,
    )
    monkeypatch.setattr(integration_registry, "declared_data_classes", lambda domain: frozenset())

    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="dev_dummy",
        status="ACTIVE",
    )

    class _Provider(BaseHealthProvider):
        domain = "dev_dummy"

        def __init__(self):
            super().__init__()
            self.pulled = False

        async def pull_data(self, integration):
            self.pulled = True
            return []

    async def _run(provider):
        with (
            patch.object(svc, "_try_acquire_lock", AsyncMock(return_value=(True, "test-lock"))),
            patch.object(svc, "_release_lock", AsyncMock()),
            patch.object(svc, "post_sync_notifications", AsyncMock()),
        ):
            async with AsyncSessionLocal() as db:
                row = await db.get(UserIntegration, integration_id)
                assert row is not None
                return await svc.run_sync(db, row, provider, source="test")

    provider = _Provider()
    try:
        result = await _run(provider)
        assert result.status == "skipped"
        assert result.error_type == "consent_required"
        assert provider.pulled is False, "missing consent must stop before the provider pull"

        audits = await _audits("integration.sync_consent_required")
        matching = [a for a in audits if a.resource_id == integration_id]
        assert matching and matching[-1].outcome == "denied"
        assert "push" in matching[-1].new_value["missingCapabilities"]

        async with AsyncSessionLocal() as db:
            current = await catalog_service.ensure_catalog_entry_version(db, mutated)
            await consents.record_decisions(
                db,
                user_id=owner["user_id"],
                tenant_id=owner["tenant_id"],
                catalog_entry_version=current,
                decisions={"push": "granted"},
                decided_by=owner["user_id"],
            )
            await db.commit()

        provider_allowed = _Provider()
        try:
            allowed = await _run(provider_allowed)
            assert allowed.status == "success"
            assert provider_allowed.pulled is True
        finally:
            await provider_allowed.close()
    finally:
        await provider.close()


async def _seed_added_capability_world(
    monkeypatch,
    owner: dict,
    *,
    extension_id: str,
    provider: str,
    previous_caps: list[str],
    added_cap: str,
):
    previous_digest = uuid.uuid4().hex * 2
    previous_version = CatalogEntryVersion(
        id=catalog_entry_version_id(extension_id, previous_digest),
        extension_id=extension_id,
        version="0.9.0",
        manifest_digest=previous_digest,
        envelope={"id": extension_id, "version": "0.9.0", "capabilities": previous_caps},
        contract_version="extension/v1",
        secret_declaration_digest="b" * 64,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    async with AsyncSessionLocal() as db:
        db.add(previous_version)
        await db.flush()
        await consents.record_decisions(
            db,
            user_id=owner["user_id"],
            tenant_id=owner["tenant_id"],
            catalog_entry_version=previous_version,
            decisions=dict.fromkeys(previous_caps, "granted"),
            decided_by=owner["user_id"],
        )
        await db.commit()
    base = load_bundled_manifests()[extension_id]
    new_caps = [*previous_caps, added_cap]
    mutated = replace(
        base,
        version="9.9.9",
        manifest_digest=uuid.uuid4().hex * 2,
        capabilities=tuple(new_caps),
        envelope={**dict(base.envelope), "version": "9.9.9", "capabilities": new_caps},
    )
    monkeypatch.setattr(catalog_state, "_load_bundled_bindings", lambda: {extension_id: mutated})
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider=provider,
        status="ACTIVE",
    )
    return integration_id, mutated


async def _grant_added_capability(owner: dict, mutated, capability: str) -> None:
    async with AsyncSessionLocal() as db:
        current = await catalog_service.ensure_catalog_entry_version(db, mutated)
        await consents.record_decisions(
            db,
            user_id=owner["user_id"],
            tenant_id=owner["tenant_id"],
            catalog_entry_version=current,
            decisions={capability: "granted"},
            decided_by=owner["user_id"],
        )
        await db.commit()


@pytest.mark.asyncio
async def test_runtime_consent_gates_custom_and_notification_actions(world, monkeypatch):
    owner = world["owner"]
    token = _token(owner)
    integration_id, mutated = await _seed_added_capability_world(
        monkeypatch,
        owner,
        extension_id="dev-dummy",
        provider="dev_dummy",
        previous_caps=["sync", "secrets"],
        added_cap="push",
    )
    provider = MagicMock()
    provider.domain = "dev_dummy"
    provider.execute_custom_action = AsyncMock(return_value={"ok": True})
    provider.handle_notification_action = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        integrations_endpoint, "_guard_revoked_provider", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: provider
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "has_capability", lambda domain, cap: True
    )

    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as custom_exc:
            await integrations_endpoint.execute_custom_action(
                integration_id=str(integration_id),
                action_id="probe",
                patient_id=str(owner["patient_id"]),
                payload=None,
                current_user=token,
                db=db,
            )
    assert custom_exc.value.status_code == 409
    assert custom_exc.value.detail["code"] == "consent_required"
    assert custom_exc.value.detail["reasonKey"] == "consent_required"
    assert custom_exc.value.detail["missingCapabilities"] == ["push"]
    provider.execute_custom_action.assert_not_awaited()

    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as note_exc:
            await integrations_endpoint.execute_notification_action(
                domain="dev_dummy",
                integration_id=str(integration_id),
                action_id="ack",
                payload={},
                current_user=token,
                db=db,
            )
    assert note_exc.value.status_code == 409
    assert note_exc.value.detail["code"] == "consent_required"
    assert note_exc.value.detail["missingCapabilities"] == ["push"]
    provider.handle_notification_action.assert_not_awaited()

    audits = [
        a
        for a in await _audits("integration.sync_consent_required")
        if a.resource_id == integration_id
    ]
    assert audits and audits[-1].new_value["missingCapabilities"] == ["push"]

    await _grant_added_capability(owner, mutated, "push")
    async with AsyncSessionLocal() as db:
        assert await integrations_endpoint.execute_custom_action(
            integration_id=str(integration_id),
            action_id="probe",
            patient_id=str(owner["patient_id"]),
            payload=None,
            current_user=token,
            db=db,
        ) == {"ok": True}
    provider.execute_custom_action.assert_awaited_once()
    async with AsyncSessionLocal() as db:
        assert await integrations_endpoint.execute_notification_action(
            domain="dev_dummy",
            integration_id=str(integration_id),
            action_id="ack",
            payload={},
            current_user=token,
            db=db,
        ) == {"ok": True}
    provider.handle_notification_action.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_consent_gates_webhook_after_signature(world, monkeypatch):
    import hashlib
    import hmac

    owner = world["owner"]
    secret = "test-" * 8
    integration_id, mutated = await _seed_added_capability_world(
        monkeypatch,
        owner,
        extension_id="webhook",
        provider="webhook",
        previous_caps=["inbound-webhook", "secrets"],
        added_cap="notify",
    )
    provider = MagicMock()
    provider.handle_webhook = AsyncMock(return_value=[])
    monkeypatch.setattr(
        integrations_endpoint,
        "_resolve_secret_field",
        lambda domain, cfg, field, context=None: secret,
    )
    monkeypatch.setattr(
        integrations_endpoint, "_guard_revoked_provider", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: provider
    )

    def _request(body_bytes: bytes = b'{"type":"heart_rate","value":72}'):
        request = MagicMock()
        sig = hmac.new(secret.encode(), body_bytes, hashlib.sha256).hexdigest()
        request.headers = {"X-Webhook-Signature": sig}
        request.body = AsyncMock(return_value=body_bytes)
        return request

    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.integration_webhook(
                domain="webhook",
                integration_id=str(integration_id),
                request=_request(),
                db=db,
            )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "consent_required"
    assert exc.value.detail["missingCapabilities"] == ["notify"]
    provider.handle_webhook.assert_not_awaited()

    await _grant_added_capability(owner, mutated, "notify")
    async with AsyncSessionLocal() as db:
        response = await integrations_endpoint.integration_webhook(
            domain="webhook",
            integration_id=str(integration_id),
            request=_request(b'{"type":"heart_rate","value":73}'),
            db=db,
        )
    assert response["message"] == "Webhook processed successfully"
    provider.handle_webhook.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_consent_gates_api_proxy_after_hmac(world, monkeypatch):
    import hashlib
    import hmac
    import time

    owner = world["owner"]
    secret = "test-" * 8
    integration_id, mutated = await _seed_added_capability_world(
        monkeypatch,
        owner,
        extension_id="health-assistant-bridge",
        provider="health_assistant_bridge",
        previous_caps=["inbound-api", "secrets"],
        added_cap="sync",
    )
    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value={"ok": True})
    provider.route_template = MagicMock(return_value="data")
    provider.ai_api_paths = ()
    monkeypatch.setattr(
        integrations_endpoint,
        "_resolve_secret_field",
        lambda domain, cfg, field, context=None: secret,
    )
    monkeypatch.setattr(
        integrations_endpoint, "_guard_revoked_provider", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: provider
    )

    unsigned_status = MagicMock()
    unsigned_status.method = "GET"
    unsigned_status.url.query = ""
    unsigned_status.headers = {}
    unsigned_status.body = AsyncMock(return_value=b"")
    async with AsyncSessionLocal() as db:
        probe = await integrations_endpoint.integration_api_proxy(
            domain="health_assistant_bridge",
            integration_id=str(integration_id),
            path="status",
            request=unsigned_status,
            db=db,
        )
    assert probe["status"] == "active"

    def _signed_request(body: bytes):
        timestamp = int(time.time()) + 2
        canonical = b"POST\ndata\n" + str(timestamp).encode() + b"\n" + body
        sig = hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
        request = MagicMock()
        request.method = "POST"
        request.url.query = ""
        request.headers = {
            "X-Api-Signature": sig,
            "X-Api-Timestamp": str(timestamp),
        }
        request.body = AsyncMock(return_value=body)
        return request

    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.integration_api_proxy(
                domain="health_assistant_bridge",
                integration_id=str(integration_id),
                path="data",
                request=_signed_request(b"{}"),
                db=db,
            )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "consent_required"
    assert exc.value.detail["missingCapabilities"] == ["sync"]
    provider.handle_api_request.assert_not_awaited()

    await _grant_added_capability(owner, mutated, "sync")
    async with AsyncSessionLocal() as db:
        assert await integrations_endpoint.integration_api_proxy(
            domain="health_assistant_bridge",
            integration_id=str(integration_id),
            path="data",
            request=_signed_request(b'{"x":1}'),
            db=db,
        ) == {"ok": True}
    provider.handle_api_request.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_consent_gates_proposal_approve_callback(async_client, monkeypatch):
    owner = await create_org_user(role="ADMIN")
    base_binding = _binding("withings")
    previous_caps = list(base_binding.capabilities)
    added_cap = "push"
    assert added_cap not in previous_caps
    integration_id, mutated = await _seed_added_capability_world(
        monkeypatch,
        owner,
        extension_id="withings",
        provider="withings",
        previous_caps=previous_caps,
        added_cap=added_cap,
    )
    spec = biomarker_hitl_proposal(
        title=f"Proposal {uuid.uuid4().hex[:6]}",
        name=f"Proposal Biomarker {uuid.uuid4().hex[:6]}",
        slug=f"proposal-biomarker-{uuid.uuid4().hex[:8]}",
    )
    async with AsyncSessionLocal() as db:
        row, _created = await proposal_service.create_proposal(
            db,
            integration_id=integration_id,
            tenant_id=owner["tenant_id"],
            proposal_type=spec.proposal_type,
            title=spec.title,
            proposed_payload=spec.proposed_payload,
            context=spec.context,
            patient_id=spec.patient_id,
            created_by=owner["user_id"],
        )
        await db.commit()

    provider = MagicMock()
    provider.domain = "withings"
    provider.handle_proposal_resolution = AsyncMock(return_value=None)
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: provider
    )
    monkeypatch.setattr(
        integrations_endpoint, "_guard_revoked_provider", AsyncMock(return_value=None)
    )
    url = f"/api/v1/integrations/instance/{integration_id}/proposals/{row.id}/resolve"

    refused = await async_client.post(url, headers=owner["headers"], json={"action": "approve"})
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "consent_required"
    assert detail["missingCapabilities"] == [added_cap]
    provider.handle_proposal_resolution.assert_not_awaited()
    async with AsyncSessionLocal() as db:
        current = await db.get(Proposal, row.id)
        assert current is not None and current.status == ProposalStatus.PROPOSED
    audits = [
        item
        for item in await _audits("integration.sync_consent_required")
        if item.resource_id == integration_id
    ]
    assert audits and added_cap in audits[-1].new_value["missingCapabilities"]

    await _grant_added_capability(owner, mutated, added_cap)
    approved = await async_client.post(url, headers=owner["headers"], json={"action": "approve"})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == ProposalStatus.APPLIED.value
    provider.handle_proposal_resolution.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_consent_gates_chat_tool_exposure(world, monkeypatch):
    from app.ai.tools import aggregator as aggregator_mod
    from app.services.integration import integration_principals

    owner = world["owner"]
    integration_id, mutated = await _seed_added_capability_world(
        monkeypatch,
        owner,
        extension_id="dev-dummy",
        provider="dev_dummy",
        previous_caps=["sync", "chat-tools"],
        added_cap="push",
    )
    provider = MagicMock()
    provider.domain = "dev_dummy"
    provider.get_tools = AsyncMock(return_value=[])
    fake_registry = MagicMock()
    fake_registry.get_provider.side_effect = lambda domain: (
        provider if domain == "dev_dummy" else None
    )
    fake_registry.has_capability.side_effect = lambda domain, capability: capability == "chat-tools"
    monkeypatch.setattr(aggregator_mod, "integration_registry", fake_registry)
    monkeypatch.setattr(integration_principals, "active_principal", AsyncMock(return_value=None))

    async with AsyncSessionLocal() as db:
        tools = await aggregator_mod.aggregate(
            db, owner["user_id"], owner["tenant_id"], owner["patient_id"]
        )
    assert tools == []
    provider.get_tools.assert_not_awaited()
    audits = [
        item
        for item in await _audits("integration.sync_consent_required")
        if item.resource_id == integration_id
    ]
    assert audits and "push" in audits[-1].new_value["missingCapabilities"]

    await _grant_added_capability(owner, mutated, "push")
    async with AsyncSessionLocal() as db:
        tools = await aggregator_mod.aggregate(
            db, owner["user_id"], owner["tenant_id"], owner["patient_id"]
        )
    assert tools == []
    provider.get_tools.assert_awaited_once()


@pytest.mark.asyncio
async def test_non_active_instances_reject_provider_actions(world, monkeypatch):
    owner = world["owner"]
    token = _token(owner)
    provider = MagicMock()
    provider.domain = "withings"
    provider.execute_custom_action = AsyncMock(return_value={"ok": True})
    provider.handle_notification_action = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        integrations_endpoint, "_guard_revoked_provider", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry, "get_provider", lambda domain: provider
    )
    monkeypatch.setattr(
        integrations_endpoint.integration_registry,
        "has_capability",
        lambda domain, cap: True,
    )

    for status in ("PAUSED", "EXPIRED", "ERROR"):
        integration_id = await make_integration(
            tenant_id=owner["tenant_id"],
            user_id=owner["user_id"],
            patient_id=owner["patient_id"],
            provider="withings",
            status=status,
        )
        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await integrations_endpoint.execute_custom_action(
                    integration_id=str(integration_id),
                    action_id="probe",
                    patient_id=str(owner["patient_id"]),
                    payload=None,
                    current_user=token,
                    db=db,
                )
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "integration_not_active"
        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as note_exc:
                await integrations_endpoint.execute_notification_action(
                    domain="withings",
                    integration_id=str(integration_id),
                    action_id="ack",
                    payload={},
                    current_user=token,
                    db=db,
                )
        assert note_exc.value.status_code == 409
        assert note_exc.value.detail["code"] == "integration_not_active"
    provider.execute_custom_action.assert_not_awaited()
    provider.handle_notification_action.assert_not_awaited()

    active_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    await grant_official_consent(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        extension_id="withings",
    )
    async with AsyncSessionLocal() as db:
        result = await integrations_endpoint.execute_custom_action(
            integration_id=str(active_id),
            action_id="probe",
            patient_id=str(owner["patient_id"]),
            payload=None,
            current_user=token,
            db=db,
        )
    assert result == {"ok": True}
    provider.execute_custom_action.assert_awaited()
    async with AsyncSessionLocal() as db:
        note_result = await integrations_endpoint.execute_notification_action(
            domain="withings",
            integration_id=str(active_id),
            action_id="ack",
            payload={},
            current_user=token,
            db=db,
        )
    assert note_result == {"ok": True}
    provider.handle_notification_action.assert_awaited()


# ---------------------------------------------------------------------------
# Stale diagnostics error class
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_diagnostics_error_class_follows_latest_run(async_client: AsyncClient, world):
    owner = world["owner"]
    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as db:
        db.add_all(
            [
                IntegrationSyncLog(
                    integration_id=integration_id,
                    tenant_id=owner["tenant_id"],
                    status="failed",
                    records_synced=0,
                    error_class=IntegrationSyncErrorClass.RATE_LIMITED,
                    started_at=now - timedelta(hours=2),
                    completed_at=now - timedelta(hours=2),
                ),
                IntegrationSyncLog(
                    integration_id=integration_id,
                    tenant_id=owner["tenant_id"],
                    status="success",
                    records_synced=4,
                    started_at=now - timedelta(hours=1),
                    completed_at=now - timedelta(hours=1),
                ),
            ]
        )
        await db.commit()
    response = await async_client.get(
        f"/api/v1/integrations/instance/{integration_id}/diagnostics"
        f"?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert response.status_code == 200
    data = response.json()
    assert data["lastRun"]["status"] == "success"
    assert data["lastRun"]["errorClass"] is None
    assert data["errorClass"] is None
    assert data["rateLimit"]["lastErrorClass"] is None
