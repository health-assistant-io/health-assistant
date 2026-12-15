"""Plan 89-4a: SSE and multipart parity for the chat aliases.

``/stream``, the branching turns and ``/transcribe`` cannot survive a redirect,
so the canonical ``/chat`` path and the deprecated ``/ai-assistance`` alias are
duplicate routes sharing the same handler. This suite asserts identical
content, status and event vocabulary, plus the exact deprecation headers on
the alias (including a streaming response, which an injected-response
dependency cannot reach).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from app.api.v1.deprecations import DEPRECATION_HEADER, SUNSET_HEADER
from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_tenant, create_user

CANONICAL = "/api/v1/chat"
ALIAS = "/api/v1/ai-assistance"


def _assert_alias_headers(response) -> None:
    assert response.headers["Deprecation"] == DEPRECATION_HEADER
    assert response.headers["Sunset"] == SUNSET_HEADER


def _assert_no_alias_headers(response) -> None:
    assert "Deprecation" not in response.headers
    assert "Sunset" not in response.headers


async def _headers() -> dict[str, str]:
    tenant_id = await create_tenant()
    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    return await auth_headers(user)


async def _fake_assist(**kwargs):
    async def _frames():
        yield 'data: {"event": "session", "session_id": "00000000-0000-0000-0000-000000000001"}\n\n'
        yield 'data: {"event": "delta", "text": "hi"}\n\n'
        yield 'data: {"event": "flow_finished"}\n\n'

    return _frames()


def _fake_service() -> MagicMock:
    service = MagicMock()
    service.assist = _fake_assist
    return service


async def test_stream_event_vocabulary_and_headers_match(async_client):
    headers = await _headers()
    body = {"task_type": "chat", "user_input": "hi", "context": {}}
    with patch(
        "app.api.v1.endpoints.ai_assistance.AIAssistanceService",
        return_value=_fake_service(),
    ):
        canonical = await async_client.post(f"{CANONICAL}/stream", headers=headers, json=body)
        alias = await async_client.post(f"{ALIAS}/stream", headers=headers, json=body)

    assert canonical.status_code == alias.status_code == 200
    assert canonical.headers["content-type"].startswith("text/event-stream")
    assert alias.headers["content-type"].startswith("text/event-stream")
    assert canonical.text == alias.text
    assert '"event": "session"' in canonical.text
    assert '"event": "delta"' in canonical.text
    assert '"event": "flow_finished"' in canonical.text
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


async def test_branching_streams_share_the_handler_and_headers(async_client):
    headers = await _headers()
    message_id = "00000000-0000-0000-0000-000000000002"
    with patch(
        "app.api.v1.endpoints.ai_assistance.AIAssistanceService",
        return_value=_fake_service(),
    ):
        canonical = await async_client.post(
            f"{CANONICAL}/messages/{message_id}/regenerate", headers=headers, json={}
        )
        alias = await async_client.post(
            f"{ALIAS}/messages/{message_id}/regenerate", headers=headers, json={}
        )

    # Both paths reach the same pre-stream guards; the shared handler answers
    # the same status/body and the alias alone carries the headers.
    assert canonical.status_code == alias.status_code
    assert canonical.text == alias.text
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


async def test_transcribe_multipart_parity(async_client):
    headers = await _headers()
    service = MagicMock()
    service.ai_provider_service.get_stt_target = AsyncMock(return_value=object())
    files = {"file": ("recording.webm", b"fake-audio-bytes", "audio/webm")}
    with (
        patch(
            "app.api.v1.endpoints.ai_assistance.AIAssistanceService",
            return_value=service,
        ),
        patch(
            "app.api.v1.endpoints.ai_assistance.transcribe_audio",
            new=AsyncMock(return_value="hello"),
        ),
    ):
        canonical = await async_client.post(
            f"{CANONICAL}/transcribe", headers=headers, files=files
        )
        alias = await async_client.post(f"{ALIAS}/transcribe", headers=headers, files=files)

    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json() == {"text": "hello", "success": True}
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)
