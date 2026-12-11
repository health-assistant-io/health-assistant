"""W3.0.12 — search queries and document names never reach a log line.

The bridge debug sink may record the route and shape, but not the query
string, filename, or extracted snippet. This is the log-side companion to
BRG-014 (no PHI in payload logs).
"""

import base64
import logging
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.models.document_model import DocumentModel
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
        db.add(TenantModel(id=tenant_id, name="Redact", slug=f"red-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"red-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Redact", "given": ["P"]},
                gender="UNKNOWN",
            )
        )
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider="health_assistant_bridge",
                status="ACTIVE",
                is_debug_enabled=True,
                user_config={},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return {
        "integration": integration,
        "tenant_id": tenant_id,
        "owner_id": user_id,
        "patient_id": patient_id,
    }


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
async def test_filename_and_query_are_not_logged(bridge_ctx, caplog):
    caplog.set_level(logging.DEBUG)
    marker = uuid.uuid4().hex
    filename = f"zebra-{marker}.pdf"
    provider = HealthAssistantBridgeProvider()

    upload = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="documents",
        method="POST",
        request=_post_request(
            {
                "filename": filename,
                "content_type": "application/pdf",
                "data": base64.b64encode(b"%PDF-1.4 redaction").decode(),
                "include_in_extraction": False,
            }
        ),
    )

    query = f"zebra{marker}"
    async with AsyncSessionLocal() as db:
        db.add(
            DocumentModel(
                tenant_id=bridge_ctx["tenant_id"],
                patient_id=bridge_ctx["patient_id"],
                owner_id=bridge_ctx["owner_id"],
                filename=filename,
                file_path="/tmp/doc.pdf",
                extracted_text=f"the {query} snippet is inside",
            )
        )
        await db.execute(
            update(DocumentModel)
            .where(DocumentModel.id == uuid.UUID(upload["id"]))
            .values(extracted_text=f"the {query} snippet is inside")
        )
        await db.commit()

    result = await provider.handle_api_request(
        integration=bridge_ctx["integration"],
        path="search",
        method="GET",
        request=_get_request({"q": query}),
    )
    assert any(h["type"] == "document" for h in result["results"])

    assert marker not in caplog.text
    assert filename not in caplog.text
    assert query not in caplog.text
