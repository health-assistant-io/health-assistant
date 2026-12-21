"""ADR-0089 §6 — signed bridge ``GET /catalog`` route.

Covers the kill-switch (off → typed 404 ``feature_disabled`` and absent from
``surface_flags``), the flattened response shape, strict ``(tenant_id,
user_id, patient_id)`` scoping, ``patient:read`` + live-reach refusal, revoked/
incompatible flags, the 256 KiB budget, no secrets/raw errors, forward
tolerance of unknown response fields, and the golden fixture consumed by the
Android app.
"""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import pathlib
import time
import types
import uuid
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.errors import AuthorizationError, NotFoundError
from app.extensions.builtin.health_assistant_bridge import provider as provider_mod
from app.extensions.builtin.health_assistant_bridge.provider import (
    MAX_CATALOG_RESPONSE_BYTES,
    PATIENT_SCOPED_READ_PERMISSIONS,
    HealthAssistantBridgeProvider,
)
from app.extensions.catalog.canonical import canonical_bytes
from app.extensions.sdk import BridgeError
from app.models.extension_catalog_model import load_or_create_catalog_state
from app.models.fhir.patient import Patient
from app.models.integration_principal import IntegrationPrincipal
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration import catalog_service
from app.services.integration.catalog import state as catalog_state
from tests._catalog_testing import clear_catalog_state, revocation_record
from tests._principal_helpers import narrow_principal

CORE_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCHEMA_DIR = (
    CORE_ROOT / "backend" / "app" / "extensions" / "builtin" / "health_assistant_bridge" / "schema"
)
GOLDEN_CATALOG = (
    CORE_ROOT
    / "integrations"
    / "health-assistant-bridge"
    / "conformance"
    / "fixtures"
    / "catalog.json"
)
SECRET = "catalog-bridge-secret-value-123456"

_last_ts = 0


def _next_ts() -> int:
    global _last_ts
    _last_ts = max(int(time.time()), _last_ts + 1)
    return _last_ts


def _sign(secret: str, method: str, path: str, body: bytes, timestamp: int) -> str:
    parts = [
        method.upper().encode(),
        b"\n",
        path.encode(),
        b"\n",
        f"{timestamp}".encode(),
        b"\n",
        body,
    ]
    return hmac.new(secret.encode(), b"".join(parts), hashlib.sha256).hexdigest()


def _signed_request(secret: str, method: str, path: str, body: bytes = b""):
    ts = _next_ts()
    req = MagicMock()
    req.method = method
    req.headers = {
        "X-Api-Signature": _sign(secret, method, path, body, ts),
        "X-Api-Timestamp": str(ts),
    }
    req.url = types.SimpleNamespace(query="")
    req.query_params = {}

    async def _body():
        return body

    req.body = _body
    return req


