"""``/sync`` debug/error capture is machine-only, never a copy of the data.

The bridge used to dump the full request body (blood-pressure values, glucose
readings, free-text notes) into the log line and the debug sink, and to persist
raw ``str(exc)`` — SQL statement plus bound parameters — on the failure path.
These tests prove both the success and the forced-failure path carry only
counts/codes and the exception class.
"""

from __future__ import annotations

import json
import logging
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    ClientRecord,
    HealthAssistantBridgeProvider,
    SyncPayload,
)
from app.models.fhir.patient import Patient
from app.models.tenant_model import TenantModel
from app.models.user_integration import IntegrationSyncLog, UserIntegration
from app.models.user_model import UserModel


async def test_sync_debug_payload_is_counts_only():
    provider = HealthAssistantBridgeProvider()
    captured: list[tuple[str, dict]] = []

    async def _capture(integration, title, payload, level="info"):
        captured.append((title, payload))

    provider.log_debug_payload = _capture
    provider._process_and_save_sync_data = AsyncMock(return_value=2)

    integration = MagicMock()
    integration.tenant_id = uuid.uuid4()
    integration.patient_id = uuid.uuid4()
    integration.is_debug_enabled = True

    request = AsyncMock()
    request.json = AsyncMock(
        return_value={
            "client_version": "2.1.0",
            "source_system": "health-connect",
            "records": [
                {
                    "type": "quantitative",
                    "name": "UNIQUE_NAME_BP",
                    "value": 187.654321,
                    "unit": "UNIQUE_UNIT",
                    "timestamp": "2026-12-10T09:00:00+00:00",
                    "external_id": "UNIQUE_EXTERNAL_ID",
                },
                {
                    "type": "categorical",
                    "name": "UNIQUE_NAME_STATE",
                    "value_string": "UNIQUE_STATE_VALUE",
                    "value_codeable_concept": {"text": "UNIQUE_CODE_TEXT"},
                },
            ],
            "examinations": [
                {
                    "id": "UNIQUE_EXAM_ID",
                    "notes": "UNIQUE_NOTE_EXAM",
                    "patient_notes": "UNIQUE_PATIENT_NOTE",
                    "records": [
                        {
                            "type": "quantitative",
                            "name": "UNIQUE_NAME_NESTED",
                            "value": 42.123456,
                        }
                    ],
                }
            ],
        }
    )

    result = await provider._api_sync(integration, request)

    assert result["success"] is True
    assert captured, "the debug toggle must still produce a capture when enabled"
    title, summary = captured[0]
    assert title.startswith("Sync Outcome")
    assert summary["records"] == 3
    assert summary["examinations"] == 1
    assert summary["record_types"] == {"quantitative": 2, "categorical": 1}
    assert summary["inserted"] == 2

    dumped = json.dumps(captured)
    for secret in (
        "UNIQUE_NAME_BP",
        "UNIQUE_NAME_STATE",
        "UNIQUE_NAME_NESTED",
        "UNIQUE_UNIT",
        "UNIQUE_STATE_VALUE",
        "UNIQUE_CODE_TEXT",
        "UNIQUE_NOTE_EXAM",
        "UNIQUE_PATIENT_NOTE",
        "UNIQUE_EXAM_ID",
        "UNIQUE_EXTERNAL_ID",
        "187.654321",
        "42.123456",
    ):
        assert secret not in dumped, f"debug capture leaked {secret!r}"


@pytest.fixture
async def bridge_integration():
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(
            TenantModel(
                id=tenant_id,
                name="Sync Redaction",
                slug=f"sync-red-{tenant_id.hex[:8]}",
            )
        )
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"sync-red-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name={"family": "Sync", "given": ["Redaction"]},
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
                is_debug_enabled=True,
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return integration


async def test_sync_failure_sinks_are_machine_only(
    bridge_integration, monkeypatch, caplog
):
    """A forced ingest failure must not leak SQL/params to any error sink."""
    provider = HealthAssistantBridgeProvider()
    captured: list[dict] = []

    async def _capture(integration, title, payload, level="info"):
        captured.append(payload)

    provider.log_debug_payload = _capture

    async def _boom(*args, **kwargs):
        raise RuntimeError(
            "UNIQUE_SYNC_ERROR value=187.654321 note=UNIQUE_ERROR_NOTE patient=UNIQUE_PATIENT"
        )

    from app.services.integration import integration_ingest

    monkeypatch.setattr(integration_ingest, "ingest_observations", _boom)

    sync_payload = SyncPayload(
        client_version="2.1.0",
        source_system="health-connect",
        records=[
            ClientRecord(
                type="quantitative",
                name="UNIQUE_ERROR_NAME",
                value=187.654321,
                unit="UNIQUE_ERROR_UNIT",
                timestamp="2026-12-10T09:00:00+00:00",
            )
        ],
    )

    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError):
        await provider._process_and_save_sync_data(
            bridge_integration,
            sync_payload,
            provider.create_observation_builder(bridge_integration),
        )

    assert captured, "the debug toggle must still capture a failed sync"
    debug_dump = json.dumps(captured)
    for secret in (
        "UNIQUE_SYNC_ERROR",
        "UNIQUE_ERROR_NOTE",
        "UNIQUE_ERROR_NAME",
        "UNIQUE_ERROR_UNIT",
        "UNIQUE_PATIENT",
        "187.654321",
    ):
        assert secret not in caplog.text, f"server log leaked {secret!r}"
        assert secret not in debug_dump, f"debug sink leaked {secret!r}"

    async with AsyncSessionLocal() as db:
        sync_log = (
            await db.execute(
                select(IntegrationSyncLog)
                .where(IntegrationSyncLog.integration_id == bridge_integration.id)
                .order_by(IntegrationSyncLog.started_at.desc())
            )
        ).scalars().first()

    assert sync_log is not None and sync_log.status == "failed"
    assert "RuntimeError" in sync_log.error_message
    assert "io" in sync_log.error_message
    for secret in ("UNIQUE_SYNC_ERROR", "UNIQUE_ERROR_NOTE", "187.654321"):
        assert secret not in sync_log.error_message
