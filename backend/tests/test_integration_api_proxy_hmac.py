"""Regression tests for audit item B8 — integration API proxy HMAC.

Pre-fix contract: ``integration_api_proxy`` had no auth at all and no HMAC
verification — the integration UUID was the only credential. UUIDs leak
into logs, browser history, JSON responses — anyone who has seen one had
full bidirectional API access for the lifetime of the integration.

Post-fix contract pinned here:
1. When ``api_secret`` is set in ``user_config``, the route requires a
   valid ``X-Api-Signature`` header (HMAC-SHA256 of
   ``METHOD\\n<path>\\n[<timestamp>\\n]<raw_body>``).
2. Without the secret, the legacy UUID-only behaviour is preserved but a
   warning is logged.
3. The signature verifier accepts a timestamp header (replay protection,
   ±5 min skew window) — if the timestamp is present it's folded into
   the signed payload.
4. ``_verify_api_signature`` returns False on tampering, missing fields,
   malformed timestamp, or out-of-window skew.
"""

import hashlib
import hmac
import time
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import integrations as integrations_endpoint
from app.api.v1.endpoints.integrations import _verify_api_signature


@pytest.fixture(autouse=True)
def _bypass_runtime_consent(monkeypatch):
    monkeypatch.setattr(
        integrations_endpoint, "_guard_runtime_consent", AsyncMock(return_value=None)
    )


def _sign(
    secret: str, method: str, path: str, body: bytes = b"", timestamp: int | None = None
) -> str:
    """Mirror the canonical scheme implemented in the route."""
    parts = [method.upper().encode(), b"\n", path.encode(), b"\n"]
    if timestamp is not None:
        parts.append(f"{timestamp}".encode() + b"\n")
    parts.append(body)
    canonical = b"".join(parts)
    return hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# _verify_api_signature unit tests
# ---------------------------------------------------------------------------


def test_verify_api_signature_accepts_valid_signature():
    secret = "topsecret"
    sig = _sign(secret, "POST", "/data", b'{"hello":"world"}')
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b'{"hello":"world"}',
            provided_signature=sig,
        )
        is True
    )


def test_verify_api_signature_rejects_tampered_body():
    secret = "topsecret"
    sig = _sign(secret, "POST", "/data", b'{"hello":"world"}')
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b'{"hello":"attacker"}',
            provided_signature=sig,
        )
        is False
    )


def test_verify_api_signature_rejects_tampered_path():
    secret = "topsecret"
    sig = _sign(secret, "POST", "/legit", b"")
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/admin",
            raw_body=b"",
            provided_signature=sig,
        )
        is False
    )


def test_verify_api_signature_rejects_tampered_method():
    secret = "topsecret"
    sig = _sign(secret, "GET", "/data", b"")
    assert (
        _verify_api_signature(
            secret=secret,
            method="DELETE",
            path="/data",
            raw_body=b"",
            provided_signature=sig,
        )
        is False
    )


def test_verify_api_signature_rejects_missing_inputs():
    assert _verify_api_signature("", "POST", "/", b"x", "sig") is False
    assert _verify_api_signature("s", "POST", "/", b"x", "") is False
    assert _verify_api_signature("s", "POST", "/", b"x", None) is False


def test_verify_api_signature_accepts_valid_timestamp():
    secret = "topsecret"
    ts = int(time.time())
    sig = _sign(secret, "POST", "/data", b"body", timestamp=ts)
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b"body",
            provided_signature=sig,
            provided_timestamp=str(ts),
        )
        is True
    )


def test_verify_api_signature_rejects_replay_outside_skew_window():
    """A signature whose timestamp is older than max_skew_seconds is rejected."""
    secret = "topsecret"
    old_ts = int(time.time()) - 600  # 10 min ago, > 5 min default skew
    sig = _sign(secret, "POST", "/data", b"body", timestamp=old_ts)
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b"body",
            provided_signature=sig,
            provided_timestamp=str(old_ts),
        )
        is False
    )


def test_verify_api_signature_rejects_future_timestamp():
    """Far-future timestamps (clock skew attack) are rejected."""
    secret = "topsecret"
    future_ts = int(time.time()) + 600
    sig = _sign(secret, "POST", "/data", b"body", timestamp=future_ts)
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b"body",
            provided_signature=sig,
            provided_timestamp=str(future_ts),
        )
        is False
    )


def test_verify_api_signature_rejects_malformed_timestamp():
    """A non-integer timestamp string is rejected (no 500)."""
    secret = "topsecret"
    sig = _sign(secret, "POST", "/data", b"body")
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b"body",
            provided_signature=sig,
            provided_timestamp="not-a-number",
        )
        is False
    )


