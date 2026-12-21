"""Typed bridge error contract (plan bridge-r7 WS8, 2026-10-12).

`BridgeError(ValueError)` carries `status_code` + a stable `code`; the
integration API proxy maps it to
`HTTPException(status, detail={"code": ..., "message": ...})` while a bare
`ValueError` keeps the legacy plain-string 400. These tests exercise the
REAL proxy path (DB-backed, HMAC-signed — the
`test_bridge_ai_rate_limit.py` fixture pattern) so the wire shapes are
pinned end-to-end."""

import hashlib
import hmac
import time
import types
import uuid
from unittest.mock import MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import HTTPException

_last_ts = 0


def _next_ts() -> int:
    """Monotonic epoch timestamp — identical signed requests are replay-guarded."""
    global _last_ts
    _last_ts = max(int(time.time()), _last_ts + 1)
    return _last_ts


def _sign(secret: str, method: str, path: str, body: bytes, timestamp: int) -> str:
    parts = [method.upper().encode(), b"\n", path.encode(), b"\n"]
    parts.append(f"{timestamp}".encode() + b"\n")
    parts.append(body)
    return hmac.new(secret.encode(), b"".join(parts), hashlib.sha256).hexdigest()


def _signed_request(
    secret: str, method: str, path: str, body: bytes = b"", json_payload: dict | None = None
):
    ts = _next_ts()
    req = MagicMock()
    req.method = method
    req.headers = {
        "X-Api-Signature": _sign(secret, method, path, body, timestamp=ts),
        "X-Api-Timestamp": str(ts),
    }
    req.url = types.SimpleNamespace(query="")
    req.query_params = {}

    async def _body():
        return body

    req.body = _body
    if json_payload is not None:

        async def _json():
            return json_payload

        req.json = _json
    return req


@pytest.fixture
def ai_rate_redis(monkeypatch):
    """Hermetic AI-bucket store (the /ai/* paths enforce 30/5min)."""
    from app.core import rate_limit as rl_mod
    from tests.test_bridge_ai_rate_limit import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(rl_mod, "redis_client", fake)
    return fake


@pytest.fixture
def turn_redis(monkeypatch):
    """Hermetic turn lock (set/eval fake — see test_turn_lock)."""
    from app.ai.assistance import turns as turns_mod
    from tests.test_turn_lock import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(turns_mod, "redis_client", fake)
    return fake


