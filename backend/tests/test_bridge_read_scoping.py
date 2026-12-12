"""BRG-013 — every bridge read resolves the integration principal.

The HMAC secret authenticates the *instance*; it must not be able to read
clinical data after the principal is narrowed (or revoked). Before this test
only ``GET /doses`` resolved the principal, so a credential narrowed to one
permission still read the whole medication list and observations.

These are DB-backed tests: the principal is provisioned from the bridge
manifest and then narrowed in place, exactly as an operator would rotate it.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal
from app.core.errors import AuthorizationError, NotFoundError
from app.extensions.builtin.health_assistant_bridge.provider import (
    PATIENT_SCOPED_READ_PERMISSIONS,
    HealthAssistantBridgeProvider,
)
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.integration_principal import IntegrationPrincipal
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration.integration_actor import resolve_integration_actor
from app.services.integration.integration_principals import (
    active_principal_for_integration,
)


def _get_request(params: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.query_params = params or {}
    return req


def _post_request(payload: dict) -> MagicMock:
    req = AsyncMock()
    req.json = AsyncMock(return_value=payload)
    req.query_params = {}
    return req


@pytest.fixture(autouse=True)
def _enable_search(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_SEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "BRIDGE_TIMELINE_ENABLED", True)
    monkeypatch.setattr(settings, "BRIDGE_GRANTS_ENABLED", True)
    monkeypatch.setattr(settings, "BRIDGE_SUMMARY_ENABLED", True)
    monkeypatch.setattr(settings, "BRIDGE_SHARE_ENABLED", True)


async def _make_world(*, scopes: list[str], bind_foreign: bool = False) -> dict:
    """Tenant + USER owner + patient A (owned) + patient B (not reachable).

    ``bind_foreign=True`` binds the integration to patient B; the owner cannot
    reach it, so every read must answer 404 rather than leak that B exists.
    """
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    integration_id = uuid.uuid4()
    medication_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Bridge scope", slug=f"bscope-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"bscope-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="USER",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_a,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Owned", "given": ["A"]},
                gender="UNKNOWN",
            )
        )
        db.add(
            Patient(
                id=patient_b,
                tenant_id=tenant_id,
                user_id=None,
                name={"family": "Foreign", "given": ["B"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            Medication(
                id=medication_id,
                tenant_id=tenant_id,
                patient_id=patient_a,
                code={"text": "Lisinopril"},
            )
        )
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_b if bind_foreign else patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()

    # Provision from the manifest first (the normal lifecycle), then narrow the
    # stored scopes to what the operator actually issued.
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
        await resolve_integration_actor(db, integration)
        principal = await active_principal_for_integration(db, integration)
        principal.scopes = scopes
        await db.commit()

    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "integration_id": integration_id,
        "medication_id": medication_id,
    }


async def _purge(ctx: dict) -> None:
    tenant_id = ctx["tenant_id"]
    async with AsyncSessionLocal() as db:
        await db.execute(
            delete(IntegrationPrincipal).where(IntegrationPrincipal.tenant_id == tenant_id)
        )
        await db.execute(delete(UserIntegration).where(UserIntegration.tenant_id == tenant_id))
        await db.execute(delete(Medication).where(Medication.tenant_id == tenant_id))
        await db.execute(delete(Patient).where(Patient.tenant_id == tenant_id))
        await db.execute(delete(UserModel).where(UserModel.tenant_id == tenant_id))
        await db.execute(delete(TenantModel).where(TenantModel.id == tenant_id))
        await db.commit()


async def _load_integration(integration_id) -> UserIntegration:
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()


#: Every patient-scoped read in ``_ROUTES``. The id-bearing paths use a random
#: UUID: the guard runs before the handler parses the id, so denial must not
#: depend on whether the row exists.
PATIENT_READ_ROUTES: list[tuple[str, str]] = [
    ("GET", "observations/latest"),
    ("GET", "observations"),
    ("GET", "examinations"),
    ("GET", f"examinations/{uuid.uuid4()}"),
    ("GET", f"examinations/{uuid.uuid4()}/documents"),
    ("GET", f"examinations/{uuid.uuid4()}/status"),
    ("GET", f"examinations/{uuid.uuid4()}/logs"),
    ("GET", "documents"),
    ("GET", f"documents/{uuid.uuid4()}"),
    ("GET", f"documents/{uuid.uuid4()}/content"),
    ("GET", f"documents/{uuid.uuid4()}/preview"),
    ("GET", f"documents/{uuid.uuid4()}/text"),
    ("GET", f"documents/{uuid.uuid4()}/extract/status"),
    ("GET", "medications"),
    ("GET", "doses"),
    ("GET", "allergies"),
    ("GET", "vaccines"),
    ("GET", "clinical-events"),
    ("GET", f"clinical-events/{uuid.uuid4()}"),
    ("GET", "changes"),
    ("GET", "biomarkers"),
    ("POST", "search"),
    ("POST", "timeline"),
    ("POST", "summary"),
    ("GET", "share-links"),
]


def test_permission_map_covers_every_route_handler_it_names():
    """No permission entry may name a handler the dispatch table does not own."""
    from app.extensions.builtin.health_assistant_bridge.provider import _ROUTES

    handlers = {handler for _method, _pattern, handler in _ROUTES}
    missing = set(PATIENT_SCOPED_READ_PERMISSIONS) - handlers
    assert not missing, f"stale permission entries: {sorted(missing)}"


@pytest.mark.asyncio
async def test_narrowed_principal_is_refused_on_every_patient_read():
    """A credential holding only ``patient:read`` cannot read any clinical row."""
    ctx = await _make_world(scopes=["patient:read"])
    try:
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        for method, path in PATIENT_READ_ROUTES:
            request = _post_request({}) if method == "POST" else _get_request()
            with pytest.raises(AuthorizationError) as excinfo:
                await provider.handle_api_request(
                    integration=integration,
                    path=path,
                    method=method,
                    request=request,
                )
            assert excinfo.value.status_code == 403, (
                f"{method} /{path} did not refuse the narrowed principal: {excinfo.value!r}"
            )
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_narrowed_principal_keeps_only_its_own_read_surface():
    """clinical:read opens the clinical routes and closes the document routes."""
    ctx = await _make_world(scopes=["clinical:read"])
    try:
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()

        meds = await provider.handle_api_request(
            integration=integration,
            path="medications",
            method="GET",
            request=_get_request(),
        )
        assert [m["id"] for m in meds["data"]] == [str(ctx["medication_id"])]

        with pytest.raises(AuthorizationError) as excinfo:
            await provider.handle_api_request(
                integration=integration,
                path="documents",
                method="GET",
                request=_get_request(),
            )
        assert excinfo.value.status_code == 403
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_document_scope_cannot_read_medications():
    """The reverse narrowing holds too (the bug's exact reproduction)."""
    ctx = await _make_world(scopes=["document:read"])
    try:
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()

        docs = await provider.handle_api_request(
            integration=integration,
            path="documents",
            method="GET",
            request=_get_request(),
        )
        assert docs["data"] == []

        with pytest.raises(AuthorizationError) as excinfo:
            await provider.handle_api_request(
                integration=integration,
                path="medications",
                method="GET",
                request=_get_request(),
            )
        assert excinfo.value.status_code == 403
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_search_document_read_only_403():
    """W3.0.9: ``/search`` maps to CLINICAL_READ; document-read-only fails it."""
    ctx = await _make_world(scopes=["document:read"])
    try:
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        with pytest.raises(AuthorizationError) as excinfo:
            await provider.handle_api_request(
                integration=integration,
                path="search",
                method="POST",
                request=_post_request({"q": "anything"}),
            )
        assert excinfo.value.status_code == 403
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_search_clinical_read_only_omits_documents():
    """A clinical-read credential gets 200 clinical hits, never document rows."""
    from app.models.document_model import DocumentModel

    ctx = await _make_world(scopes=["clinical:read"])
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                DocumentModel(
                    tenant_id=ctx["tenant_id"],
                    patient_id=ctx["patient_a"],
                    owner_id=ctx["owner_id"],
                    filename="scope-search.pdf",
                    file_path="/tmp/scope-search.pdf",
                )
            )
            await db.commit()
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        result = await provider.handle_api_request(
            integration=integration,
            path="search",
            method="POST",
            request=_post_request({"q": "scope-search"}),
        )
        assert not [h for h in result["results"] if h["type"] == "document"]
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_timeline_clinical_read_only_omits_documents():
    """W3.0.6/W3.0.9: clinical:read gets the timeline, document items omitted."""
    from app.models.document_model import DocumentModel

    ctx = await _make_world(scopes=["clinical:read"])
    try:
        async with AsyncSessionLocal() as db:
            db.add(
                DocumentModel(
                    tenant_id=ctx["tenant_id"],
                    patient_id=ctx["patient_a"],
                    owner_id=ctx["owner_id"],
                    filename="scope-timeline.pdf",
                    file_path="/tmp/scope-timeline.pdf",
                )
            )
            await db.commit()
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        result = await provider.handle_api_request(
            integration=integration,
            path="timeline",
            method="POST",
            request=_post_request({}),
        )
        assert "data" in result
        assert not [item for item in result["data"] if item["type"] == "document"]
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_timeline_document_read_only_403():
    """W3.0.9: the map's CLINICAL_READ refuses a document-read-only credential."""
    ctx = await _make_world(scopes=["document:read"])
    try:
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()
        with pytest.raises(AuthorizationError) as excinfo:
            await provider.handle_api_request(
                integration=integration,
                path="timeline",
                method="POST",
                request=_post_request({}),
            )
        assert excinfo.value.status_code == 403
    finally:
        await _purge(ctx)


@pytest.mark.asyncio
async def test_foreign_bound_patient_is_404_not_403():
    """A patient outside the credential's reach is a hidden 404 (no existence leak)."""
    ctx = await _make_world(scopes=["clinical:read"], bind_foreign=True)
    try:
        integration = await _load_integration(ctx["integration_id"])
        provider = HealthAssistantBridgeProvider()

        with pytest.raises(NotFoundError) as excinfo:
            await provider.handle_api_request(
                integration=integration,
                path="medications",
                method="GET",
                request=_get_request(),
            )
        assert excinfo.value.status_code == 404
    finally:
        await _purge(ctx)