def test_verify_api_signature_timestamp_folded_into_payload():
    """The timestamp must be part of the signed payload — a valid signature
    without timestamp folded in must NOT verify when timestamp is provided."""
    secret = "topsecret"
    # Sign WITHOUT timestamp, then try to verify WITH timestamp provided.
    sig_no_ts = _sign(secret, "POST", "/data", b"body")
    ts = int(time.time())
    assert (
        _verify_api_signature(
            secret=secret,
            method="POST",
            path="/data",
            raw_body=b"body",
            provided_signature=sig_no_ts,
            provided_timestamp=str(ts),
        )
        is False
    )


# ---------------------------------------------------------------------------
# integration_api_proxy route behaviour
# ---------------------------------------------------------------------------


def _integration(api_secret: str | None):
    fake = MagicMock()
    fake.id = uuid.uuid4()
    fake.provider = "withings"
    fake.status = "ACTIVE"
    fake.tenant_id = uuid.uuid4()
    fake.user_config = {"api_secret": api_secret} if api_secret else {}
    fake.is_debug_enabled = False
    return fake


def _request(method: str, body: bytes = b"", headers: dict | None = None):
    req = MagicMock()
    req.method = method
    req.headers = headers or {}
    if body:

        async def _body():
            return body

        req.body = _body
    else:

        async def _empty_body():
            return b""

        req.body = _empty_body
    return req


@pytest.mark.asyncio
async def test_api_proxy_no_secret_is_rejected(monkeypatch):
    """Audit 2026-08 H1/H2: no api_secret → 401. The UUID alone is not a
    credential (legacy UUID-only mode removed)."""
    integration = _integration(api_secret=None)
    request = _request("POST", b'{"x":1}')
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )
    db.commit = AsyncMock()

    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value={"ok": True})

    with patch.object(integrations_endpoint, "integration_registry"):
        reg = integrations_endpoint.integration_registry
        reg.get_provider.return_value = provider
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.integration_api_proxy(
                domain="withings",
                integration_id=str(integration.id),
                path="data",
                request=request,
                db=db,
            )
    assert exc.value.status_code == 401
    provider.handle_api_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_proxy_unsigned_status_is_minimal():
    """Audit 2026-08 M3: an UNSIGNED GET /status is answered by the platform
    with a minimal payload (liveness + server_time only — no cursor, SDK
    versions, or frontend URL) and never reaches the provider. A SIGNED
    status probe still gets the full provider response."""
    integration = _integration(api_secret="topsecret")
    request = _request("GET", b"", headers={})
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )
    db.commit = AsyncMock()

    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value={"status": "active"})

    with patch.object(integrations_endpoint, "integration_registry") as reg:
        reg.get_provider.return_value = provider
        result = await integrations_endpoint.integration_api_proxy(
            domain="health_assistant_bridge",
            integration_id=str(integration.id),
            path="status",
            request=request,
            db=db,
        )

    assert set(result.keys()) == {"status", "server_time"}
    provider.handle_api_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_proxy_signed_status_returns_full_provider_payload():
    """Two-tier ``/status``: a SIGNED GET falls through to the provider and
    returns its full payload verbatim — cursor, SDK versions, frontend
    URL, ``server_version`` and ``bridge_features`` reach the client (the
    unsigned minimal tier is pinned above)."""
    secret = "topsecret"
    integration = _integration(api_secret=secret)
    ts = int(time.time())
    sig = _sign(secret, "GET", "status", b"", timestamp=ts)
    request = _request("GET", b"", headers={"X-Api-Signature": sig, "X-Api-Timestamp": str(ts)})
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )
    db.commit = AsyncMock()

    full_payload = {
        "status": "active",
        "integration_id": str(integration.id),
        "last_synced_at": None,
        "cursor": "2026-07-24T12:00:00Z",
        "latest_sdks": {"python": "1.3.0", "ts": "1.3.0", "kotlin": "0.5.0"},
        "frontend_base_url": "http://localhost:3000",
        "server_version": "1.2.0",
        "bridge_features": ["exam_enrichment", "ai_assistant", "ai_streaming"],
    }
    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value=full_payload)

    with patch.object(integrations_endpoint, "integration_registry") as reg:
        reg.get_provider.return_value = provider
        result = await integrations_endpoint.integration_api_proxy(
            domain="health_assistant_bridge",
            integration_id=str(integration.id),
            path="status",
            request=request,
            db=db,
        )

    assert result == full_payload
    assert result["server_version"] == "1.2.0"
    assert "ai_streaming" in result["bridge_features"]
    provider.handle_api_request.assert_awaited_once()


