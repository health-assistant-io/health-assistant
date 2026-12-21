"""Authenticated catalog + asset API: verified payload, scoping, ETag, refusals."""

from __future__ import annotations

import json

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.api.v1.endpoints import integrations as integrations_endpoint
from app.core.database import AsyncSessionLocal
from app.extensions.catalog.parse_catalog import (
    assets_dir,
    load_asset_manifest,
    load_bundled_manifests,
)
from app.models.extension_catalog_model import load_or_create_catalog_state
from app.schemas.user import TokenData
from app.services.integration import catalog_service
from app.services.integration.catalog import state as catalog_state
from tests._catalog_testing import (
    clear_catalog_state,
    create_org_user,
    create_patient,
    make_integration,
    revocation_record,
)


@pytest_asyncio.fixture(autouse=True)
async def _clean_catalog_state():
    await clear_catalog_state()
    yield
    await clear_catalog_state()


@pytest_asyncio.fixture
async def catalog_context():
    owner = await create_org_user(role="USER")
    other = await create_org_user(role="USER")
    other_patient = await create_patient(owner["tenant_id"], name="Other Patient")
    await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="webhook",
        status="ERROR",
    )
    # Same caller, different patient, and a different user on the same patient
    # must both be excluded from the catalog overlay.
    await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=other_patient,
        provider="withings",
        status="ACTIVE",
    )
    await make_integration(
        tenant_id=other["tenant_id"],
        user_id=other["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    return {"owner": owner, "other": other, "other_patient": other_patient}


@pytest.mark.asyncio
async def test_catalog_requires_session(async_client: AsyncClient, catalog_context):
    response = await async_client.get(
        f"/api/v1/integrations/catalog?patient_id={catalog_context['owner']['patient_id']}"
    )
    assert response.status_code in (401, 403)


@pytest.mark.asyncio
async def test_catalog_payload_verified_scoped_and_no_secrets(
    async_client: AsyncClient, catalog_context
):
    owner = catalog_context["owner"]
    patient_id = str(owner["patient_id"])
    response = await async_client.get(
        f"/api/v1/integrations/catalog?patient_id={patient_id}",
        headers=owner["headers"],
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    etag_header = response.headers["etag"]
    assert etag_header.startswith('"sha256:')
    payload = response.json()
    assert payload["schemaVersion"] == 1
    assert payload["catalogEtag"] == etag_header.strip('"')
    catalog = payload["catalog"]
    assert catalog["catalogSchemaVersion"] == 1
    assert catalog["catalogVersion"]
    assert catalog["catalogDigest"].startswith("sha256:")
    assert catalog["source"] == "bundled"
    assert catalog["verifiedKeyId"]
    assert catalog["generatedAt"].endswith("Z")

    bindings = load_bundled_manifests()
    entries = {entry["id"]: entry for entry in catalog["integrations"]}
    assert {"withings", "webhook", "dexcom"} <= set(entries)
    withings = entries["withings"]
    binding = bindings["withings"]
    assert withings["version"] == binding.version
    assert withings["manifestDigest"] == binding.manifest_digest
    assert set(withings["capabilities"]) == set(binding.capabilities)
    assert set(withings["dataClasses"]) == set(binding.data_classes)
    assert withings["compat"] == {
        "apiVersion": binding.api_version,
        "kindVersion": binding.kind_version,
        "kind": binding.kind,
    }
    assert withings["tier"] == "Official"
    assert withings["officialBundled"] is True
    assert withings["installed"] is True
    assert withings["enabled"] is True
    assert withings["revoked"] is False
    assert withings["updateAvailable"] is False
    assert withings["requiresCoreUpgrade"] is False
    assert withings["catalogMismatch"] is False
    assert withings["display"]["title"]
    assert withings["icon"] == "withings"

    webhook = entries["webhook"]
    assert webhook["installed"] is True
    assert webhook["enabled"] is False
    dexcom = entries["dexcom"]
    assert dexcom["availability"] == "planned"
    assert dexcom["officialBundled"] is False
    assert dexcom["tier"] is None
    assert dexcom["capabilities"] == []
    assert dexcom["display"]["title"]

    devices = catalog["devices"]
    assert devices["schemaVersion"] == 1
    assert devices["devices"]
    device = devices["devices"][0]
    for key in ("id", "vendor", "model", "category", "aliases", "availability", "routes"):
        assert key in device

    overlay = payload["overlay"]
    assert overlay["patientId"] == patient_id
    assert [row["domain"] for row in overlay["installed"]] == ["withings", "webhook"]
    assert {row["id"] for row in overlay["installed"]}

    body_text = json.dumps(payload)
    for forbidden in (
        "user_config",
        "access_token",
        "refresh_token",
        "_encrypted",
        "webhook_secret",
        "api_secret",
        "password",
    ):
        assert forbidden not in body_text

    # ETag conditional 304 (quoted header and payload value both work).
    conditional = await async_client.get(
        f"/api/v1/integrations/catalog?patient_id={patient_id}",
        headers={**owner["headers"], "If-None-Match": etag_header},
    )
    assert conditional.status_code == 304
    assert conditional.content == b""
    assert conditional.headers["cache-control"] == "private, no-store"
    assert conditional.headers["etag"] == etag_header

    # Another user's patient query yields an empty overlay (no cross-scope leak).
    foreign_patient_id = str(catalog_context["other"]["patient_id"])
    other_patient = await async_client.get(
        f"/api/v1/integrations/catalog?patient_id={foreign_patient_id}",
        headers=owner["headers"],
    )
    assert other_patient.status_code == 200
    assert other_patient.json()["overlay"]["installed"] == []

    # /active shares the exact same scoped overlay helper.
    active = await async_client.get(
        f"/api/v1/integrations/active?patient_id={patient_id}",
        headers=owner["headers"],
    )
    assert active.status_code == 200
    assert active.json() == overlay["installed"]


@pytest.mark.asyncio
async def test_catalog_asset_serves_only_manifest_ids_and_blocks_traversal(
    async_client: AsyncClient, catalog_context
):
    owner = catalog_context["owner"]
    manifest = load_asset_manifest()
    record = manifest.assets["withings"]
    expected = (assets_dir() / record.file).read_bytes()

    response = await async_client.get(
        "/api/v1/integrations/catalog/assets/withings", headers=owner["headers"]
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"].startswith("private")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["etag"] == f'"{record.sha256}"'
    assert response.content == expected

    cached = await async_client.get(
        "/api/v1/integrations/catalog/assets/withings",
        headers={**owner["headers"], "If-None-Match": response.headers["etag"]},
    )
    assert cached.status_code == 304
    assert cached.content == b""

    unknown = await async_client.get(
        "/api/v1/integrations/catalog/assets/not-in-manifest", headers=owner["headers"]
    )
    assert unknown.status_code == 404
    assert unknown.json()["detail"]["code"] == "catalog_asset_not_found"

    for attempt in (
        "..%2Fcatalog.json",
        "%2e%2e%2fcatalog.json",
        "Withings",
        "withings.png",
        "manifest",
    ):
        bad = await async_client.get(
            f"/api/v1/integrations/catalog/assets/{attempt}", headers=owner["headers"]
        )
        assert bad.status_code == 404, attempt
        assert "signed" not in bad.text


@pytest.mark.asyncio
async def test_catalog_and_asset_answer_typed_503_when_bundled_unavailable(
    async_client: AsyncClient, catalog_context, monkeypatch
):
    def _boom(*args, **kwargs):
        raise catalog_service.CatalogServiceError(
            "catalog_signature_invalid", "bundled catalog failed verification"
        )

    monkeypatch.setattr(catalog_state, "_load_bundled_verified", _boom)
    owner = catalog_context["owner"]
    catalog = await async_client.get(
        f"/api/v1/integrations/catalog?patient_id={owner['patient_id']}",
        headers=owner["headers"],
    )
    assert catalog.status_code == 503
    assert catalog.json()["detail"]["code"] == "catalog_unavailable"
    asset = await async_client.get(
        "/api/v1/integrations/catalog/assets/withings", headers=owner["headers"]
    )
    assert asset.status_code == 503
    assert asset.json()["detail"]["code"] == "catalog_unavailable"


@pytest.mark.asyncio
async def test_revoked_integration_cannot_be_installed(catalog_context):
    owner = catalog_context["owner"]
    async with AsyncSessionLocal() as db:
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("dev-dummy", reason_key="security_revoked")],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    flow = MagicMock()
    current_user = TokenData(
        user_id=owner["user_id"],
        tenant_id=owner["tenant_id"],
        role="USER",
    )
    async with AsyncSessionLocal() as db:
        with (
            patch.object(
                integrations_endpoint, "is_domain_disabled", new=AsyncMock(return_value=False)
            ),
            patch.object(
                integrations_endpoint.integration_registry,
                "get_config_flow",
                return_value=flow,
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await integrations_endpoint.submit_config_flow(
                domain="dev_dummy",
                patient_id=str(owner["patient_id"]),
                payload={},
                current_user=current_user,
                db=db,
            )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "integration_revoked"
    assert exc.value.detail["reasonKey"] == "security_revoked"
    flow.validate_input.assert_not_called()


@pytest.mark.asyncio
async def test_revoked_provider_execution_is_blocked_with_audit(catalog_context):
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException
    from sqlalchemy import select

    from app.models.audit_model import AuditEvent
    from app.models.enums import IntegrationStatus
    from app.models.user_integration import UserIntegration

    owner = catalog_context["owner"]
    async with AsyncSessionLocal() as db:
        integration = (
            (
                await db.execute(
                    select(UserIntegration).where(
                        UserIntegration.user_id == owner["user_id"],
                        UserIntegration.patient_id == owner["patient_id"],
                        UserIntegration.provider == "withings",
                    )
                )
            )
            .scalars()
            .first()
        )
        assert integration is not None
        integration_id = integration.id
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("withings", reason_key="security_revoked")],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()

    provider = MagicMock()
    provider.execute_custom_action = AsyncMock(return_value={"ok": True})
    current_user = TokenData(
        user_id=owner["user_id"],
        tenant_id=owner["tenant_id"],
        role="USER",
    )
    async with AsyncSessionLocal() as db:
        with (
            patch.object(
                integrations_endpoint.integration_registry,
                "get_provider",
                return_value=provider,
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await integrations_endpoint.execute_custom_action(
                integration_id=str(integration_id),
                action_id="probe",
                patient_id=str(owner["patient_id"]),
                payload=None,
                current_user=current_user,
                db=db,
            )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "integration_revoked"
    assert exc.value.detail["reasonKey"] == "security_revoked"
    provider.execute_custom_action.assert_not_awaited()

    async with AsyncSessionLocal() as db:
        integration = await db.get(UserIntegration, integration_id)
        assert integration is not None
        assert integration.status == IntegrationStatus.ERROR
        audits = list(
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.revoked_disable",
                        AuditEvent.resource_id == integration_id,
                    )
                )
            ).scalars()
        )
    assert len(audits) == 1
    assert (audits[0].new_value or {})["reasonKey"] == "security_revoked"
    assert (audits[0].new_value or {})["trigger"] == "post_load_execution_check"


# ---------------------------------------------------------------------------
# Post-load revocation guard: remaining execution paths
# ---------------------------------------------------------------------------

_REVOKED_SECRET = "a-very-strong-secret-1234"


async def _seed_withings_revocation(owner, *, reason_key: str = "security_revoked"):
    from sqlalchemy import select

    from app.models.enums import IntegrationStatus
    from app.models.user_integration import UserIntegration

    async with AsyncSessionLocal() as db:
        integration = (
            (
                await db.execute(
                    select(UserIntegration).where(
                        UserIntegration.user_id == owner["user_id"],
                        UserIntegration.patient_id == owner["patient_id"],
                        UserIntegration.provider == "withings",
                        UserIntegration.status == IntegrationStatus.ACTIVE,
                    )
                )
            )
            .scalars()
            .first()
        )
        assert integration is not None
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("withings", reason_key=reason_key)],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()
        return integration.id


async def _seed_machine_integration(owner, *, secret_field: str) -> object:

    from app.models.enums import IntegrationStatus
    from app.models.user_integration import UserIntegration

    integration_id = await make_integration(
        tenant_id=owner["tenant_id"],
        user_id=owner["user_id"],
        patient_id=owner["patient_id"],
        provider="withings",
        status="ACTIVE",
    )
    async with AsyncSessionLocal() as db:
        integration = await db.get(UserIntegration, integration_id)
        assert integration is not None
        integration.user_config = {secret_field: _REVOKED_SECRET}
        row = await load_or_create_catalog_state(db)
        row.state = {
            "schemaVersion": 1,
            "source": "bundled",
            "knownRevocations": [revocation_record("withings", reason_key="security_revoked")],
        }
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(row, "state")
        await db.commit()
        assert integration.status == IntegrationStatus.ACTIVE
        return integration_id


async def _assert_revoked_disable_audit(integration_id, *, expected: bool) -> None:
    from sqlalchemy import select

    from app.models.audit_model import AuditEvent
    from app.models.enums import IntegrationStatus
    from app.models.user_integration import UserIntegration

    async with AsyncSessionLocal() as db:
        integration = await db.get(UserIntegration, integration_id)
        assert integration is not None
        audits = list(
            (
                await db.execute(
                    select(AuditEvent).where(
                        AuditEvent.action == "integration.revoked_disable",
                        AuditEvent.resource_id == integration_id,
                    )
                )
            ).scalars()
        )
        if not expected:
            assert integration.status == IntegrationStatus.ACTIVE
            assert audits == []
            return
        assert integration.status == IntegrationStatus.ERROR
        assert len(audits) == 1
        assert (audits[0].new_value or {})["reasonKey"] == "security_revoked"
        assert (audits[0].new_value or {})["trigger"] == "post_load_execution_check"


def _machine_request(body: bytes, headers: dict | None = None, method: str = "POST"):
    from unittest.mock import AsyncMock, MagicMock

    request = MagicMock()
    request.method = method
    request.headers = headers or {}
    request.url = MagicMock()
    request.url.query = ""
    request.body = AsyncMock(return_value=body)
    return request


@pytest.mark.asyncio
async def test_revoked_provider_notification_action_is_blocked(catalog_context):
    from fastapi import HTTPException

    owner = catalog_context["owner"]
    integration_id = await _seed_withings_revocation(owner)
    current_user = TokenData(user_id=owner["user_id"], tenant_id=owner["tenant_id"], role="USER")
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.execute_notification_action(
                domain="withings",
                integration_id=str(integration_id),
                action_id="ack",
                payload={},
                current_user=current_user,
                db=db,
            )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "integration_revoked"
    assert exc.value.detail["reasonKey"] == "security_revoked"
    await _assert_revoked_disable_audit(integration_id, expected=True)


@pytest.mark.asyncio
async def test_revoked_provider_manual_sync_is_blocked(catalog_context):
    from fastapi import HTTPException

    owner = catalog_context["owner"]
    integration_id = await _seed_withings_revocation(owner)
    current_user = TokenData(user_id=owner["user_id"], tenant_id=owner["tenant_id"], role="USER")
    async with AsyncSessionLocal() as db:
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.sync_integration(
                integration_id=str(integration_id),
                patient_id=str(owner["patient_id"]),
                current_user=current_user,
                db=db,
            )
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "integration_revoked"
    assert exc.value.detail["reasonKey"] == "security_revoked"
    await _assert_revoked_disable_audit(integration_id, expected=True)


@pytest.mark.asyncio
async def test_revoked_provider_webhook_requires_signature_then_blocks(catalog_context):
    import hashlib
    import hmac
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    owner = catalog_context["owner"]
    integration_id = await _seed_machine_integration(owner, secret_field="webhook_secret")
    body = b'{"type":"heart_rate","value":72}'
    provider = MagicMock()
    provider.handle_webhook = AsyncMock(return_value=[])

    async with AsyncSessionLocal() as db:
        with (
            patch.object(
                integrations_endpoint.integration_registry,
                "get_provider",
                return_value=provider,
            ),
            patch.object(
                integrations_endpoint.integration_registry,
                "get_config_flow",
                return_value=None,
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await integrations_endpoint.integration_webhook(
                domain="withings",
                integration_id=str(integration_id),
                request=_machine_request(body, {}),
                db=db,
            )
    assert exc.value.status_code == 401
    provider.handle_webhook.assert_not_awaited()
    await _assert_revoked_disable_audit(integration_id, expected=False)

    signature = hmac.new(_REVOKED_SECRET.encode(), body, hashlib.sha256).hexdigest()
    async with AsyncSessionLocal() as db:
        with (
            patch.object(
                integrations_endpoint.integration_registry,
                "get_provider",
                return_value=provider,
            ),
            patch.object(
                integrations_endpoint.integration_registry,
                "get_config_flow",
                return_value=None,
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await integrations_endpoint.integration_webhook(
                domain="withings",
                integration_id=str(integration_id),
                request=_machine_request(body, {"X-Webhook-Signature": signature}),
                db=db,
            )
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "integration_revoked"
    assert exc.value.detail["reasonKey"] == "security_revoked"
    provider.handle_webhook.assert_not_awaited()
    await _assert_revoked_disable_audit(integration_id, expected=True)


@pytest.mark.asyncio
async def test_revoked_provider_api_proxy_requires_signature_then_blocks(catalog_context):
    import hashlib
    import hmac
    import time
    from unittest.mock import AsyncMock, MagicMock, patch

    from fastapi import HTTPException

    owner = catalog_context["owner"]
    integration_id = await _seed_machine_integration(owner, secret_field="api_secret")
    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value={"ok": True})

    async with AsyncSessionLocal() as db:
        with (
            patch.object(
                integrations_endpoint.integration_registry,
                "get_provider",
                return_value=provider,
            ),
            patch.object(
                integrations_endpoint.integration_registry,
                "get_config_flow",
                return_value=None,
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await integrations_endpoint.integration_api_proxy(
                domain="withings",
                integration_id=str(integration_id),
                path="data",
                request=_machine_request(b"", {}),
                db=db,
            )
    assert exc.value.status_code == 401
    provider.handle_api_request.assert_not_awaited()
    await _assert_revoked_disable_audit(integration_id, expected=False)

    timestamp = int(time.time())
    canonical = f"POST\ndata\n{timestamp}\n".encode()
    signature = hmac.new(_REVOKED_SECRET.encode(), canonical, hashlib.sha256).hexdigest()
    async with AsyncSessionLocal() as db:
        with (
            patch.object(
                integrations_endpoint.integration_registry,
                "get_provider",
                return_value=provider,
            ),
            patch.object(
                integrations_endpoint.integration_registry,
                "get_config_flow",
                return_value=None,
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await integrations_endpoint.integration_api_proxy(
                domain="withings",
                integration_id=str(integration_id),
                path="data",
                request=_machine_request(
                    b"",
                    {
                        "X-Api-Signature": signature,
                        "X-Api-Timestamp": str(timestamp),
                    },
                ),
                db=db,
            )
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "integration_revoked"
    assert exc.value.detail["reasonKey"] == "security_revoked"
    provider.handle_api_request.assert_not_awaited()
    await _assert_revoked_disable_audit(integration_id, expected=True)
