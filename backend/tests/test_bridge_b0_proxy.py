"""Bridge B0 proxy-level blockers (BRG-011 replay, BRG-030 audit ledger).

The provider-level fixes (sync status, changes cursor, scoped notifications,
HITL, batch cap) are covered in their phase test modules; these tests drive
``integration_api_proxy`` itself, which owns signature verification, the
replay guard and the per-call audit event.
"""

import datetime
import hashlib
import hmac
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

SECRET = "test-secret-value-1234567890"


@pytest.fixture(autouse=True)
def _bypass_runtime_consent(monkeypatch):
    from app.api.v1.endpoints import integrations as integ

    monkeypatch.setattr(integ, "_guard_runtime_consent", AsyncMock(return_value=None))


def _request(headers, method="POST", query="", body=b""):
    request = MagicMock()
    lowered = {k.lower(): v for k, v in headers.items()}
    request.headers = MagicMock()
    request.headers.get = lambda key, default=None: lowered.get(key.lower(), default)
    request.url.query = query
    request.method = method
    request.body = AsyncMock(return_value=body)
    return request


def _signed(secret, method, path, body=b"", ts=None):
    ts = ts or str(int(datetime.datetime.now(datetime.UTC).timestamp()))
    canonical = method.encode() + b"\n" + path.encode() + b"\n" + ts.encode() + b"\n" + body
    sig = hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
    return {"X-Api-Signature": sig, "X-Api-Timestamp": ts}


def _row(secret):
    from app.models.enums import IntegrationStatus

    row = MagicMock()
    row.id = uuid.uuid4()
    row.tenant_id = uuid.uuid4()
    row.user_id = uuid.uuid4()
    row.provider = "health_assistant_bridge"
    row.status = IntegrationStatus.ACTIVE
    row.user_config = {"api_secret": secret}
    return row


def _db(row):
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=lambda: row))
    db.commit = AsyncMock()
    db.rollback = AsyncMock()
    db.flush = AsyncMock()
    db.add = MagicMock()
    db.refresh = AsyncMock()
    return db


def _provider(result=None, error=None, template="sync"):
    provider = MagicMock()
    if error is not None:
        provider.handle_api_request = AsyncMock(side_effect=error)
    else:
        provider.handle_api_request = AsyncMock(return_value=result or {"ok": True})
    provider.route_template = MagicMock(return_value=template)
    return provider


def _call(secret, path="sync", body=b"{}", ts=None, query=""):
    headers = _signed(secret, "POST", path, body, ts=ts)
    return _request(headers, method="POST", query=query, body=body)


@pytest.mark.asyncio
async def test_signed_request_replay_is_rejected_after_first():
    """BRG-011: an identical signed request is 401 the second time."""
    from app.api.v1.endpoints import integrations as integ

    secret = SECRET
    row = _row(secret)
    db = _db(row)
    provider = _provider()

    calls = {"n": 0}

    async def fake_set(key, val, nx=None, ex=None):
        calls["n"] += 1
        return True if calls["n"] == 1 else None

    redis_mock = MagicMock()
    redis_mock.set = fake_set

    request = _call(secret)
    with (
        patch.object(integ, "_resolve_secret_field", return_value=secret),
        patch.object(integ, "_check_machine_body_cap", AsyncMock(return_value=b"{}")),
        patch("app.api.v1.endpoints.integrations.redis_client", redis_mock),
        patch("app.services.audit.audit_service.log_audit_action", AsyncMock()),
        patch.object(integ.integration_registry, "get_provider", return_value=provider),
    ):
        assert await integ.integration_api_proxy(
            "health_assistant_bridge", str(row.id), "sync", request, db
        ) == {"ok": True}
        with pytest.raises(HTTPException) as exc:
            await integ.integration_api_proxy(
                "health_assistant_bridge", str(row.id), "sync", request, db
            )

    assert exc.value.status_code == 401
    assert exc.value.detail["code"] == "replay"


