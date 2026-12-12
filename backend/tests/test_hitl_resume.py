"""
Tests for the HITL resume continuation feature (Tier 1).

Covers:
  * Pure unit tests for the resolution-summary helpers
    (`_hitl_resolution_summary`, `_hitl_resolved_brief`).
  * Endpoint guard behavior for POST /ai-assistance/sessions/{id}/resume
    using a mocked AIAssistanceService so no LLM/DB plumbing is required.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.ai.assistance.service import (
    _hitl_resolution_summary,
    _hitl_resolved_brief,
)
from app.core.security import get_current_user
from app.main import app
from app.models.enums import HitlTaskStatus
from app.schemas.user import TokenData


def _token():
    return TokenData(
        user_id=uuid4(),
        sub="test@example.com",
        role="USER",
        tenant_id=uuid4(),
    )


# ---------------------------------------------------------------------------
# Pure helper unit tests
# ---------------------------------------------------------------------------


def test_resolution_summary_confirmed_and_dismissed():
    tasks = [
        {
            "task_type": "create_clinical_event",
            "title": "Pregnancy",
            "proposal_id": "aaa11111bbbb",
            "status": HitlTaskStatus.CONFIRMED,
            "resolved": {
                "final_payload": {"title": "Pregnancy", "type_slug": "pregnancy"},
                "result": {"event_id": "evt-123"},
            },
        },
        {
            "task_type": "add_medication",
            "title": "Metformin",
            "proposal_id": "bbb22222cccc",
            "status": HitlTaskStatus.DISMISSED,
            "resolved": {"at": "2026-06-20T12:00:00Z"},
        },
    ]
    out = _hitl_resolution_summary(tasks)
    assert "[HITL RESOLUTION FEEDBACK]" in out
    assert "1 confirmed, 1 dismissed" in out
    assert "create_clinical_event" in out
    assert "Pregnancy" in out
    assert "CONFIRMED" in out
    assert '"event_id": "evt-123"' in out
    assert "DISMISSED by the user" in out
    # Guidance should always be present.
    assert "Continue the conversation" in out


def test_resolution_summary_includes_failed_count():
    tasks = [
        {
            "task_type": "add_biomarker_to_examination",
            "title": "Glucose",
            "proposal_id": "ccc33333",
            "status": HitlTaskStatus.FAILED,
            "resolved": {"error": "validation refused"},
        },
    ]
    out = _hitl_resolution_summary(tasks)
    assert "1 failed" in out
    assert "FAILED (validation refused)" in out


def test_resolution_summary_trims_large_payload():
    """Only short identifying keys should be surfaced; arbitrary payload
    fields must NOT leak into the LLM context."""
    tasks = [
        {
            "task_type": "create_biomarker_definition",
            "title": "HbA1c",
            "proposal_id": "ddd44444",
            "status": HitlTaskStatus.CONFIRMED,
            "resolved": {
                "final_payload": {
                    "name": "HbA1c",
                    "slug": "hba1c",
                    "info": "x" * 5000,  # large field that should NOT leak
                    "secret_field": "should-not-leak",
                },
                "result": {"biomarker_id": "bio-9"},
            },
        },
    ]
    out = _hitl_resolution_summary(tasks)
    assert '"name": "HbA1c"' in out
    assert '"slug": "hba1c"' in out
    assert '"biomarker_id": "bio-9"' in out
    assert "should-not-leak" not in out
    assert "xxxxx" not in out


def test_resolved_brief_skips_pending():
    tasks = [
        {
            "task_type": "x",
            "title": "Pending One",
            "status": HitlTaskStatus.PROPOSED,
            "resolved": None,
        },
        {
            "task_type": "create_clinical_event",
            "title": "Done",
            "status": HitlTaskStatus.CONFIRMED,
            "resolved": {"result": {"id": "abc-1234567890"}},
        },
        {
            "task_type": "add_medication",
            "title": "Nope",
            "status": HitlTaskStatus.DISMISSED,
            "resolved": {},
        },
    ]
    brief = _hitl_resolved_brief(tasks)
    assert brief is not None
    assert "Pending One" not in brief
    assert "Done" in brief
    assert "confirmed" in brief
    assert "(id=abc-1234)" in brief  # trimmed to 8 chars
    assert "dismissed" in brief


def test_resolved_brief_returns_none_when_nothing_resolved():
    tasks = [{"task_type": "x", "title": "y", "status": HitlTaskStatus.PROPOSED, "resolved": None}]
    assert _hitl_resolved_brief(tasks) is None
    assert _hitl_resolved_brief([]) is None


def test_resolution_summary_accepts_plain_string_payloads():
    """Backward-compat: tasks loaded from JSONB carry plain strings, not enum
    instances. The helpers must accept both interchangeably."""
    tasks = [
        {
            "task_type": "create_clinical_event",
            "title": "Plain",
            "proposal_id": "eee55555",
            "status": "confirmed",  # plain string, as stored in JSONB
            "resolved": {"result": {"id": "xyz-9876543210"}},
        },
    ]
    out = _hitl_resolution_summary(tasks)
    assert "1 confirmed" in out
    # Summary surfaces full result JSON (the brief is what trims ids to 8 chars).
    assert '"id": "xyz-9876543210"' in out
    assert _hitl_resolved_brief(tasks) is not None


def test_terminal_set_helper():
    """HitlTaskStatus.terminal() returns the statuses that are 'finished'."""
    terminal = HitlTaskStatus.terminal()
    assert HitlTaskStatus.CONFIRMED in terminal
    assert HitlTaskStatus.DISMISSED in terminal
    assert HitlTaskStatus.FAILED in terminal
    assert HitlTaskStatus.PROPOSED not in terminal


def test_resolution_summary_partial_resume_marks_unanswered():
    """When the user clicks Continue with some items still proposed, the
    summary must clearly mark them as 'NOT YET ANSWERED' and provide
    different LLM guidance (don't auto-repropose skipped items)."""
    tasks = [
        {
            "task_type": "create_clinical_event",
            "title": "Pregnancy",
            "proposal_id": "aaa11111",
            "status": HitlTaskStatus.CONFIRMED,
            "resolved": {"result": {"event_id": "evt-1"}},
        },
        {
            "task_type": "add_medication",
            "title": "Metformin",
            "proposal_id": "bbb22222",
            "status": HitlTaskStatus.PROPOSED,
            "resolved": None,
        },
    ]
    out = _hitl_resolution_summary(tasks)
    # Header includes the unanswered count.
    assert "1 left unanswered" in out
    # Unanswered item is clearly labeled.
    assert "NOT YET ANSWERED" in out
    # Guidance for partial resume tells the LLM not to repropose.
    assert "do NOT re-propose them automatically" in out


def test_resolution_summary_all_answered_uses_standard_guidance():
    """When all items are terminal, the standard guidance is used (no mention
    of 'unanswered')."""
    tasks = [
        {
            "task_type": "create_clinical_event",
            "title": "Done",
            "proposal_id": "aaa11111",
            "status": HitlTaskStatus.CONFIRMED,
            "resolved": {},
        },
    ]
    out = _hitl_resolution_summary(tasks)
    assert "unanswered" not in out.lower()
    assert "do NOT re-propose the same actions" in out


# ---------------------------------------------------------------------------
# Resume endpoint guard tests (mocked service)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _override_user():
    """Bypass real auth for every test in this module."""
    token = _token()
    app.dependency_overrides[get_current_user] = lambda: token
    yield
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(autouse=True)
def turn_redis(monkeypatch):
    """Hermetic turn lock for the resume endpoint tests.

    The endpoint takes the shared per-session turn lock; on the real
    client, a connection pooled by an earlier test (fresh event loop per
    test) makes acquire/release fail unpredictably mid-suite. The
    FakeRedis pattern from tests/test_turn_lock.py keeps these tests
    deterministic."""
    from app.ai.assistance import turns as turns_mod
    from tests.test_turn_lock import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(turns_mod, "redis_client", fake)
    return fake


@pytest.mark.asyncio
async def test_resume_endpoint_streams_content(async_client):
    """The service yields family-vocabulary SSE frames; the endpoint passes
    them through verbatim.

    NOTE: `resume_after_hitl` is an async generator function (uses `yield`),
    so calling it returns the async generator directly — the endpoint must
    NOT `await` it. We mock it as a plain function returning the generator
    (NOT an AsyncMock) so the test exercises the real call shape and would
    catch an `await` regression.
    """

    async def _fake_resume(*args, **kwargs):
        yield 'data: {"event": "delta", "text": "Hello "}\n\n'
        yield (
            'data: {"event": "tool_call", "id": "get_system_time", '
            '"name": "get_system_time", "status": "running"}\n\n'
        )
        yield 'data: {"event": "delta", "text": "world"}\n\n'

    with (
        patch("app.api.v1.endpoints.ai_assistance.AIAssistanceService") as mock_cls,
        patch(
            "app.services.chat.chat_session_service.ChatSessionService.get_owned_session",
            new=AsyncMock(return_value=MagicMock()),
        ),
    ):
        mock_instance = MagicMock()
        # Plain lambda (not AsyncMock) — mirrors the real async-generator
        # function: `service.resume_after_hitl(...)` returns the gen directly.
        mock_instance.resume_after_hitl = lambda **kw: _fake_resume(**kw)
        mock_cls.return_value = mock_instance

        session_id = uuid4()
        resp = await async_client.post(
            f"/api/v1/ai-assistance/sessions/{session_id}/resume",
            json={},
        )
        assert resp.status_code == 200
        body = resp.text
        assert 'data: {"event": "delta", "text": "Hello "}' in body
        assert 'data: {"event": "delta", "text": "world"}' in body
        assert '"tool_call"' in body
        assert '"event"' in body


@pytest.mark.asyncio
async def test_resume_endpoint_proceeds_with_pending_tasks(async_client):
    """Pending (unanswered) tasks must NOT block the resume — the user may
    have clicked 'Continue' to proceed with partial answers. The endpoint
    should stream normally; the summary handles pending items."""

    async def _fake_resume(*args, **kwargs):
        yield 'data: {"event": "delta", "text": "Acknowledged your partial review."}\n\n'
        yield 'data: {"event": "flow_finished"}\n\n'

    with (
        patch("app.api.v1.endpoints.ai_assistance.AIAssistanceService") as mock_cls,
        patch(
            "app.services.chat.chat_session_service.ChatSessionService.get_owned_session",
            new=AsyncMock(return_value=MagicMock()),
        ),
    ):
        mock_instance = MagicMock()
        mock_instance.resume_after_hitl = lambda **kw: _fake_resume(**kw)
        mock_cls.return_value = mock_instance

        session_id = uuid4()
        resp = await async_client.post(
            f"/api/v1/ai-assistance/sessions/{session_id}/resume",
            json={},
        )
        assert resp.status_code == 200
        assert "Acknowledged your partial review" in resp.text
        # No failure frame should be emitted.
        assert "flow_failed" not in resp.text


@pytest.mark.asyncio
async def test_resume_endpoint_passes_message_id_selector(async_client):
    """When `message_id` is supplied in the body, the endpoint must forward
    it to the service so the server picks the right task cluster."""

    captured = {}

    async def _fake_resume(*args, **kwargs):
        captured.update(kwargs)
        if False:  # pragma: no cover
            yield ""

    with (
        patch("app.api.v1.endpoints.ai_assistance.AIAssistanceService") as mock_cls,
        patch(
            "app.services.chat.chat_session_service.ChatSessionService.get_owned_session",
            new=AsyncMock(return_value=MagicMock()),
        ),
    ):
        mock_instance = MagicMock()
        mock_instance.resume_after_hitl = lambda **kw: _fake_resume(**kw)
        mock_cls.return_value = mock_instance

        session_id = uuid4()
        msg_id = uuid4()
        resp = await async_client.post(
            f"/api/v1/ai-assistance/sessions/{session_id}/resume",
            json={"message_id": str(msg_id)},
        )
        assert resp.status_code == 200
        assert captured.get("message_id") == msg_id
        assert captured.get("session_id") == session_id


# ---------------------------------------------------------------------------
# /resolve audit-note differentiation (ask_user vs propose_*)
# ---------------------------------------------------------------------------


def _transient_proposal(task_type: str, title: str, proposed_payload: dict):
    """A real Proposal object with its kind relationship, never persisted."""
    from app.extensions.proposal_kinds import get_kind, proposal_kind_id
    from app.models.enums import ProposalSource, ProposalStatus
    from app.models.proposal import Proposal, ProposalKind

    kind = get_kind(task_type)
    assert kind is not None
    row = Proposal(
        tenant_id=uuid4(),
        source=ProposalSource.CHAT,
        source_ref=uuid4(),
        ordinal=0,
        kind_id=proposal_kind_id(kind.id),
        status=ProposalStatus.PROPOSED,
        payload={
            "title": title,
            "context": {},
            "proposed_payload": proposed_payload,
        },
        payload_schema_version=1,
        resolution_trace={},
    )
    row.kind = ProposalKind(
        id=proposal_kind_id(kind.id),
        code=kind.id,
        tier=kind.tier,
        schema_ref=kind.schema_ref,
        resolver=kind.resolver,
        card_variant=kind.card_variant,
    )
    return row


@pytest.mark.asyncio
async def test_resolve_audit_note_ask_user_says_answered_not_saved(async_client):
    """The resolve path appends an audit note; ask_user says "answered" (no
    write happened)."""
    from app.api.v1.endpoints import ai_assistance as ep
    from app.services.proposals import hitl_resolver

    captured_messages: list = []
    row = _transient_proposal(
        "ask_user", "Select biomarker to add to examination", {"questions": []}
    )

    async def _get_chat_proposal(*args, **kwargs):
        return row, MagicMock()

    with (
        patch.object(hitl_resolver.proposal_service, "get_chat_proposal", _get_chat_proposal),
        patch.object(ep, "ChatSessionService") as mock_cls,
    ):
        inst = mock_cls.return_value
        inst.db = MagicMock(commit=AsyncMock(), refresh=AsyncMock())
        inst.save_message = AsyncMock(side_effect=lambda **kw: captured_messages.append(kw))

        session_id = uuid4()
        resp = await async_client.post(
            f"/api/v1/ai-assistance/sessions/{session_id}/tasks/{uuid4()}/resolve",
            json={"status": "confirmed", "final_payload": {"answers": {"q": "x"}}},
        )

    assert resp.status_code == 200, resp.text
    assert len(captured_messages) == 1
    text = captured_messages[0]["content"]["text"]
    assert "answered" in text.lower()
    assert "saved" not in text.lower(), (
        "ask_user audit note must not say 'saved' — nothing was written; the "
        "word 'saved' previously misled the LLM into thinking the card title "
        f"was the saved item. Got: {text!r}"
    )
    assert "Select biomarker to add to examination" in text


@pytest.mark.asyncio
async def test_resolve_audit_note_propose_says_saved(async_client):
    """For propose_* cards (write actions) the audit note keeps the
    "Confirmed and saved" wording — the UI already committed the write."""
    from app.api.v1.endpoints import ai_assistance as ep
    from app.services.proposals import hitl_resolver

    captured_messages: list = []
    row = _transient_proposal(
        "create_event", "Create Clinical Event: Pregnancy", {"title": "Pregnancy"}
    )

    async def _get_chat_proposal(*args, **kwargs):
        return row, MagicMock()

    with (
        patch.object(hitl_resolver.proposal_service, "get_chat_proposal", _get_chat_proposal),
        patch.object(ep, "ChatSessionService") as mock_cls,
    ):
        inst = mock_cls.return_value
        inst.db = MagicMock(commit=AsyncMock(), refresh=AsyncMock())
        inst.save_message = AsyncMock(side_effect=lambda **kw: captured_messages.append(kw))

        session_id = uuid4()
        resp = await async_client.post(
            f"/api/v1/ai-assistance/sessions/{session_id}/tasks/{uuid4()}/resolve",
            json={"status": "confirmed", "final_payload": {"title": "Pregnancy"}},
        )

    assert resp.status_code == 200, resp.text
    assert len(captured_messages) == 1
    text = captured_messages[0]["content"]["text"]
    assert "Confirmed and saved" in text
    assert "Pregnancy" in text


# ---------------------------------------------------------------------------
# Internal-message hiding (GET /messages must not surface HITL feedback)
# ---------------------------------------------------------------------------


def test_is_internal_message_flags_hitl_feedback():
    """The [HITL RESOLUTION FEEDBACK] user message persisted by the resume
    continuation must be hidden from the UI. Recognized both by the explicit
    ``kind`` tag (new rows) and the text prefix (rows saved before the tag)."""
    from app.services.chat.chat_session_service import is_internal_message

    # New rows: explicit kind tag.
    assert (
        is_internal_message({"text": "[HITL RESOLUTION FEEDBACK] ...", "kind": "hitl_feedback"})
        is True
    )
    # Legacy rows: text prefix only (no kind tag).
    assert is_internal_message({"text": "[HITL RESOLUTION FEEDBACK] legacy"}) is True
    # Normal user message — not internal.
    assert is_internal_message({"text": "What is my latest HbA1c?"}) is False
    # Normal assistant message — not internal.
    assert is_internal_message({"text": "Your last HbA1c was 6.4%."}) is False
    # Unrelated kind — not internal.
    assert is_internal_message({"text": "hi", "kind": "note"}) is False
    # Non-dict content — not internal (defensive).
    assert is_internal_message(None) is False


@pytest.mark.asyncio
async def test_get_session_messages_hides_hitl_feedback(async_client):
    """The GET /messages endpoint must filter out the LLM-internal HITL
    feedback message so it never renders as a chat bubble on reload."""
    from app.api.v1.endpoints import ai_assistance as ep

    def _msg(text):
        m = MagicMock()
        m.id = uuid4()
        m.role = "user"
        m.content = {"text": text}
        m.tool_calls = None
        m.citations = None
        m.tasks = None
        m.created_at = "2026-01-01T00:00:00Z"
        m.metadata_json = None
        m.parent_id = None
        m.variant_index = 1
        m.variant_count = 1
        m.sibling_ids = [m.id]
        return m

    visible = [_msg("user question"), _msg("assistant answer")]
    internal = _msg("[HITL RESOLUTION FEEDBACK] ...")
    internal.content = {
        "text": "[HITL RESOLUTION FEEDBACK] ...",
        "kind": "hitl_feedback",
    }

    with patch.object(ep, "ChatSessionService") as mock_cls:
        inst = mock_cls.return_value
        inst.get_active_path_decorated = AsyncMock(return_value=[visible[0], internal, visible[1]])

        session_id = uuid4()
        resp = await async_client.get(f"/api/v1/ai-assistance/sessions/{session_id}/messages")

    assert resp.status_code == 200
    msgs = resp.json()
    assert len(msgs) == 2
    assert "[HITL RESOLUTION FEEDBACK]" not in resp.text
