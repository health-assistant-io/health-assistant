"""Minimal, PHI-safe SMTP channel (BUG-023).

This is the one outbound mail path for the flows that genuinely need it:
tenant invites, the admin-initiated password-reset notice, and the
operational backup-failure alert (consumed by the C4 monitor later). A
"new results" notice exists for the later digest — it says only "sign in",
never a patient name, a value or a clinical detail.

Security posture:

* STARTTLS with certificate verification by default; ``SMTP_TLS_MODE`` may
  be ``starttls``, ``ssl`` or ``none``. ``none`` is refused for a
  non-loopback host (in :mod:`app.core.config` and again here).
* ``SMTP_CA_FILE`` pins a private CA; an empty value uses the system trust
  store.
* ``SMTP_PASSWORD`` is an environment-only secret. It is never logged and
  never placed in a message.
* An invite token appears only inside the invitation link that the
  recipient needs; it is never logged and never in message headers.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Protocol
from urllib.parse import quote

from app.core.config import get_settings, is_loopback_host
from app.core.i18n import t

logger = logging.getLogger(__name__)

_TLS_MODES = frozenset({"starttls", "ssl", "none"})


class EmailError(Exception):
    """Base class for typed email failures."""


class EmailNotConfigured(EmailError):
    """No SMTP host is configured; the caller keeps its fallback path."""


class EmailConfigError(EmailError):
    """The SMTP configuration is invalid (TLS mode, CA file, …)."""


class EmailDeliveryError(EmailError):
    """The SMTP server was reachable but delivery failed."""


class EmailTLSVerificationError(EmailDeliveryError):
    """The server certificate was missing, expired or untrusted."""


@dataclass(frozen=True)
class SmtpConfig:
    """A resolved SMTP endpoint (password included only in memory)."""

    host: str
    port: int = 587
    user: str = ""
    password: str = ""
    sender: str = "noreply@healthassistant.local"
    tls_mode: str = "starttls"
    ca_file: str = ""
    timeout: float = 15.0

    @classmethod
    def from_settings(cls, settings_obj=None) -> SmtpConfig | None:
        """Build the config from settings, or ``None`` when SMTP is unconfigured."""
        source = settings_obj if settings_obj is not None else get_settings()
        host = str(getattr(source, "SMTP_HOST", "") or "").strip()
        if not host:
            return None
        mode = str(getattr(source, "SMTP_TLS_MODE", "starttls") or "starttls").strip().lower()
        if mode not in _TLS_MODES:
            raise EmailConfigError(f"invalid SMTP_TLS_MODE {mode!r}")
        if mode == "none" and not is_loopback_host(host):
            raise EmailConfigError("SMTP_TLS_MODE='none' is refused for a non-loopback host")
        password = getattr(source, "SMTP_PASSWORD", "") or ""
        if hasattr(password, "get_secret_value"):
            password = password.get_secret_value()
        return cls(
            host=host,
            port=int(getattr(source, "SMTP_PORT", 587) or 587),
            user=str(getattr(source, "SMTP_USER", "") or ""),
            password=str(password),
            sender=str(
                getattr(source, "SMTP_FROM", "noreply@healthassistant.local")
                or "noreply@healthassistant.local"
            ),
            tls_mode=mode,
            ca_file=str(getattr(source, "SMTP_CA_FILE", "") or ""),
        )


def build_tls_context(config: SmtpConfig) -> ssl.SSLContext | None:
    """A verifying TLS context (``None`` for the loopback-only plaintext mode)."""
    if config.tls_mode == "none":
        return None
    try:
        context = ssl.create_default_context(cafile=config.ca_file or None)
    except (OSError, ssl.SSLError) as exc:
        raise EmailConfigError("could not load SMTP_CA_FILE") from exc
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


class EmailTransport(Protocol):
    """The seam the channel sends through (fake in tests, SMTP in production)."""

    def send(self, message: EmailMessage, config: SmtpConfig) -> None: ...


class SmtpTransport:
    """``smtplib`` transport: STARTTLS/SSL with certificate verification."""

    def send(self, message: EmailMessage, config: SmtpConfig) -> None:
        context = build_tls_context(config)
        if config.tls_mode == "ssl":
            client: smtplib.SMTP = smtplib.SMTP_SSL(
                config.host, config.port, timeout=config.timeout, context=context
            )
        else:
            client = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
        try:
            client.ehlo()
            if config.tls_mode == "starttls":
                client.starttls(context=context)
                client.ehlo()
            if config.user:
                client.login(config.user, config.password)
            client.send_message(message)
        finally:
            with contextlib.suppress(smtplib.SMTPException):
                client.quit()


def default_transport() -> EmailTransport:
    """The production transport (monkeypatched by tests to a local sink)."""
    return SmtpTransport()


def _frontend_url(settings_obj=None) -> str:
    source = settings_obj if settings_obj is not None else get_settings()
    return str(getattr(source, "FRONTEND_URL", "") or "http://localhost:3000").rstrip("/")


def _message(sender: str, recipient: str, subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain="healthassistant.local")
    message.set_content(body)
    return message


def build_invite_message(
    *,
    sender: str,
    recipient: str,
    invite_token: str,
    tenant_id: str,
    role: str,
    expires_days: int,
    frontend_url: str,
) -> EmailMessage:
    """An invitation with a single-use link (the token is the onboarding secret)."""
    link = (
        f"{frontend_url}/login?tenant_id={quote(str(tenant_id))}&invite_token={quote(invite_token)}"
    )
    body = (
        "You have been invited to Health Assistant.\n\n"
        f"Role: {role}\n"
        f"Accept the invitation by signing in here:\n{link}\n\n"
        f"This invitation expires in {expires_days} day(s).\n"
        "If you did not expect this message, you can ignore it.\n"
    )
    return _message(sender, recipient, "You are invited to Health Assistant", body)


def build_admin_reset_message(*, sender: str, recipient: str, frontend_url: str) -> EmailMessage:
    """A one-time security notice for an admin-initiated password reset.

    Deliberately carries no password and no token: the new credential is
    never sent by mail.
    """
    body = (
        "An administrator reset the password for your Health Assistant account.\n\n"
        f"Sign in here to continue:\n{frontend_url}/login\n\n"
        "If you did not expect this change, contact your administrator immediately.\n"
    )
    return _message(sender, recipient, "Your Health Assistant password was reset", body)


def build_backup_failure_message(*, sender: str, recipient: str, frontend_url: str) -> EmailMessage:
    """An operational alert for the C4 backup monitor (no clinical data)."""
    body = (
        "The scheduled backup for your Health Assistant instance did not complete.\n\n"
        f"Sign in to check the backup status:\n{frontend_url}/admin\n\n"
        "This message contains no patient data.\n"
    )
    return _message(sender, recipient, "Health Assistant backup failed", body)


def build_ops_alert_message(
    *, sender: str, recipient: str, subject: str, body: str, frontend_url: str
) -> EmailMessage:
    """A generic operational alert (5xx rate) with no clinical data.

    The subject is flattened to one line so a caller cannot inject headers.
    """
    safe_subject = " ".join((subject or "Health Assistant alert").split())
    content = (
        f"{body.strip()}\n\n"
        f"Sign in to the admin status surface:\n{frontend_url}/admin\n\n"
        "This message contains no patient data.\n"
    )
    return _message(sender, recipient, safe_subject, content)


def build_results_ready_message(*, sender: str, recipient: str, frontend_url: str) -> EmailMessage:
    """A PHI-free digest notice: new results exist, sign in to see them.

    No patient name, no value, no clinical detail — the content stays behind
    authentication.
    """
    body = (
        "New results are available in Health Assistant.\n\n"
        f"Sign in to view them:\n{frontend_url}/login\n"
    )
    return _message(sender, recipient, "New results are available", body)


def build_weekly_digest_message(
    *,
    sender: str,
    recipient: str,
    frontend_url: str,
    locale: str = "en",
) -> EmailMessage:
    """The weekly-digest notice (W2.0c / H36): sign-in only, never content.

    The digest itself (counts, upcoming doses/appointments) stays in the
    authenticated app. This message deliberately takes no summary argument:
    there is no way to leak a patient name, a medication or a value through it.
    """
    subject = t("notification.weekly_digest.email_subject", locale)
    body = t("notification.weekly_digest.email_body", locale, url=frontend_url)
    return _message(sender, recipient, subject, body)


class EmailChannel:
    """Sends the small set of transactional messages through one SMTP config."""

    def __init__(
        self,
        config: SmtpConfig | None,
        *,
        transport: EmailTransport | None = None,
        settings_obj=None,
    ) -> None:
        self._config = config
        self._transport = transport or default_transport()
        self._settings = settings_obj

    @classmethod
    def from_settings(cls, settings_obj=None) -> EmailChannel:
        """Resolve the channel from settings; ``configured`` is False with no host."""
        source = settings_obj if settings_obj is not None else get_settings()
        return cls(SmtpConfig.from_settings(source), settings_obj=source)

    @property
    def configured(self) -> bool:
        return self._config is not None

    def _require_config(self) -> SmtpConfig:
        if self._config is None:
            raise EmailNotConfigured("SMTP_HOST is not configured")
        return self._config

    async def send(self, message: EmailMessage) -> None:
        """Deliver ``message``, translating transport failures to typed errors."""
        if self._config is None:
            raise EmailNotConfigured("SMTP_HOST is not configured")
        try:
            await asyncio.to_thread(self._transport.send, message, self._config)
        except EmailError:
            raise
        except ssl.SSLCertVerificationError as exc:
            raise EmailTLSVerificationError("SMTP server certificate verification failed") from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailDeliveryError(f"SMTP delivery failed ({type(exc).__name__})") from exc

    async def send_invite(
        self,
        *,
        recipient: str,
        invite_token: str,
        tenant_id: str,
        role: str,
        expires_days: int,
    ) -> None:
        """Send an invitation email with the single-use onboarding link."""
        config = self._require_config()
        await self.send(
            build_invite_message(
                sender=config.sender,
                recipient=recipient,
                invite_token=invite_token,
                tenant_id=tenant_id,
                role=role,
                expires_days=expires_days,
                frontend_url=_frontend_url(self._settings),
            )
        )

    async def send_admin_reset(self, *, recipient: str) -> None:
        """Send the admin-reset security notice (no password, no token)."""
        config = self._require_config()
        await self.send(
            build_admin_reset_message(
                sender=config.sender,
                recipient=recipient,
                frontend_url=_frontend_url(self._settings),
            )
        )

    async def send_backup_failure(self, *, recipient: str) -> None:
        """Send the operational backup-failure alert."""
        config = self._require_config()
        await self.send(
            build_backup_failure_message(
                sender=config.sender,
                recipient=recipient,
                frontend_url=_frontend_url(self._settings),
            )
        )

    async def send_ops_alert(self, *, recipient: str, subject: str, message: str) -> None:
        """Send a generic ops alert (e.g. the 5xx rate threshold)."""
        config = self._require_config()
        await self.send(
            build_ops_alert_message(
                sender=config.sender,
                recipient=recipient,
                subject=subject,
                body=message,
                frontend_url=_frontend_url(self._settings),
            )
        )

    async def send_results_ready(self, *, recipient: str) -> None:
        """Send the PHI-free "new results — sign in" digest notice."""
        config = self._require_config()
        await self.send(
            build_results_ready_message(
                sender=config.sender,
                recipient=recipient,
                frontend_url=_frontend_url(self._settings),
            )
        )

    async def send_weekly_digest(self, *, recipient: str, locale: str = "en") -> None:
        """Send the PHI-free weekly-digest notice (default off, opt-in per user)."""
        config = self._require_config()
        await self.send(
            build_weekly_digest_message(
                sender=config.sender,
                recipient=recipient,
                frontend_url=_frontend_url(self._settings),
                locale=locale,
            )
        )