def _get_request(query: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.query_params = query or {}
    return req


@pytest_asyncio.fixture(autouse=True)
async def _clean_catalog_state():
    await clear_catalog_state()
    yield
    await clear_catalog_state()


@pytest.fixture(autouse=True)
def _enable_catalog(monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_CATALOG_ENABLED", True)


async def _make_world(
    *,
    scopes: list[str] | None = None,
    bind_foreign: bool = False,
) -> dict:
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    patient_foreign = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Bridge catalog", slug=f"bcat-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add_all(
            [
                UserModel(
                    id=owner_id,
                    email=f"bcat-owner-{owner_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="USER",
                ),
                UserModel(
                    id=other_user_id,
                    email=f"bcat-other-{other_user_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="USER",
                ),
            ]
        )
        await db.flush()
        db.add_all(
            [
                Patient(
                    id=patient_a,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "A", "given": ["Bound"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_b,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "B", "given": ["SameUser"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_foreign,
                    tenant_id=tenant_id,
                    user_id=other_user_id,
                    name={"family": "Foreign", "given": ["Patient"]},
                    gender="UNKNOWN",
                ),
            ]
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_foreign if bind_foreign else patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={"api_secret": SECRET},
            )
        )
        # Same user+patient instances (the only ones the bridge overlay may see).
        db.add_all(
            [
                UserIntegration(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    patient_id=patient_a,
                    provider="withings",
                    status="ACTIVE",
                    user_config={"access_token": "super-secret-withings-token"},
                ),
                UserIntegration(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    patient_id=patient_a,
                    provider="webhook",
                    status="ERROR",
                    user_config={"webhook_secret": "super-secret-webhook"},
                ),
                # Same user, other patient — excluded.
                UserIntegration(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    patient_id=patient_b,
                    provider="withings",
                    status="ACTIVE",
                    user_config={},
                ),
                # Other user, same patient — excluded.
                UserIntegration(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    user_id=other_user_id,
                    patient_id=patient_a,
                    provider="withings",
                    status="ACTIVE",
                    user_config={},
                ),
            ]
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
        await narrow_principal(db, integration, scopes or ["patient:read"])
        await db.commit()
    from tests._catalog_testing import grant_official_consent

    await grant_official_consent(
        tenant_id=tenant_id,
        user_id=owner_id,
        extension_id="health-assistant-bridge",
    )
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "other_user_id": other_user_id,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "patient_foreign": patient_foreign,
        "integration_id": integration_id,
    }


async def _load_integration(integration_id) -> UserIntegration:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()


async def _provider_catalog(ctx: dict) -> dict:
    integration = await _load_integration(ctx["integration_id"])
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        integration=integration,
        path="catalog",
        method="GET",
        request=_get_request(),
    )


async def _proxy_catalog(ctx: dict) -> dict:
    from app.api.v1.endpoints import integrations as ep

    async with AsyncSessionLocal() as db:
        with patch.object(
            ep.integration_registry,
            "get_provider",
            return_value=HealthAssistantBridgeProvider(),
        ):
            request = _signed_request(SECRET, "GET", "catalog")
            return await ep.integration_api_proxy(
                domain="health_assistant_bridge",
                integration_id=str(ctx["integration_id"]),
                path="catalog",
                request=request,
                db=db,
            )


async def _purge_principals(ctx: dict) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            IntegrationPrincipal.__table__.delete().where(
                IntegrationPrincipal.tenant_id == ctx["tenant_id"]
            )
        )
        await db.commit()


@pytest.mark.asyncio
async def test_default_flag_is_off_and_not_in_surface_flags():
    assert type(settings).model_fields["BRIDGE_CATALOG_ENABLED"].default is False
    assert provider_mod.BRIDGE_SURFACE_FLAGS["catalog"] == "BRIDGE_CATALOG_ENABLED"
    assert "device_catalog" in provider_mod.BRIDGE_FEATURES
    assert PATIENT_SCOPED_READ_PERMISSIONS["_api_catalog"].value == "patient:read"


@pytest.mark.asyncio
async def test_catalog_flag_off_returns_typed_404_and_absent_from_surface_flags(
    monkeypatch,
):
    from fastapi import HTTPException

    ctx = await _make_world(scopes=["patient:read"])
    try:
        monkeypatch.setattr(settings, "BRIDGE_CATALOG_ENABLED", False)
        with pytest.raises(HTTPException) as exc:
            await _proxy_catalog(ctx)
        assert exc.value.status_code == 404
        assert exc.value.detail["code"] == "feature_disabled"

        # The status handshake advertises the runtime switch only when enabled.
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        status = await provider._api_status(integration, MagicMock())
        assert "catalog" not in status["surface_flags"]
        assert "device_catalog" in status["bridge_features"]

        monkeypatch.setattr(settings, "BRIDGE_CATALOG_ENABLED", True)
        status = await provider._api_status(integration, MagicMock())
        assert "catalog" in status["surface_flags"]
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_signed_proxy_get_catalog_shape_scoping_and_no_secrets():
    ctx = await _make_world(scopes=["patient:read"])
    try:
        payload = await _proxy_catalog(ctx)
        assert set(payload) == {
            "schemaVersion",
            "feature",
            "catalogVersion",
            "catalogDigest",
            "catalogEtag",
            "generatedAt",
            "integrations",
            "devices",
            "installed",
        }
        assert payload["schemaVersion"] == 1
        assert payload["feature"] == "device_catalog"
        assert payload["catalogVersion"]
        assert payload["catalogDigest"].startswith("sha256:")
        assert payload["generatedAt"].endswith("Z")

        without_etag = {k: v for k, v in payload.items() if k != "catalogEtag"}
        expected_etag = "sha256:" + hashlib.sha256(canonical_bytes(without_etag)).hexdigest()
        assert payload["catalogEtag"] == expected_etag

        async with AsyncSessionLocal() as db:
            resolved = await catalog_service.load_effective_catalog(db)
        assert payload["catalogDigest"] == resolved.catalog.catalog_digest
        assert payload["catalogVersion"] == resolved.catalog.catalog_version

        devices = payload["devices"]
        assert devices["schemaVersion"] == 1
        assert devices["devices"]
        assert {"id", "vendor", "model", "category", "aliases", "availability", "routes"} <= set(
            devices["devices"][0]
        )

        entries = {entry["id"]: entry for entry in payload["integrations"]}
        assert {"withings", "webhook", "dexcom", "health-assistant-bridge"} <= set(entries)
        withings = entries["withings"]
        assert withings["installed"] is True
        assert withings["enabled"] is True
        assert withings["tier"] == "Official"
        assert withings["updateAvailable"] is False
        assert withings["requiresCoreUpgrade"] is False
        assert withings["incompatible"] is False
        assert withings["revoked"] is False
        assert withings["compat"]["apiVersion"]
        assert withings["display"]["title"]
        webhook = entries["webhook"]
        assert webhook["installed"] is True
        assert webhook["enabled"] is False

        # Only the bound (tenant, user, patient) rows: same user's other
        # patient and the other user's same-patient instance are excluded.
        installed = payload["installed"]
        assert sorted(row["integrationId"] for row in installed) == [
            "health-assistant-bridge",
            "webhook",
            "withings",
        ]
        by_id = {row["integrationId"]: row for row in installed}
        assert by_id["withings"] == {
            "integrationId": "withings",
            "enabled": True,
            "status": "ACTIVE",
        }
        assert by_id["webhook"] == {
            "integrationId": "webhook",
            "enabled": False,
            "status": "ERROR",
        }

        body = json.dumps(payload)
        for forbidden in (
            "api_secret",
            "user_config",
            "access_token",
            "refresh_token",
            "_encrypted",
            "webhook_secret",
            "super-secret-withings-token",
            "super-secret-webhook",
            SECRET,
        ):
            assert forbidden not in body
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_catalog_requires_patient_read():
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        with pytest.raises(AuthorizationError) as excinfo:
            await _provider_catalog(ctx)
        assert excinfo.value.status_code == 403
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_catalog_foreign_bound_patient_is_hidden_404():
    ctx = await _make_world(scopes=["patient:read"], bind_foreign=True)
    try:
        with pytest.raises(NotFoundError) as excinfo:
            await _provider_catalog(ctx)
        assert excinfo.value.status_code == 404
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_catalog_surfaces_revoked_and_incompatible_flags(monkeypatch):
    ctx = await _make_world(scopes=["patient:read"])
    try:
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

        real_load = catalog_service.load_effective_catalog

        async def _patched_load(db, **kwargs):
            resolved = await real_load(db, **kwargs)
            catalog = resolved.catalog
            integrations = dict(catalog.integrations)
            integrations["webhook"] = dataclasses.replace(
                integrations["webhook"], incompatible=True
            )
            return dataclasses.replace(
                resolved,
                catalog=dataclasses.replace(catalog, integrations=integrations),
            )

        monkeypatch.setattr(catalog_service, "load_effective_catalog", _patched_load)

        payload = await _provider_catalog(ctx)
        entries = {entry["id"]: entry for entry in payload["integrations"]}
        dev_dummy = entries["dev-dummy"]
        assert dev_dummy["revoked"] is True
        assert dev_dummy["reasonKey"] == "security_revoked"
        assert dev_dummy["tier"] is None
        webhook = entries["webhook"]
        assert webhook["incompatible"] is True
        assert webhook["reasonKey"] == "incompatible"
        assert webhook["tier"] is None
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_catalog_response_size_budget_is_enforced(monkeypatch):
    ctx = await _make_world(scopes=["patient:read"])
    try:
        assert MAX_CATALOG_RESPONSE_BYTES == 256 * 1024
        payload = await _provider_catalog(ctx)
        assert len(canonical_bytes(payload)) <= MAX_CATALOG_RESPONSE_BYTES

        monkeypatch.setattr(provider_mod, "MAX_CATALOG_RESPONSE_BYTES", 4)
        with pytest.raises(BridgeError) as excinfo:
            await _provider_catalog(ctx)
        assert (excinfo.value.status_code, excinfo.value.code) == (
            503,
            "catalog_unavailable",
        )
    finally:
        await _purge_principals(ctx)


@pytest.mark.asyncio
async def test_catalog_unavailable_is_typed_without_raw_error_detail(monkeypatch):
    ctx = await _make_world(scopes=["patient:read"])
    try:

        def _boom(*args, **kwargs):
            raise catalog_service.CatalogServiceError(
                "catalog_signature_invalid", "raw-remote-error-detail-must-not-leak"
            )

        monkeypatch.setattr(catalog_state, "_load_bundled_verified", _boom)
        with pytest.raises(BridgeError) as excinfo:
            await _provider_catalog(ctx)
        assert (excinfo.value.status_code, excinfo.value.code) == (
            503,
            "catalog_unavailable",
        )
        assert "raw-remote-error-detail" not in str(excinfo.value)
    finally:
        await _purge_principals(ctx)


def test_golden_fixture_matches_schema_example_and_unknown_fields_are_ignored():
    schema = json.loads((SCHEMA_DIR / "bridge-api.schema.json").read_text())
    example = schema["components"]["CatalogResponse"]["examples"][0]
    golden = json.loads(GOLDEN_CATALOG.read_text())
    assert golden == example

    import importlib.util
    import sys

    models_path = (
        CORE_ROOT
        / "integrations"
        / "health-assistant-bridge"
        / "python-sdk"
        / "health_assistant_bridge"
        / "generated_models.py"
    )
    spec = importlib.util.spec_from_file_location("bridge_catalog_models_test", models_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    extended = {
        **example,
        "futureTopLevel": {"ignored": True},
        "integrations": [{**example["integrations"][0], "futureEntryField": ["ignored"]}],
        "installed": [{**example["installed"][0], "futureInstalledField": 1}],
    }
    model = module.CatalogResponse.model_validate(extended)
    assert model.schemaVersion == 1
    assert model.feature == "device_catalog"
    assert model.integrations[0].id == "withings"
    assert not hasattr(model, "futureTopLevel")
