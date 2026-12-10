"""``/sync`` debug capture is counts-only, never a copy of the patient's data.

The bridge's debug sink used to dump the full request body (blood-pressure
values, glucose readings, free-text notes) into the log line and the
``integration_debug_logs`` table. W1's exit evaluation requires the body to be
excluded; this test feeds distinctive values/notes through the real handler
and asserts none of them reach the debug payload.
"""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock, MagicMock

from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)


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
