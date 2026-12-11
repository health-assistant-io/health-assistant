"""W3.0.4 / W3.0.9 — bridge search scope and document-hit permission.

Search is always tenant + bound-patient scoped; the 3-character minimum is
the bridge contract (the web REST stays at 2). A clinical-read-only
credential gets clinical hits with document rows omitted; a document-read-only
credential fails the map's CLINICAL_READ with 403.
"""

import datetime
import uuid
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.extensions.sdk import BridgeError
from app.models.document_model import DocumentModel
from app.models.fhir.medication import Medication
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration.integration_actor import resolve_integration_actor
from app.services.integration.integration_principals import (
    active_principal_for_integration,
)


@pytest.fixture(autouse=True)
def _enable_search(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_SEARCH_ENABLED", True)


@pytest_asyncio.fixture
async def bridge_ctx():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Search", slug=f"srch-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"srch-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add_all(
            [
                Patient(
                    id=patient_a,
                    tenant_id=tenant_id,
                    name={"family": "A", "given": ["Bound"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_b,
                    tenant_id=tenant_id,
                    name={"family": "B", "given": ["Other"]},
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
                patient_id=patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "integration": integration,
    }


async def _seed(ctx, *, patient_id, filename=None, extracted_text=None, deleted=False):
    async with AsyncSessionLocal() as db:
        db.add(
            DocumentModel(
                tenant_id=ctx["tenant_id"],
                patient_id=patient_id,
                owner_id=ctx["owner_id"],
                filename=filename or "doc.pdf",
                file_path="/tmp/doc.pdf",
                extracted_text=extracted_text,
                deleted_at=datetime.datetime.now(datetime.UTC) if deleted else None,
            )
        )
        await db.commit()


async def _seed_medication(ctx, patient_id, text):
    async with AsyncSessionLocal() as db:
        db.add(
            Medication(
                tenant_id=ctx["tenant_id"],
                patient_id=patient_id,
                code={"text": text},
            )
        )
        await db.commit()


async def _narrow(ctx, scopes):
    async with AsyncSessionLocal() as db:
        await resolve_integration_actor(db, ctx["integration"])
        principal = await active_principal_for_integration(db, ctx["integration"])
        principal.scopes = scopes
        await db.commit()


def _request(payload: dict):
    req = AsyncMock()
    req.json = AsyncMock(return_value=payload)
    req.query_params = {}
    return req


@pytest.mark.asyncio
async def test_search_requires_three_chars(bridge_ctx):
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="search",
            method="POST",
            request=_request({"q": "ab"}),
        )
    assert exc.value.status_code == 422
    assert exc.value.code == "validation"


@pytest.mark.asyncio
async def test_search_matches_filename(bridge_ctx):
    token = f"file-{uuid.uuid4().hex[:8]}"
    await _seed(bridge_ctx, patient_id=bridge_ctx["patient_a"], filename=f"{token}.pdf")
    provider = HealthAssistantBridgeProvider()
    result = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="search",
        method="POST",
        request=_request({"q": token}),
    )
    assert any(h["type"] == "document" for h in result["results"])


@pytest.mark.asyncio
async def test_search_matches_extracted_text(bridge_ctx):
    token = f"text-{uuid.uuid4().hex[:8]}"
    await _seed(
        bridge_ctx,
        patient_id=bridge_ctx["patient_a"],
        filename="letter.pdf",
        extracted_text=f"the {token} value is normal",
    )
    provider = HealthAssistantBridgeProvider()
    result = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="search",
        method="POST",
        request=_request({"q": token}),
    )
    assert any(h["type"] == "document" for h in result["results"])


@pytest.mark.asyncio
async def test_search_never_returns_another_patient_or_soft_deleted(bridge_ctx):
    token = f"private-{uuid.uuid4().hex[:8]}"
    await _seed(bridge_ctx, patient_id=bridge_ctx["patient_a"], filename=f"{token}-a.pdf")
    await _seed(bridge_ctx, patient_id=bridge_ctx["patient_b"], filename=f"{token}-b.pdf")
    await _seed(
        bridge_ctx,
        patient_id=bridge_ctx["patient_a"],
        filename=f"{token}-deleted.pdf",
        deleted=True,
    )
    provider = HealthAssistantBridgeProvider()
    result = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="search",
        method="POST",
        # A client-supplied patient_id is ignored; the bound patient wins.
        request=_request({"q": token, "patient_id": str(bridge_ctx["patient_b"])}),
    )
    labels = [h["label"] for h in result["results"] if h["type"] == "document"]
    assert labels == [f"{token}-a.pdf"]


@pytest.mark.asyncio
async def test_search_types_filter(bridge_ctx):
    token = f"mix-{uuid.uuid4().hex[:8]}"
    await _seed(bridge_ctx, patient_id=bridge_ctx["patient_a"], filename=f"{token}.pdf")
    await _seed_medication(bridge_ctx, bridge_ctx["patient_a"], f"{token} Med")
    provider = HealthAssistantBridgeProvider()
    result = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="search",
        method="POST",
        request=_request({"q": token, "types": "medication"}),
    )
    assert {h["type"] for h in result["results"]} == {"medication"}


@pytest.mark.asyncio
async def test_clinical_read_only_omits_documents(bridge_ctx):
    token = f"clinic-{uuid.uuid4().hex[:8]}"
    await _seed(bridge_ctx, patient_id=bridge_ctx["patient_a"], filename=f"{token}.pdf")
    await _seed_medication(bridge_ctx, bridge_ctx["patient_a"], f"{token} Med")
    await _narrow(bridge_ctx, ["clinical:read"])
    provider = HealthAssistantBridgeProvider()
    result = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="search",
        method="POST",
        request=_request({"q": token}),
    )
    types = {h["type"] for h in result["results"]}
    assert "medication" in types
    assert "document" not in types


@pytest.mark.asyncio
async def test_document_read_only_403(bridge_ctx):
    from app.core.errors import AuthorizationError

    await _narrow(bridge_ctx, ["document:read"])
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(AuthorizationError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="search",
            method="POST",
            request=_request({"q": "anything"}),
        )
    assert exc.value.status_code == 403
