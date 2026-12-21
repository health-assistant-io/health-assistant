"""W3.0.12 — search queries and document names never reach a log line.

The bridge debug sink may record the route and shape, but not the query
string, filename, or extracted snippet. This is the log-side companion to
BRG-014 (no PHI in payload logs).
"""

import base64
import datetime
import hashlib
import hmac
import json
import logging
import os
import pathlib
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

SECRET = "redaction-test-secret-1234567890"


@pytest.fixture(autouse=True)
def _enable_new_surfaces(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_DOCUMENT_WRITES_ENABLED", True)
    monkeypatch.setattr(settings, "BRIDGE_SEARCH_ENABLED", True)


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
                user_config={"api_secret": SECRET},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    from tests._catalog_testing import grant_official_consent

    await grant_official_consent(
        tenant_id=tenant_id,
        user_id=user_id,
        extension_id="health-assistant-bridge",
    )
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
        method="POST",
        request=_post_request({"q": query}),
    )
    assert any(h["type"] == "document" for h in result["results"])

    assert marker not in caplog.text
    assert filename not in caplog.text
    assert query not in caplog.text


def _signed(secret: str, method: str, path: str, body: bytes = b"", ts: str | None = None):
    ts = ts or str(int(datetime.datetime.now(datetime.UTC).timestamp()))
    canonical = method.encode() + b"\n" + path.encode() + b"\n" + ts.encode() + b"\n" + body
    signature = hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
    return {"X-Api-Signature": signature, "X-Api-Timestamp": ts}


@pytest.mark.asyncio
async def test_http_search_body_query_is_not_in_access_or_file_log(
    async_client, bridge_ctx, caplog, monkeypatch
):
    """The route is reached through the HTTP app, and the query stays in the signed body.

    Uvicorn's access log records the request line; a GET query string would
    land in it. The POST body is not part of that line, and the request URL is
    byte-for-byte query-free.
    """
    marker = uuid.uuid4().hex
    token = f"httpquery{marker}"
    async with AsyncSessionLocal() as db:
        db.add(
            DocumentModel(
                tenant_id=bridge_ctx["tenant_id"],
                patient_id=bridge_ctx["patient_id"],
                owner_id=bridge_ctx["owner_id"],
                filename="http-search.pdf",
                file_path="/tmp/http-search.pdf",
                extracted_text=f"the {token} term is present",
            )
        )
        await db.commit()

    body = json.dumps({"q": token}).encode()
    headers = _signed(SECRET, "POST", "search", body)
    headers["Content-Type"] = "application/json"

    # The test app does not run extension discovery; resolve the real
    # provider and the test secret, then exercise the full proxy route.
    from app.api.v1.endpoints import integrations as integ

    monkeypatch.setattr(
        integ.integration_registry,
        "get_provider",
        lambda _domain: HealthAssistantBridgeProvider(),
    )
    monkeypatch.setattr(integ, "_resolve_secret_field", lambda *args, **kwargs: SECRET)

    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="uvicorn.access")
    file_offsets = [
        (path, os.path.getsize(path))
        for handler in logging.getLogger().handlers
        if (path := getattr(handler, "baseFilename", None)) and os.path.exists(path)
    ]

    response = await async_client.post(
        f"/api/v1/integrations/health_assistant_bridge/api/{bridge_ctx['integration'].id}/search",
        content=body,
        headers=headers,
    )

    assert response.status_code == 200, response.text
    assert any(hit["type"] == "document" for hit in response.json()["results"])
    assert response.request.url.query == b""
    assert token not in str(response.request.url)
    assert token not in caplog.text
    for path, offset in file_offsets:
        with pathlib.Path(path).open("r", errors="replace") as log_file:
            log_file.seek(offset)
            assert token not in log_file.read()
