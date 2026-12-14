"""C4.6 — the /metrics surface is token/loopback-gated and label-safe."""

from __future__ import annotations

import logging
import re
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.deprecations import DEPRECATION_HEADER
from app.core import metrics
from app.core.config import settings
from app.main import app

TOKEN = "metrics-SENTINEL-token-0123456789"
REMOTE_HOST = "203.0.113.7"


def _remote_client() -> AsyncClient:
    transport = ASGITransport(app=app, client=(REMOTE_HOST, 51234))
    return AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_loopback_scrape_is_allowed_without_a_token(async_client: AsyncClient):
    response = await async_client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "ha_http_requests_total" in response.text


@pytest.mark.asyncio
async def test_proxied_loopback_request_requires_the_token(monkeypatch, async_client: AsyncClient):
    monkeypatch.setattr(settings, "HA_METRICS_TOKEN", TOKEN)
    response = await async_client.get("/metrics", headers={"X-Forwarded-For": "198.51.100.9"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_remote_scrape_without_a_configured_token_is_401(monkeypatch):
    monkeypatch.setattr(settings, "HA_METRICS_TOKEN", "")
    async with _remote_client() as client:
        response = await client.get("/metrics")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_remote_scrape_requires_the_pinned_token(monkeypatch):
    monkeypatch.setattr(settings, "HA_METRICS_TOKEN", TOKEN)
    async with _remote_client() as client:
        missing = await client.get("/metrics")
        wrong = await client.get("/metrics", headers={"Authorization": "Bearer wrong"})
        bearer = await client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})
        header = await client.get("/metrics", headers={"X-Metrics-Token": TOKEN})
    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert bearer.status_code == 200
    assert header.status_code == 200


def test_label_vocabulary_is_route_method_status_only():
    metrics.observe_http_request("/api/v1/patients/{patient_id}", "GET", 200)
    samples = metrics.HTTP_REQUESTS.collect()[0].samples
    sample = next(
        item
        for item in samples
        if item.name.endswith("_total")
        and item.labels.get("route") == "/api/v1/patients/{patient_id}"
    )
    assert set(sample.labels) == {"route", "method", "status"}
    assert sample.labels["route"] == "/api/v1/patients/{patient_id}"
    assert sample.labels["method"] == "GET"
    assert sample.labels["status"] == "200"


@pytest.mark.asyncio
async def test_raw_path_ids_never_become_labels(async_client: AsyncClient):
    patient_id = str(uuid.uuid4())
    await async_client.get(f"/api/v1/patients/{patient_id}")
    await async_client.get(f"/api/v1/does-not-exist/{patient_id}")
    rendered = metrics.render_metrics().decode()

    assert patient_id not in rendered
    assert 'route="/api/v1/patients/{patient_id}"' in rendered
    assert 'route="unmatched"' in rendered
    for forbidden in ('tenant="', 'patient="', 'user="'):
        assert forbidden not in rendered
    # The status label stays a bare code, never free text.
    assert re.search(r'status="[0-9]{3}"', rendered)


def _deprecated_hit_total() -> float:
    return sum(
        sample.value
        for sample in metrics.DEPRECATED_ROUTE_HITS.collect()[0].samples
        if sample.name.endswith("_total")
    )


def _deprecated_hit_value(alias: str, canonical: str, method: str) -> float:
    labels = {"alias": alias, "canonical": canonical, "method": method}
    for sample in metrics.DEPRECATED_ROUTE_HITS.collect()[0].samples:
        if sample.name.endswith("_total") and sample.labels == labels:
            return sample.value
    return 0.0


def test_deprecated_route_label_vocabulary_is_alias_canonical_method():
    metrics.observe_deprecated_route_hit("/api/v1/users/me", "/api/v1/me", "GET")
    samples = metrics.DEPRECATED_ROUTE_HITS.collect()[0].samples
    sample = next(
        item
        for item in samples
        if item.name.endswith("_total")
        and item.labels.get("alias") == "/api/v1/users/me"
    )
    assert set(sample.labels) == {"alias", "canonical", "method"}
    assert sample.labels == {
        "alias": "/api/v1/users/me",
        "canonical": "/api/v1/me",
        "method": "GET",
    }


@pytest.mark.asyncio
async def test_alias_request_increments_one_sample_and_canonical_adds_none(
    async_client: AsyncClient,
):
    alias = "/api/v1/users/me"
    canonical = "/api/v1/me"

    before_alias = _deprecated_hit_value(alias, canonical, "GET")
    alias_response = await async_client.get(alias)
    assert alias_response.headers["Deprecation"] == DEPRECATION_HEADER
    assert _deprecated_hit_value(alias, canonical, "GET") == before_alias + 1

    before_canonical = _deprecated_hit_total()
    canonical_response = await async_client.get(canonical)
    assert "Deprecation" not in canonical_response.headers
    assert _deprecated_hit_total() == before_canonical


@pytest.mark.asyncio
async def test_tools_alias_is_keyed_to_the_tool_catalog(async_client: AsyncClient):
    alias = "/api/v1/ai-assistance/tools"
    tools_before = _deprecated_hit_value(alias, "/api/v1/tools/catalog", "GET")
    chat_before = _deprecated_hit_value("/api/v1/ai-assistance", "/api/v1/chat", "GET")

    response = await async_client.get(alias)

    assert response.headers["Deprecation"] == DEPRECATION_HEADER
    assert _deprecated_hit_value(alias, "/api/v1/tools/catalog", "GET") == tools_before + 1
    # The longest-prefix match must not let the parent chat alias absorb it.
    assert (
        _deprecated_hit_value("/api/v1/ai-assistance", "/api/v1/chat", "GET")
        == chat_before
    )


@pytest.mark.asyncio
async def test_id_bearing_alias_path_never_becomes_a_label(async_client: AsyncClient):
    user_id = str(uuid.uuid4())
    await async_client.get(f"/api/v1/users/{user_id}")
    rendered = metrics.render_metrics().decode()

    assert user_id not in rendered
    assert 'alias="/api/v1/users"' in rendered
    assert 'canonical="/api/v1/admin/users"' in rendered


@pytest.mark.asyncio
async def test_alias_request_emits_one_deprecated_route_log(
    async_client: AsyncClient, caplog: pytest.LogCaptureFixture
):
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.api.v1.deprecations"):
        await async_client.get("/api/v1/users/me")
        await async_client.get("/api/v1/me")

    records = [
        record
        for record in caplog.records
        if record.getMessage().startswith("deprecated_route_hit")
    ]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "product=health" in message
    assert "alias=/api/v1/users/me" in message
    assert "canonical=/api/v1/me" in message
    assert "method=GET" in message


@pytest.mark.asyncio
async def test_admin_status_requires_system_admin(async_client: AsyncClient):
    response = await async_client.get("/api/v1/admin/system/status")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_admin_status_reports_operator_facts(system_admin_headers: dict[str, str]):
    transport = ASGITransport(app=app, client=("127.0.0.1", 51234))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/admin/system/status", headers=system_admin_headers)
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"database", "queue", "backup", "storage", "http"}
    assert payload["backup"]["status"] in {
        "ok",
        "stale",
        "failed",
        "unconfigured",
        "no_scheduler",
    }
    assert "last_success_age_seconds" in payload["backup"]
    assert "five_xx_rate" in payload["http"]
