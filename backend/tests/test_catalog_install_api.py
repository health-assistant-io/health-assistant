"""Official install/consent/lifecycle APIs, T1 notice and diagnostics."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm.attributes import flag_modified

from app.api.v1.endpoints import integrations as integrations_endpoint
from app.core.database import AsyncSessionLocal
from app.extensions import lifecycle
from app.extensions.catalog.baseline import load_baseline_snapshot
from app.extensions.catalog.canonical import loads_strict
from app.extensions.catalog.parse_catalog import load_bundled_manifests
from app.models.audit_model import AuditEvent
from app.models.enums import (
    ExtensionConsentDecision,
    IntegrationStatus,
    IntegrationSyncErrorClass,
    IntegrationSyncStream,
)
from app.models.extension_catalog_model import (
    CatalogEntryVersion,
    catalog_entry_version_id,
    load_or_create_catalog_state,
)
from app.models.extension_source_model import ExtensionConsent
from app.models.user_integration import (
    IntegrationSyncLog,
    IntegrationSyncState,
    UserIntegration,
)
from app.services.integration import (
    catalog_service,
)
from app.services.integration import (
    extension_consent_service as consents,
)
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


async def _audits(action: str) -> list[AuditEvent]:
    async with AsyncSessionLocal() as db:
        return list(
            (
                await db.execute(
                    select(AuditEvent)
                    .where(AuditEvent.action == action)
                    .order_by(AuditEvent.created_at.desc())
                )
            )
            .scalars()
            .all()
        )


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

    audits = await _audits("integration.consent_recorded")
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
    assert await _audits("integration.catalog_install") == []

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
    audits = await _audits("integration.catalog_install")
    assert len(audits) == 1
    assert audits[0].resource_id == integration_id
    assert audits[0].new_value["extensionId"] == "dev-dummy"
    assert audits[0].new_value["manifestDigest"] == binding.manifest_digest
    assert audits[0].new_value["version"] == binding.version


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
    pause_audits = await _audits("integration.pause")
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
    enable_audits = await _audits("integration.enable")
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
async def test_resume_carries_over_unchanged_legacy_baseline_grants(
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
    audits = await _audits("integration.consent_recorded")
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
    audits = await _audits("integration.uninstall")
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
    assert data["circuit"]["threshold"] == 5
    assert data["circuit"]["cooldown_seconds"] == 900
    assert data["circuit"]["open_until"] is not None
    assert data["streams"]
    assert data["streams"][0]["circuit_state"] == "open"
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