@pytest.mark.asyncio
async def test_api_proxy_with_secret_rejects_missing_signature():
    """api_secret set + no X-Api-Signature header → 401."""
    from fastapi import HTTPException

    integration = _integration(api_secret="topsecret")
    request = _request("POST", b'{"x":1}', headers={})
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )

    with patch.object(integrations_endpoint, "integration_registry") as reg:
        reg.get_provider.return_value = MagicMock()
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.integration_api_proxy(
                domain="withings",
                integration_id=str(integration.id),
                path="data",
                request=request,
                db=db,
            )
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_api_proxy_with_secret_rejects_invalid_signature():
    """api_secret set + bad X-Api-Signature → 401."""
    from fastapi import HTTPException

    integration = _integration(api_secret="topsecret")
    request = _request("POST", b'{"x":1}', headers={"X-Api-Signature": "deadbeef"})
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )

    with patch.object(integrations_endpoint, "integration_registry") as reg:
        reg.get_provider.return_value = MagicMock()
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.integration_api_proxy(
                domain="withings",
                integration_id=str(integration.id),
                path="data",
                request=request,
                db=db,
            )
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_api_proxy_with_secret_rejects_signature_without_timestamp():
    """Audit 2026-08 M2: a valid signature WITHOUT a timestamp is rejected —
    the timestamp is mandatory (it bounds the replay window)."""
    secret = "topsecret"
    integration = _integration(api_secret=secret)
    body = b'{"x":1}'
    sig = _sign(secret, "POST", "data", body)
    request = _request("POST", body, headers={"X-Api-Signature": sig})
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )
    db.commit = AsyncMock()

    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value={"received": True})

    with patch.object(integrations_endpoint, "integration_registry") as reg:
        reg.get_provider.return_value = provider
        with pytest.raises(HTTPException) as exc:
            await integrations_endpoint.integration_api_proxy(
                domain="withings",
                integration_id=str(integration.id),
                path="data",
                request=request,
                db=db,
            )
    assert exc.value.status_code == 401
    provider.handle_api_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_api_proxy_with_secret_accepts_valid_signature_with_timestamp():
    """Timestamp header folded into the signed payload; valid → ok."""
    secret = "topsecret"
    integration = _integration(api_secret=secret)
    body = b'{"x":1}'
    ts = int(time.time())
    sig = _sign(secret, "POST", "data", body, timestamp=ts)
    request = _request(
        "POST",
        body,
        headers={"X-Api-Signature": sig, "X-Api-Timestamp": str(ts)},
    )
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=integration))
    )
    db.commit = AsyncMock()

    provider = MagicMock()
    provider.handle_api_request = AsyncMock(return_value={"ok": True})

    with patch.object(integrations_endpoint, "integration_registry") as reg:
        reg.get_provider.return_value = provider
        result = await integrations_endpoint.integration_api_proxy(
            domain="withings",
            integration_id=str(integration.id),
            path="data",
            request=request,
            db=db,
        )

    assert result == {"ok": True}