@pytest.mark.asyncio
async def test_different_body_is_not_a_replay():
    """A retry of a *different* body has a different fingerprint — it passes."""
    from app.api.v1.endpoints import integrations as integ

    secret = SECRET
    row = _row(secret)
    db = _db(row)
    provider = _provider()

    seen: set[str] = set()

    async def fake_set(key, val, nx=None, ex=None):
        if key in seen:
            return None
        seen.add(key)
        return True

    redis_mock = MagicMock()
    redis_mock.set = fake_set

    with (
        patch.object(integ, "_resolve_secret_field", return_value=secret),
        patch("app.api.v1.endpoints.integrations.redis_client", redis_mock),
        patch("app.services.audit.audit_service.log_audit_action", AsyncMock()),
        patch.object(integ.integration_registry, "get_provider", return_value=provider),
    ):
        req1 = _call(secret, body=b'{"a":1}')
        req2 = _call(secret, body=b'{"a":2}')
        await integ.integration_api_proxy("health_assistant_bridge", str(row.id), "sync", req1, db)
        await integ.integration_api_proxy("health_assistant_bridge", str(row.id), "sync", req2, db)


@pytest.mark.asyncio
async def test_bridge_call_writes_one_redacted_audit_event():
    """BRG-030: one audit event per call — integration/method/route/outcome, no PHI."""
    from app.api.v1.endpoints import integrations as integ

    secret = SECRET
    row = _row(secret)
    db = _db(row)
    provider = _provider()

    redis_mock = MagicMock()
    redis_mock.set = AsyncMock(return_value=True)

    audit = AsyncMock()
    with (
        patch.object(integ, "_resolve_secret_field", return_value=secret),
        patch.object(integ, "_check_machine_body_cap", AsyncMock(return_value=b"{}")),
        patch("app.api.v1.endpoints.integrations.redis_client", redis_mock),
        patch("app.services.audit.audit_service.log_audit_action", audit),
        patch.object(integ.integration_registry, "get_provider", return_value=provider),
    ):
        request = _call(secret)
        await integ.integration_api_proxy(
            "health_assistant_bridge", str(row.id), "sync", request, db
        )

    audit.assert_awaited_once()
    kwargs = audit.await_args.kwargs
    assert kwargs["action"] == "bridge.api_call"
    assert kwargs["resource_type"] == "integration"
    assert kwargs["resource_id"] == row.id
    assert kwargs["outcome"] == "ok"
    assert kwargs["new_value"] == {"method": "POST", "route": "sync"}
    # No PHI: the audit payload is exactly the method + templated route.
    assert set(kwargs["new_value"]) == {"method", "route"}


@pytest.mark.asyncio
async def test_denied_bridge_call_is_audited_and_keeps_compat_keys():
    """BRG-030 + BRG-001: a refused call records ``denied`` and the error body
    keeps ``success``/``error_code`` for older clients."""
    from app.api.v1.endpoints import integrations as integ
    from app.extensions.sdk import BridgeError

    secret = SECRET
    row = _row(secret)
    db = _db(row)
    provider = _provider(error=BridgeError(403, "hitl_write_forbidden", "refused"))

    redis_mock = MagicMock()
    redis_mock.set = AsyncMock(return_value=True)

    audit = AsyncMock()
    with (
        patch.object(integ, "_resolve_secret_field", return_value=secret),
        patch.object(integ, "_check_machine_body_cap", AsyncMock(return_value=b"{}")),
        patch("app.api.v1.endpoints.integrations.redis_client", redis_mock),
        patch("app.services.audit.audit_service.log_audit_action", audit),
        patch.object(integ.integration_registry, "get_provider", return_value=provider),
    ):
        request = _call(secret)
        with pytest.raises(HTTPException) as exc:
            await integ.integration_api_proxy(
                "health_assistant_bridge", str(row.id), "sync", request, db
            )

    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "hitl_write_forbidden"
    assert exc.value.detail["success"] is False
    assert exc.value.detail["error_code"] == "hitl_write_forbidden"
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["outcome"] == "denied"
