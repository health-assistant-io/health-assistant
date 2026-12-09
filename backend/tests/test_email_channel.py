"""BUG-023 — the SMTP channel is TLS-verified and leaks neither PHI nor tokens.

The invite token is the recipient's one-time onboarding secret, so it appears
exactly once — inside the invitation link in the body. It never appears in a
header or a log line, and no template carries a patient name, value or other
clinical detail.
"""

from __future__ import annotations

import ssl
from types import SimpleNamespace
from typing import ClassVar

import pytest
from pydantic import ValidationError

from app.core.config import is_loopback_host
from app.services.notifications import email_channel as ec
from tests.settings_factory import dev_settings, prod_settings

INVITE_TOKEN = "inv_SENTINEL_0123456789"  # gitleaks:allow (fixture sentinel)
SMTP_PASSWORD = "smtp-SENTINEL-password"
PATIENT_NAME = "Jane Doe"
CLINICAL_VALUE = "hemoglobin 9.1 g/dL"


class _FakeSMTP:
    """A recording ``smtplib.SMTP`` stand-in (no network)."""

    instances: ClassVar[list[_FakeSMTP]] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.context = context
        self.starttls_context = None
        self.logged_in: tuple[str, str] | None = None
        self.sent = None
        self.quit_called = False
        _FakeSMTP.instances.append(self)

    def ehlo(self):
        return None

    def starttls(self, context=None):
        self.starttls_context = context

    def login(self, user, password):
        self.logged_in = (user, password)

    def send_message(self, message):
        self.sent = message

    def quit(self):
        self.quit_called = True


def _settings(**overrides) -> SimpleNamespace:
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


def _body(message) -> str:
    return message.get_content()


def test_remote_plaintext_tls_is_refused():
    with pytest.raises(ValidationError) as excinfo:
        prod_settings(SMTP_HOST="mail.example.com", SMTP_TLS_MODE="none")
    assert "SMTP_TLS_MODE" in str(excinfo.value)


def test_loopback_plaintext_tls_is_allowed():
    configured = dev_settings(SMTP_HOST="127.0.0.1", SMTP_TLS_MODE="none")
    assert configured.SMTP_TLS_MODE == "none"
    assert is_loopback_host("::1") is True
    assert is_loopback_host("mail.example.com") is False


def test_smtp_password_is_masked_in_repr():
    configured = dev_settings(SMTP_PASSWORD=SMTP_PASSWORD)
    assert SMTP_PASSWORD not in repr(configured)
    assert configured.SMTP_PASSWORD.get_secret_value() == SMTP_PASSWORD


def test_starttls_is_the_default_and_verifies_certificates(monkeypatch):
    _FakeSMTP.instances.clear()
    monkeypatch.setattr(ec.smtplib, "SMTP", _FakeSMTP)
    config = ec.SmtpConfig.from_settings(_settings(SMTP_USER="smtp-user"))
    assert config is not None and config.tls_mode == "starttls"
    message = ec.build_results_ready_message(
        sender=config.sender, recipient="user@test.local", frontend_url="https://app.test"
    )

    ec.SmtpTransport().send(message, config)

    client = _FakeSMTP.instances[-1]
    assert client.starttls_context is not None
    assert client.starttls_context.verify_mode == ssl.CERT_REQUIRED
    assert client.starttls_context.check_hostname is True
    assert client.logged_in == ("smtp-user", SMTP_PASSWORD)
    assert client.sent is message


def test_ssl_mode_uses_a_verified_context(monkeypatch):
    _FakeSMTP.instances.clear()
    monkeypatch.setattr(ec.smtplib, "SMTP_SSL", _FakeSMTP)
    config = ec.SmtpConfig(host="mail.example.com", port=465, tls_mode="ssl")
    message = ec.build_backup_failure_message(
        sender=config.sender, recipient="admin@test.local", frontend_url="https://app.test"
    )

    ec.SmtpTransport().send(message, config)

    client = _FakeSMTP.instances[-1]
    assert client.context is not None
    assert client.context.verify_mode == ssl.CERT_REQUIRED
    assert client.starttls_context is None


@pytest.mark.asyncio
async def test_untrusted_certificate_is_refused(monkeypatch):
    class _UntrustedCert(_FakeSMTP):
        def starttls(self, context=None):
            self.starttls_context = context
            raise ssl.SSLCertVerificationError("certificate verify failed")

    monkeypatch.setattr(ec.smtplib, "SMTP", _UntrustedCert)
    channel = ec.EmailChannel(ec.SmtpConfig(host="mail.example.com", tls_mode="starttls"))
    message = ec.build_results_ready_message(
        sender="noreply@test.local", recipient="user@test.local", frontend_url="https://app.test"
    )

    with pytest.raises(ec.EmailTLSVerificationError):
        await channel.send(message)


@pytest.mark.asyncio
async def test_unconfigured_channel_is_a_typed_refusal():
    channel = ec.EmailChannel.from_settings(_settings(SMTP_HOST=""))
    assert channel.configured is False
    with pytest.raises(ec.EmailNotConfigured):
        await channel.send(
            ec.build_results_ready_message(
                sender="noreply@test.local",
                recipient="user@test.local",
                frontend_url="https://app.test",
            )
        )


def test_invite_message_carries_token_only_in_its_link_and_no_phi():
    message = ec.build_invite_message(
        sender="noreply@test.local",
        recipient="invitee@test.local",
        invite_token=INVITE_TOKEN,
        tenant_id="6f1e0a52-1111-2222-3333-444455556666",
        role="USER",
        expires_days=7,
        frontend_url="https://app.test",
    )
    body = _body(message)
    headers = str(message.items())

    assert INVITE_TOKEN in body
    assert body.count(INVITE_TOKEN) == 1
    assert "/login?" in body and "invite_token=" in body
    assert INVITE_TOKEN not in headers
    assert SMTP_PASSWORD not in headers
    assert PATIENT_NAME not in body
    assert CLINICAL_VALUE not in body


def test_admin_reset_message_has_no_password_or_token():
    message = ec.build_admin_reset_message(
        sender="noreply@test.local",
        recipient="user@test.local",
        frontend_url="https://app.test",
    )
    body = _body(message)
    headers = str(message.items())

    assert "reset" in message["Subject"].lower()
    assert "/login" in body
    assert INVITE_TOKEN not in body
    assert "new-password-SENTINEL" not in body
    assert SMTP_PASSWORD not in body and SMTP_PASSWORD not in headers
    assert PATIENT_NAME not in body and CLINICAL_VALUE not in body


def test_backup_failure_message_has_no_clinical_data():
    message = ec.build_backup_failure_message(
        sender="noreply@test.local",
        recipient="admin@test.local",
        frontend_url="https://app.test",
    )
    body = _body(message)

    assert "backup" in message["Subject"].lower()
    assert "no patient data" in body.lower()
    assert PATIENT_NAME not in body and CLINICAL_VALUE not in body


def test_results_ready_notice_says_sign_in_without_patient_detail():
    message = ec.build_results_ready_message(
        sender="noreply@test.local",
        recipient="user@test.local",
        frontend_url="https://app.test",
    )
    body = _body(message)

    assert "new results" in message["Subject"].lower()
    assert "sign in" in body.lower()
    assert PATIENT_NAME not in body and CLINICAL_VALUE not in body