@pytest.mark.asyncio
async def test_api_proxy_invalid_uuid_returns_400():
    """Malformed integration_id → 400, not 500."""
    from fastapi import HTTPException

    request = _request("GET")
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        await integrations_endpoint.integration_api_proxy(
            domain="withings",
            integration_id="not-a-uuid",
            path="data",
            request=request,
            db=db,
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_api_proxy_unknown_integration_returns_404():
    """No matching active integration → 404."""
    from fastapi import HTTPException

    request = _request("GET")
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
    with pytest.raises(HTTPException) as exc:
        await integrations_endpoint.integration_api_proxy(
            domain="withings",
            integration_id=str(uuid.uuid4()),
            path="data",
            request=request,
            db=db,
        )
    assert exc.value.status_code == 404


# ---------------------------------------------------------------------------
# Rate budget: a phone cold start must fit; a loop must still be refused.
# ---------------------------------------------------------------------------


_COLD_START_PATHS = (
    "status",
    "summary",
    "timeline",
    "search",
    "medications?limit=500",
    "examinations?limit=200",
    "biomarkers?limit=1000",
    "allergies?limit=500",
    "observations/latest?limit=50",
    "notifications/inbox?limit=10",
    "schema",
    "conditions",
    "vaccines",
    "procedures",
    "documents",
    "appointments",
    "doctors",
    "biomarker-ranges",
    "visits",
    "notifications/preferences",
)


def _proxy_deps():
    """The two dependencies the proxy route wires (per-IP + per-integration)."""
    from app.core import rate_limit as rl_mod

    ip_dep = rl_mod.rate_limit(
        "integration_api_proxy",
        max_requests=rl_mod.INTEGRATION_PROXY_IP_PER_MINUTE,
        window=60,
        knob="HA_INTEGRATION_PROXY_RATE_IP",
    )
    int_dep = rl_mod.rate_limit_integration(
        "integration_api_proxy",
        max_requests=rl_mod.INTEGRATION_PROXY_SUSTAINED_PER_MINUTE,
        window=60,
        knob="HA_INTEGRATION_PROXY_RATE_LIMIT",
        burst=rl_mod.INTEGRATION_PROXY_BURST,
        burst_window=rl_mod.INTEGRATION_PROXY_BURST_WINDOW,
        burst_knob="HA_INTEGRATION_PROXY_RATE_BURST",
    )
    return ip_dep, int_dep


@pytest.fixture
def proxy_rate_env(monkeypatch):
    """A clean, default proxy budget against the deterministic fake Redis."""
    from types import SimpleNamespace

    from app.core import rate_limit as rl_mod
    from tests.settings_factory import settings_stub
    from tests.test_audit_a2_rate_limit import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(rl_mod, "redis_client", fake)
    monkeypatch.setattr(
        rl_mod,
        "get_settings",
        lambda: settings_stub(HA_RATELIMIT_ENABLED=True, HA_TRUSTED_PROXY_COUNT=0),
    )
    # Pin the fixed-window bucket so a 300-request loop never straddles a
    # minute boundary (which would reset the counter and make the test flaky).
    monkeypatch.setattr(rl_mod, "time", SimpleNamespace(time=lambda: 1_800_000_000.0))
    return fake


def _settings(monkeypatch, **knobs):
    from app.core import rate_limit as rl_mod
    from tests.settings_factory import settings_stub

    base = {"HA_RATELIMIT_ENABLED": True, "HA_TRUSTED_PROXY_COUNT": 0}
    base.update(knobs)
    monkeypatch.setattr(rl_mod, "get_settings", lambda: settings_stub(**base))


@pytest.mark.asyncio
async def test_cold_start_twenty_endpoint_reads_fit_the_proxy_budget(proxy_rate_env):
    """Measured failure: a cold start plus retries could not fit 60/min.

    Twenty distinct endpoint reads, through both the per-IP and the
    per-integration dependencies, complete with no 429.
    """
    from tests.test_audit_a2_rate_limit import FakeRequest

    ip_dep, int_dep = _proxy_deps()
    integration_id = str(uuid.uuid4())
    assert len(_COLD_START_PATHS) == 20
    for _ in _COLD_START_PATHS:
        await ip_dep(FakeRequest(ip="192.0.2.10"))
        await int_dep(integration_id)


@pytest.mark.asyncio
async def test_sustained_loop_over_ceiling_gets_429_with_retry_after(proxy_rate_env, monkeypatch):
    """A loop above the sustained 300/min ceiling is refused (burst isolated)."""
    from tests.test_audit_a2_rate_limit import FakeRequest

    _settings(monkeypatch, HA_INTEGRATION_PROXY_RATE_BURST=0)
    ip_dep, int_dep = _proxy_deps()
    integration_id = str(uuid.uuid4())
    for _ in range(300):
        await ip_dep(FakeRequest(ip="192.0.2.11"))
        await int_dep(integration_id)
    with pytest.raises(HTTPException) as exc:
        await int_dep(integration_id)
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_burst_allowance_is_respected(proxy_rate_env, monkeypatch):
    """The short window refuses the request after its own allowance, even
    while the sustained minute still has room."""
    _settings(
        monkeypatch,
        HA_INTEGRATION_PROXY_RATE_LIMIT=1000,
        HA_INTEGRATION_PROXY_RATE_BURST=5,
    )
    _, int_dep = _proxy_deps()
    integration_id = str(uuid.uuid4())
    for _ in range(5):
        await int_dep(integration_id)
    with pytest.raises(HTTPException) as exc:
        await int_dep(integration_id)
    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"] == "10"
    assert any(":burst:" in key for key in proxy_rate_env.store)


@pytest.mark.asyncio
async def test_config_value_overrides_proxy_default(proxy_rate_env, monkeypatch):
    """The dedicated knobs override the route defaults (and outrank them)."""
    from app.core import rate_limit as rl_mod

    assert rl_mod.INTEGRATION_PROXY_SUSTAINED_PER_MINUTE == 300
    assert rl_mod.INTEGRATION_PROXY_BURST == 120
    assert rl_mod.INTEGRATION_PROXY_BURST_WINDOW == 10
    assert rl_mod.INTEGRATION_PROXY_IP_PER_MINUTE == 600

    _settings(
        monkeypatch,
        HA_INTEGRATION_PROXY_RATE_LIMIT=2,
        HA_INTEGRATION_PROXY_RATE_BURST=0,
    )
    _, int_dep = _proxy_deps()
    integration_id = str(uuid.uuid4())
    for _ in range(2):
        await int_dep(integration_id)
    with pytest.raises(HTTPException) as exc:
        await int_dep(integration_id)
    assert exc.value.status_code == 429
