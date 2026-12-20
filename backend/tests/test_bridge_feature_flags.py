"""W3.0.11 — the new bridge surfaces are kill-switched.

Off means the route answers 404 ``feature_disabled``; it never silently
serves. The pre-existing document reads and examination read/create/delete
remain live, so a flag rollback does not remove working app surfaces.
"""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.extensions.sdk import BridgeError
from app.models.examination_model import ExaminationModel
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel


@pytest_asyncio.fixture
async def bridge_ctx():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Flags", slug=f"flags-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"flags-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Flag", "given": ["P"]},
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
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
            )
        )
        db.add(
            ExaminationModel(
                tenant_id=tenant_id,
                patient_id=patient_id,
                examination_date=None,
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return {"integration": integration, "patient_id": patient_id}


def _get_request(query: dict | None = None):
    req = MagicMock()
    req.query_params = query or {}
    return req


def _post_request(payload: dict):
    req = AsyncMock()
    req.json = AsyncMock(return_value=payload)
    req.query_params = {}
    return req


@pytest.mark.asyncio
async def test_defaults_are_off():
    assert settings.BRIDGE_EXAM_UPDATE_ENABLED is False
    assert settings.BRIDGE_DOCUMENT_WRITES_ENABLED is False
    assert settings.BRIDGE_SEARCH_ENABLED is False
    assert settings.BRIDGE_TIMELINE_ENABLED is False
    assert settings.BRIDGE_GRANTS_ENABLED is False
    assert settings.BRIDGE_SUMMARY_ENABLED is False
    assert settings.BRIDGE_SHARE_ENABLED is False
    assert settings.BRIDGE_CATALOG_ENABLED is False
    assert settings.BRIDGE_CGM_ANALYTICS_ENABLED is False


@pytest.mark.asyncio
async def test_missing_flag_attribute_is_off(bridge_ctx, monkeypatch):
    """A renamed/removed setting must disable the surface, never open it."""
    monkeypatch.delattr(settings, "BRIDGE_SEARCH_ENABLED", raising=False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="search",
            method="POST",
            request=_post_request({"q": "abc"}),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_search_flag_off_404(bridge_ctx, monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_SEARCH_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="search",
            method="POST",
            request=_post_request({"q": "abc"}),
        )
    assert exc.value.status_code == 404
    assert exc.value.code == "feature_disabled"


@pytest.mark.asyncio
async def test_document_writes_flag_off_404s_both_routes(bridge_ctx, monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_DOCUMENT_WRITES_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="documents",
            method="POST",
            request=_post_request({"filename": "x.pdf", "data": "eA=="}),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path=f"documents/{uuid.uuid4()}",
            method="PATCH",
            request=_post_request({"extracted_text": "x"}),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_exam_update_flag_off_404(bridge_ctx, monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_EXAM_UPDATE_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path=f"examinations/{uuid.uuid4()}",
            method="PUT",
            request=_post_request({"notes": "x"}),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_timeline_flag_off_404(bridge_ctx, monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_TIMELINE_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="timeline",
            method="POST",
            request=_post_request({}),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_grants_flag_off_404s_both_routes(bridge_ctx, monkeypatch):
    monkeypatch.setattr(settings, "BRIDGE_GRANTS_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="grants",
            method="GET",
            request=_get_request(),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path=f"grants/{uuid.uuid4()}",
            method="DELETE",
            request=_get_request(),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_existing_reads_stay_live_when_flags_off(bridge_ctx, monkeypatch):
    """Flags gate only the new surfaces, not the shipped document/exam reads."""
    monkeypatch.setattr(settings, "BRIDGE_EXAM_UPDATE_ENABLED", False)
    monkeypatch.setattr(settings, "BRIDGE_DOCUMENT_WRITES_ENABLED", False)
    monkeypatch.setattr(settings, "BRIDGE_SEARCH_ENABLED", False)
    monkeypatch.setattr(settings, "BRIDGE_TIMELINE_ENABLED", False)
    monkeypatch.setattr(settings, "BRIDGE_GRANTS_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    documents = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="documents",
        method="GET",
        request=_get_request(),
    )
    examinations = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="examinations",
        method="GET",
        request=_get_request(),
    )
    assert "data" in documents
    assert "data" in examinations