@pytest_asyncio.fixture
async def typed_err_ctx():
    """Tenant + owner + PatientA/PatientB + an ACTIVE integration bound to A
    (carrying an api_secret) + one chat session per patient, A's holding a
    read-only (``ask_user``) PROPOSED HITL card — the double-resolve target."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    integration_id = uuid.uuid4()
    api_secret = f"typed-err-{uuid.uuid4().hex}"

    from app.core.database import AsyncSessionLocal
    from app.models.chat_model import ChatSession
    from app.models.fhir.patient import Patient
    from app.models.tenant_model import TenantModel
    from app.models.user_integration import UserIntegration
    from app.models.user_model import UserModel

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Typed err", slug=f"terr-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"terr-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_a,
                tenant_id=tenant_id,
                name={"family": "A", "given": ["Bound"]},
                gender="UNKNOWN",
            )
        )
        db.add(
            Patient(
                id=patient_b,
                tenant_id=tenant_id,
                name={"family": "B", "given": ["Other"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={"api_secret": api_secret},
            )
        )
        await db.flush()
        session_a = ChatSession(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            patient_id=patient_a,
            title="Typed errors target",
        )
        session_b = ChatSession(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            patient_id=patient_b,
            title="Foreign patient session",
        )
        db.add_all([session_a, session_b])
        await db.flush()
        await db.commit()
        from tests._catalog_testing import grant_official_consent

        await grant_official_consent(
            tenant_id=tenant_id,
            user_id=user_id,
            extension_id="health-assistant-bridge",
        )
        from app.services.chat.chat_session_service import ChatSessionService

        proposal_id = str(uuid.uuid4())
        await ChatSessionService(db).save_message(
            session_id=session_a.id,
            role="assistant",
            content={"text": "Any new symptoms since the last visit?"},
            tasks=[
                {
                    "schema_version": 1,
                    "proposal_id": proposal_id,
                    "task_type": "ask_user",
                    "title": "Any new symptoms?",
                    "status": "proposed",
                    "proposed_payload": {"question": "Any new symptoms since the last visit?"},
                    "context": {"patient_id": str(patient_a)},
                }
            ],
            citations=[],
        )
        return {
            "integration_id": integration_id,
            "api_secret": api_secret,
            "session_a": session_a.id,
            "session_b": session_b.id,
            "proposal_id": proposal_id,
        }


async def _proxy(
    db,
    ctx,
    path: str,
    method: str,
    payload: dict | None = None,
    body: bytes = b"",
    secret: str | None = None,
):
    from app.api.v1.endpoints import integrations as ep
    from app.extensions.builtin.health_assistant_bridge.provider import (
        HealthAssistantBridgeProvider,
    )

    if payload is not None:
        import json as _json

        body = _json.dumps(payload).encode()

    with patch.object(ep.integration_registry, "get_provider") as gp:
        gp.return_value = HealthAssistantBridgeProvider()
        req = _signed_request(
            secret if secret is not None else ctx["api_secret"],
            method,
            path,
            body=body,
            json_payload=payload,
        )
        return await ep.integration_api_proxy(
            domain="health_assistant_bridge",
            integration_id=str(ctx["integration_id"]),
            path=path,
            request=req,
            db=db,
        )


def _unsigned_request(method: str = "GET"):
    """The unsigned, pre-pairing ``GET /status`` liveness probe."""
    req = MagicMock()
    req.method = method
    req.headers = {}
    req.url = types.SimpleNamespace(query="")
    req.query_params = {}
    return req


async def _status_probe(db, ctx, *, secret: str | None = None):
    from app.api.v1.endpoints import integrations as ep
    from app.extensions.builtin.health_assistant_bridge.provider import (
        HealthAssistantBridgeProvider,
    )

    with patch.object(ep.integration_registry, "get_provider") as gp:
        gp.return_value = HealthAssistantBridgeProvider()
        req = _unsigned_request() if secret is None else _signed_request(secret, "GET", "status")
        return await ep.integration_api_proxy(
            domain="health_assistant_bridge",
            integration_id=str(ctx["integration_id"]),
            path="status",
            request=req,
            db=db,
        )


async def _delete_integration(ctx) -> None:
    from sqlalchemy import delete

    from app.core.database import AsyncSessionLocal
    from app.models.user_integration import UserIntegration

    async with AsyncSessionLocal() as db:
        await db.execute(delete(UserIntegration).where(UserIntegration.id == ctx["integration_id"]))
        await db.commit()


async def _set_integration_status(ctx, status: str) -> None:
    from sqlalchemy import select

    from app.core.database import AsyncSessionLocal
    from app.models.user_integration import UserIntegration

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(
                select(UserIntegration).where(UserIntegration.id == ctx["integration_id"])
            )
        ).scalar_one()
        integration.status = status
        await db.commit()


async def _fake_streaming_assist(self, **kwargs):
    async def gen():
        yield 'data: {"event":"delta","text":"Hi"}\n\n'
        yield 'data: {"event":"flow_finished"}\n\n'

    return gen()


class TestTypedErrorsThroughTheProxy:
    async def test_foreign_session_read_is_404_not_found(self, typed_err_ctx, ai_rate_redis):
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _proxy(db, ctx, f"ai/sessions/{ctx['session_b']}/messages", "GET")
        assert exc.value.status_code == 404
        assert exc.value.detail["code"] == "not_found"
        assert "not found" in exc.value.detail["message"].lower()

    async def test_blank_chat_message_is_400_validation(self, typed_err_ctx, ai_rate_redis):
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _proxy(db, ctx, "ai/chat", "POST", payload={"message": "   "})
        assert exc.value.status_code == 400
        assert exc.value.detail == {
            "code": "validation",
            "message": "message is required",
        }

    async def test_midflight_conflicting_stream_is_409_turn_conflict(
        self, typed_err_ctx, ai_rate_redis, turn_redis
    ):
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        with patch(
            "app.ai.assistance.service.AIAssistanceService.assist",
            new=_fake_streaming_assist,
        ):
            async with AsyncSessionLocal() as db:
                first = await _proxy(
                    db,
                    ctx,
                    "ai/chat/stream",
                    "POST",
                    payload={"message": "hold the lock", "session_id": str(ctx["session_a"])},
                )
                with pytest.raises(HTTPException) as exc:
                    await _proxy(
                        db,
                        ctx,
                        "ai/chat/stream",
                        "POST",
                        payload={"message": "conflicting", "session_id": str(ctx["session_a"])},
                    )
                assert exc.value.status_code == 409
                assert exc.value.detail["code"] == "turn_conflict"
                assert "already streaming" in exc.value.detail["message"].lower()
                first_frames = [frame async for frame in first.body_iterator]
        assert first_frames  # consuming the holder releases the lock

    async def test_conflicting_resolve_is_409_hitl_conflict(self, typed_err_ctx, ai_rate_redis):
        """A repeat of the recorded outcome is idempotent (200); a different
        decision on the terminal proposal is the typed 409 conflict."""
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            ok = await _proxy(
                db,
                ctx,
                f"ai/sessions/{ctx['session_a']}/tasks/{ctx['proposal_id']}/resolve",
                "POST",
                payload={"status": "dismissed"},
            )
            assert ok["success"] is True
            repeated = await _proxy(
                db,
                ctx,
                f"ai/sessions/{ctx['session_a']}/tasks/{ctx['proposal_id']}/resolve",
                "POST",
                payload={"status": "dismissed"},
            )
            assert repeated["task"]["status"] == "dismissed"
            with pytest.raises(HTTPException) as exc:
                await _proxy(
                    db,
                    ctx,
                    f"ai/sessions/{ctx['session_a']}/tasks/{ctx['proposal_id']}/resolve",
                    "POST",
                    payload={"status": "confirmed"},
                )
        assert exc.value.status_code == 409
        assert exc.value.detail["code"] == "hitl_conflict"

    async def test_bare_value_error_is_typed_without_raw_text(self, typed_err_ctx, ai_rate_redis):
        """F22: a bare ValueError still maps to the 400 ``validation`` class,
        but the detail is the stable typed envelope — the exception text
        (which may carry internal/provider detail) never reaches the client."""
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async def _boom(self, **kwargs):
            raise ValueError("internal detail: /srv/secret/path?token=abc")

        with patch(
            "app.extensions.builtin.health_assistant_bridge.provider"
            ".HealthAssistantBridgeProvider.handle_api_request",
            new=_boom,
        ):
            async with AsyncSessionLocal() as db:
                with pytest.raises(HTTPException) as exc:
                    await _proxy(db, ctx, "observations", "GET")
        assert exc.value.status_code == 400
        assert exc.value.detail == {"code": "validation", "message": "Invalid request."}
        assert "token=abc" not in str(exc.value.detail)

    async def test_untyped_500_is_typed_and_capped(self, typed_err_ctx, ai_rate_redis):
        """F22: an unexpected exception answers ``{code: io, message: …}`` and
        the raw text stays in the log, never in the machine response."""
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async def _boom(self, **kwargs):
            raise RuntimeError("db password=super-secret DSN")

        with patch(
            "app.extensions.builtin.health_assistant_bridge.provider"
            ".HealthAssistantBridgeProvider.handle_api_request",
            new=_boom,
        ):
            async with AsyncSessionLocal() as db:
                with pytest.raises(HTTPException) as exc:
                    await _proxy(db, ctx, "observations", "GET")
        assert exc.value.status_code == 500
        assert exc.value.detail == {
            "code": "io",
            "message": "Internal processing error.",
        }
        assert "super-secret" not in str(exc.value.detail)

    async def test_deleted_integration_is_404_integration_revoked(
        self, typed_err_ctx, ai_rate_redis
    ):
        """W3: a deleted integration is a *typed* revocation (404), not the
        generic auth 401 (HMAC/timestamp/replay) the app must ignore."""
        ctx = typed_err_ctx
        await _delete_integration(ctx)
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _proxy(db, ctx, "observations", "GET")
        assert exc.value.status_code == 404
        assert exc.value.detail == {
            "code": "integration_revoked",
            "message": "This integration no longer exists.",
        }

    async def test_deleted_integration_status_probe_is_404_integration_revoked(self, typed_err_ctx):
        """The cheap unsigned /status probe cannot be ambiguous: a deleted
        integration answers the same typed revocation."""
        ctx = typed_err_ctx
        await _delete_integration(ctx)
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _status_probe(db, ctx)
        assert exc.value.status_code == 404
        assert exc.value.detail["code"] == "integration_revoked"

    async def test_disabled_integration_is_403_integration_revoked(
        self, typed_err_ctx, ai_rate_redis
    ):
        """A non-ACTIVE (disabled/expired) instance answers 403 with the same
        stable code, on a normal route and on the signed status probe."""
        ctx = typed_err_ctx
        await _set_integration_status(ctx, "EXPIRED")
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _proxy(db, ctx, "observations", "GET")
            assert exc.value.status_code == 403
            assert exc.value.detail == {
                "code": "integration_revoked",
                "message": "This integration is disabled.",
            }
            with pytest.raises(HTTPException) as probe:
                await _status_probe(db, ctx, secret=ctx["api_secret"])
            assert probe.value.status_code == 403
            assert probe.value.detail["code"] == "integration_revoked"

    async def test_admin_disabled_domain_is_403_even_with_a_live_provider(self, typed_err_ctx):
        """W3 BLOCKER: the admin reload never unregisters the old provider, so
        the proxy used to keep serving a SYSTEM_ADMIN-disabled domain. The
        disable evicts the provider before the reload: a signed route and the
        unsigned probe both answer the typed 403, and a re-enable restores
        service."""
        from sqlalchemy import delete

        from app.api.v1.endpoints import integrations as ep
        from app.api.v1.endpoints.admin_integrations import (
            disable_system_integration,
            enable_system_integration,
        )
        from app.core.database import AsyncSessionLocal
        from app.core.security import TokenData
        from app.extensions.builtin.health_assistant_bridge.provider import (
            HealthAssistantBridgeProvider,
        )
        from app.extensions.registry import integration_registry
        from app.models.system_integration import SystemIntegration

        ctx = typed_err_ctx
        domain = "health_assistant_bridge"
        admin = TokenData(user_id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="SYSTEM_ADMIN")

        previous_provider = integration_registry._providers.get(domain)
        previous_flow = integration_registry._config_flows.get(domain)
        # A live provider is registered (the startup state the bug failed to
        # clear on disable).
        integration_registry._providers[domain] = HealthAssistantBridgeProvider()
        try:
            async with AsyncSessionLocal() as db:
                await disable_system_integration(domain=domain, current_user=admin, db=db)

            assert integration_registry.get_provider(domain) is None

            async with AsyncSessionLocal() as db:
                with pytest.raises(HTTPException) as exc:
                    await ep.integration_api_proxy(
                        domain=domain,
                        integration_id=str(ctx["integration_id"]),
                        path="observations",
                        request=_signed_request(ctx["api_secret"], "GET", "observations"),
                        db=db,
                    )
                assert exc.value.status_code == 403
                assert exc.value.detail == {
                    "code": "integration_revoked",
                    "message": "This integration is disabled.",
                }
                with pytest.raises(HTTPException) as probe:
                    await ep.integration_api_proxy(
                        domain=domain,
                        integration_id=str(ctx["integration_id"]),
                        path="status",
                        request=_unsigned_request(),
                        db=db,
                    )
                assert probe.value.status_code == 403
                assert probe.value.detail["code"] == "integration_revoked"

            # Re-enable reloads the provider and restores service.
            async with AsyncSessionLocal() as db:
                await enable_system_integration(domain=domain, current_user=admin, db=db)
            assert integration_registry.get_provider(domain) is not None

            async with AsyncSessionLocal() as db:
                liveness = await ep.integration_api_proxy(
                    domain=domain,
                    integration_id=str(ctx["integration_id"]),
                    path="status",
                    request=_signed_request(ctx["api_secret"], "GET", "status"),
                    db=db,
                )
            assert liveness["status"] == "active"
        finally:
            async with AsyncSessionLocal() as db:
                await db.execute(
                    delete(SystemIntegration).where(SystemIntegration.domain == domain)
                )
                await db.commit()
            integration_registry.unload(domain)
            if previous_provider is not None:
                integration_registry._providers[domain] = previous_provider
            if previous_flow is not None:
                integration_registry._config_flows[domain] = previous_flow

    async def test_bad_hmac_still_401_plain_detail(self, typed_err_ctx, ai_rate_redis):
        """An existing integration with a wrong signature keeps the generic
        401; it must never masquerade as a revocation (no purge)."""
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _proxy(db, ctx, "observations", "GET", secret="not-the-secret")
        assert exc.value.status_code == 401
        assert exc.value.detail == "Invalid or missing X-Api-Signature."

    async def test_feature_disabled_route_stays_feature_disabled(self, typed_err_ctx, monkeypatch):
        """A kill-switched route on a live integration keeps its own code; the
        revocation signal never overrides a feature flag."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "BRIDGE_SEARCH_ENABLED", False)
        ctx = typed_err_ctx
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            with pytest.raises(HTTPException) as exc:
                await _proxy(db, ctx, "search", "POST", payload={"q": "abc"})
        assert exc.value.status_code == 404
        assert exc.value.detail["code"] == "feature_disabled"
        assert exc.value.detail["code"] != "integration_revoked"

    async def test_bridge_error_subclasses_value_error(self):
        """Direct provider callers' `pytest.raises(ValueError)` keeps passing."""
        from app.extensions.sdk import BridgeError

        err = BridgeError(404, "not_found", "Exam not found for this patient.")
        assert isinstance(err, ValueError)
        assert err.status_code == 404
        assert err.code == "not_found"
        assert str(err) == "Exam not found for this patient."
