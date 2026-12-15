"""BUG-023 — invite and admin-reset mail through the real endpoints.

The endpoint keeps its copy-paste fallback when SMTP is unconfigured or a
delivery fails, and never logs the invite token or the SMTP password.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from app.models.enums import Role
from app.services.notifications import email_channel as ec

from ._auth_helpers import create_tenant, create_user, make_user_headers

INVITE_TOKEN = "inv_SENTINEL_endpoint_0123456789"
SMTP_PASSWORD = "smtp-SENTINEL-password"
PATIENT_NAME = "Jane Doe"


class _RecordingTransport:
    def __init__(self):
        self.calls: list = []

    def send(self, message, config):
        self.calls.append((message, config))


class _FailingTransport:
    def send(self, message, config):
        raise ec.EmailDeliveryError("smtp down")


def _configured_settings(**overrides):
    values = {
        "SMTP_HOST": "localhost",
        "SMTP_PORT": 2525,
        "SMTP_USER": "",
        "SMTP_PASSWORD": SMTP_PASSWORD,
        "SMTP_FROM": "noreply@test.local",
        "SMTP_TLS_MODE": "starttls",
        "SMTP_CA_FILE": "",
        "FRONTEND_URL": "https://app.test",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _smtp(monkeypatch, *, settings=None, transport=None):
    monkeypatch.setattr(ec, "get_settings", lambda: settings or _configured_settings())
    if transport is not None:
        monkeypatch.setattr(ec, "default_transport", lambda: transport)


@pytest.mark.asyncio
async def test_invite_is_mailed_without_leaking_token_or_phi(
    async_client: AsyncClient, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    transport = _RecordingTransport()
    _smtp(monkeypatch, transport=transport)

    tenant_id = await create_tenant()
    _, headers = await make_user_headers(role=Role.ADMIN, tenant_id=tenant_id)

    response = await async_client.post(
        "/api/v1/auth/invite",
        params={"email": "invitee@test.local", "role": "USER", "expires_days": 7},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    token = payload["invite_token"]
    assert payload["email_sent"] is True
    assert token

    assert len(transport.calls) == 1
    message, _config = transport.calls[0]
    body = message.get_content()
    assert message["To"] == "invitee@test.local"
    assert token in body
    assert body.count(token) == 1
    assert token not in str(message.items())
    assert PATIENT_NAME not in body
    assert token not in caplog.text
    assert SMTP_PASSWORD not in caplog.text


@pytest.mark.asyncio
async def test_invite_without_smtp_keeps_the_copy_paste_fallback(
    async_client: AsyncClient, monkeypatch
):
    transport = _RecordingTransport()
    _smtp(
        monkeypatch,
        settings=_configured_settings(SMTP_HOST=""),
        transport=transport,
    )

    tenant_id = await create_tenant()
    _, headers = await make_user_headers(role=Role.ADMIN, tenant_id=tenant_id)

    response = await async_client.post(
        "/api/v1/auth/invite",
        params={"email": "invitee@test.local", "role": "USER"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["invite_token"]
    assert payload["email_sent"] is False
    assert transport.calls == []


@pytest.mark.asyncio
async def test_invite_survives_a_typed_delivery_failure(
    async_client: AsyncClient, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    _smtp(monkeypatch, transport=_FailingTransport())

    tenant_id = await create_tenant()
    _, headers = await make_user_headers(role=Role.ADMIN, tenant_id=tenant_id)

    response = await async_client.post(
        "/api/v1/auth/invite",
        params={"email": "invitee@test.local", "role": "USER"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    token = payload["invite_token"]
    assert token
    assert payload["email_sent"] is False
    assert token not in caplog.text
    assert SMTP_PASSWORD not in caplog.text


@pytest.mark.asyncio
async def test_admin_reset_mails_a_notice_without_the_new_password(
    async_client: AsyncClient, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    transport = _RecordingTransport()
    _smtp(monkeypatch, transport=transport)

    tenant_id = await create_tenant()
    target = await create_user(
        role=Role.USER,
        tenant_id=tenant_id,
        email="target@test.local",
        unique=False,
    )
    _, headers = await make_user_headers(role=Role.ADMIN, tenant_id=tenant_id, step_up=True)

    new_password = "BrandNewPassw0rd!"
    response = await async_client.post(
        f"/api/v1/users/{target.id}/reset-password",
        json={"new_password": new_password},
        headers=headers,
    )
    assert response.status_code == 204, response.text

    assert len(transport.calls) == 1
    message, _config = transport.calls[0]
    body = message.get_content()
    assert message["To"] == target.email
    assert "/login" in body
    assert new_password not in body
    assert new_password not in caplog.text
    assert SMTP_PASSWORD not in caplog.text
    assert PATIENT_NAME not in body
