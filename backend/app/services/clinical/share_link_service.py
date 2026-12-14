"""Share-link service: snapshot creation, hashed credentials and lockout.

The public page is a **frozen snapshot**. :func:`create_share_link` renders the
summary once with :func:`get_or_render_visit_summary` and stores the resulting
HTML on the row; :func:`serve_snapshot` returns those stored bytes verbatim, so
a later record write cannot change an already-shared page.

Credentials:

* token — 32 bytes of ``secrets.token_urlsafe``; only ``sha256(token)`` is
  stored, and the created URL carries the token in the fragment.
* passcode — 6 or 8 digits generated server-side; only a bcrypt hash (a slow
  KDF) is stored, and the plaintext is returned exactly once.

Lockout is a Postgres counter on the row: 5 failures in the current hour and 20
in the link's lifetime, then ``locked_until`` (15 minutes). Every read/update
takes a row lock, so concurrent attempts cannot race past the cap, and the cap
does not weaken when the attacker rotates source IPs.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import anyio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import ValidationError
from app.core.security import get_password_hash, verify_password
from app.models.fhir.patient import Patient
from app.models.share_link import ShareLink, ShareLinkStatus
from app.models.user_model import UserModel
from app.services.audit.audit_service import log_audit_action
from app.services.clinical.visit_summary_renderer import render_share_snapshot
from app.services.clinical.visit_summary_service import (
    MAX_SUMMARY_WINDOW,
    build_visit_summary,
    get_or_render_visit_summary,
    normalize_summary_since,
)

DEFAULT_EXPIRY_DAYS = 7
MAX_EXPIRY_DAYS = 30
PASSCODE_LENGTHS = (6, 8)
DEFAULT_PASSCODE_LENGTH = 6

LIFETIME_ATTEMPT_CAP = 20
WINDOW_ATTEMPT_CAP = 5
WINDOW_SECONDS = 60 * 60
LOCKOUT_MINUTES = 15

SHARE_COOKIE_NAME = "__Host-ha_share"
#: The cookie is a bearer credential for one link: keep it short-lived.
SHARE_COOKIE_TTL_SECONDS = 10 * 60
#: Domain-separated from the session/JWT key: a share cookie can never verify
#: as a session token, and vice versa.
_SHARE_COOKIE_LABEL = b"health-assistant:share-cookie:v1"
#: bcrypt is CPU-bound. Cap concurrent checks below the DB pool size so a
#: flood of guesses cannot occupy every pool slot (the DB session is closed
#: before this limiter is entered).
_BCRYPT_LIMITER = anyio.CapacityLimiter(max(2, settings.DATABASE_POOL_SIZE // 2))

#: Fixed, PHI-free lockout notice.
LOCKED_NOTIFICATION_CODE = "share_link_locked"
LOCKED_NOTIFICATION_TITLE = "Security notice"
LOCKED_NOTIFICATION_BODY = "A shared link was locked after too many wrong codes"


class ShareUnavailableError(Exception):
    """Unknown, expired or revoked token — the caller renders the gone page."""


class ShareLockedError(Exception):
    """The link is inside its lockout window."""

    def __init__(self, minutes: int) -> None:
        super().__init__("share link locked")
        self.minutes = minutes


class SharePasscodeError(Exception):
    """The submitted passcode did not match."""

    def __init__(self, tries_left: int) -> None:
        super().__init__("share passcode mismatch")
        self.tries_left = tries_left


@dataclass(frozen=True)
class CreatedShareLink:
    link: ShareLink
    url: str
    passcode: str
    since: str
    locale: str


@dataclass(frozen=True)
class AttemptOutcome:
    ok: bool
    locked: bool
    tries_left: int
    lockout_minutes: int


def _utcnow(now: dt.datetime | None = None) -> dt.datetime:
    return now or dt.datetime.now(dt.UTC)


def _display_name(name: object) -> str | None:
    if isinstance(name, list):
        name = name[0] if name else None
    if isinstance(name, dict):
        given = " ".join(name.get("given") or [])
        family = name.get("family") or ""
        return f"{given} {family}".strip() or (name.get("text") or None)
    if isinstance(name, str):
        return name or None
    return None


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _generate_passcode(length: int) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(length))


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def _base_url() -> str:
    return (settings.APP_URL or "").rstrip("/")


def _unreachable_origin_reason(base: str) -> str | None:
    """Why a share link minted against ``base`` could never be opened, or None.

    A share link exists to be opened on someone else's device, so an origin only
    this host can resolve hands the clinician a dead end — and the failure is
    discovered by the recipient, not the operator. Refuse instead (observed
    2026-12-14: ``APP_URL=http://localhost`` produced links that opened nowhere).
    """
    if not base:
        return "APP_URL is not configured"
    try:
        host = (urlsplit(base).hostname or "").lower()
    except ValueError:
        return f"APP_URL is not a valid URL ({base!r})"
    if not host:
        return f"APP_URL has no host ({base!r})"
    if host in _LOOPBACK_HOSTS:
        return (
            f"APP_URL points at {host}, which only this machine can reach; "
            "share links are opened on other devices"
        )
    return None


def share_url(token: str) -> str:
    """The creation URL — token in the fragment, never the path/query."""
    return f"{_base_url()}/share#{token}"


def _cookie_secret() -> bytes:
    root = settings.HA_SESSION_KEY or settings.HA_DATA_KEY
    if not root:
        raise RuntimeError("share-cookie key unavailable: HA_SESSION_KEY is not configured")
    return hmac.new(root.encode("utf-8"), _SHARE_COOKIE_LABEL, hashlib.sha256).digest()


def make_share_cookie(link: ShareLink, *, now: dt.datetime | None = None) -> str:
    """A signed, link-bound bearer cookie for the short verified window."""
    expires = int((_utcnow(now) + dt.timedelta(seconds=SHARE_COOKIE_TTL_SECONDS)).timestamp())
    message = f"{link.id}:{expires}:{link.token_hash}".encode()
    signature = hmac.new(_cookie_secret(), message, hashlib.sha256).hexdigest()
    return f"{link.id}:{expires}:{signature}"


def cookie_matches(link: ShareLink, value: str | None, *, now: dt.datetime | None = None) -> bool:
    """Constant-time check that a cookie was minted for this link and is fresh."""
    if not value:
        return False
    parts = value.split(":")
    if len(parts) != 3:
        return False
    link_id, raw_expires, presented = parts
    try:
        expires = int(raw_expires)
    except ValueError:
        return False
    if expires < int(_utcnow(now).timestamp()):
        return False
    if link_id != str(link.id):
        return False
    message = f"{link.id}:{expires}:{link.token_hash}".encode()
    expected = hmac.new(_cookie_secret(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, presented)


def status_label(link: ShareLink, *, now: dt.datetime | None = None) -> str:
    """One status word for the owner's list (active/expired/revoked/locked)."""
    moment = _utcnow(now)
    if link.status == ShareLinkStatus.REVOKED:
        return "revoked"
    if link.expires_at <= moment:
        return "expired"
    if link.locked_until is not None and link.locked_until > moment:
        return "locked"
    return "active"


def link_summary(link: ShareLink, *, now: dt.datetime | None = None) -> dict[str, Any]:
    """The owner-facing list row: dates and status only."""
    return {
        "id": str(link.id),
        "created_at": link.created_at.isoformat() if link.created_at else None,
        "expires_at": link.expires_at.isoformat() if link.expires_at else None,
        "status": status_label(link, now=now),
    }


async def create_share_link(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    patient_id: UUID,
    created_by_user_id: UUID | None,
    created_by_integration_id: UUID | None,
    expiry_days: int = DEFAULT_EXPIRY_DAYS,
    passcode_length: int = DEFAULT_PASSCODE_LENGTH,
    since: dt.date | dt.datetime | str | None = None,
    locale: str = "en",
    now: dt.datetime | None = None,
) -> CreatedShareLink:
    """Render and freeze one summary snapshot; return the one-time credentials."""
    # Deployment guard, not a test concern: the suite runs with the default
    # loopback APP_URL and mints links for assertions, not for a clinician.
    if settings.HA_APP_ENV not in {"test"}:
        unreachable = _unreachable_origin_reason(_base_url())
        if unreachable is not None:
            raise ValidationError(
                f"Cannot create a share link: {unreachable}. Set APP_URL to the "
                "address other devices use to open this instance."
            )
    if not isinstance(expiry_days, int) or not 1 <= expiry_days <= MAX_EXPIRY_DAYS:
        raise ValidationError(f"expiry_days must be between 1 and {MAX_EXPIRY_DAYS}")
    if passcode_length not in PASSCODE_LENGTHS:
        raise ValidationError("passcode_length must be 6 or 8")

    moment = _utcnow(now)
    patient = (
        await db.execute(
            select(Patient).where(
                Patient.id == patient_id,
                Patient.tenant_id == tenant_id,
                Patient.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if patient is None:
        raise ValidationError("Patient not found")

    since_value = (
        normalize_summary_since(since, now=moment)
        if since is not None
        else moment.date() - MAX_SUMMARY_WINDOW
    )
    since_iso = since_value.isoformat()
    # The artifact is the whole summary, never a caller-selected subset. On a
    # cache miss the service returns the exact payload that fed the HTML.
    _content, payload = await get_or_render_visit_summary(
        db,
        tenant_id=tenant_id,
        patient_id=patient_id,
        since=since_iso,
        render_format="html",
        now=moment,
    )
    if payload is None:
        payload = await build_visit_summary(
            db, tenant_id=tenant_id, patient_id=patient_id, since=since_iso, now=moment
        )

    expires_at = moment + dt.timedelta(days=expiry_days)
    token = secrets.token_urlsafe(32)
    passcode = _generate_passcode(passcode_length)
    snapshot_html = render_share_snapshot(
        payload,
        expires_at=expires_at,
        patient_name=_display_name(patient.name),
        locale=locale,
    )

    link = ShareLink(
        tenant_id=tenant_id,
        patient_id=patient_id,
        token_hash=_hash_token(token),
        passcode_hash=await anyio.to_thread.run_sync(
            get_password_hash, passcode, limiter=_BCRYPT_LIMITER
        ),
        passcode_length=passcode_length,
        expires_at=expires_at,
        status=ShareLinkStatus.ACTIVE,
        created_by_user_id=created_by_user_id,
        created_by_integration_id=created_by_integration_id,
        snapshot_html=snapshot_html,
        max_attempts=LIFETIME_ATTEMPT_CAP,
        attempt_count=0,
        window_started_at=moment,
        window_attempts=0,
    )
    db.add(link)
    await db.flush()

    await log_audit_action(
        tenant_id=tenant_id,
        user_id=created_by_user_id,
        action="share_link_create",
        resource_type="share_link",
        resource_id=link.id,
        new_value={"expires_at": expires_at.isoformat(), "status": "active"},
        required=True,
        session=db,
    )
    return CreatedShareLink(
        link=link, url=share_url(token), passcode=passcode, since=since_iso, locale=locale
    )


async def list_share_links(
    db: AsyncSession, *, tenant_id: UUID, patient_id: UUID
) -> list[ShareLink]:
    rows = (
        (
            await db.execute(
                select(ShareLink)
                .where(
                    ShareLink.tenant_id == tenant_id,
                    ShareLink.patient_id == patient_id,
                )
                .order_by(ShareLink.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def revoke_share_link(
    db: AsyncSession,
    *,
    link: ShareLink,
    revoked_by_user_id: UUID | None,
    now: dt.datetime | None = None,
) -> ShareLink:
    """Revoke immediately; idempotent and audited once."""
    if link.status != ShareLinkStatus.REVOKED:
        link.status = ShareLinkStatus.REVOKED
        link.revoked_at = _utcnow(now)
        # PHI is erased with the revocation; the metadata row remains so the
        # owner still sees the link's status.
        link.snapshot_html = None
        await log_audit_action(
            tenant_id=link.tenant_id,
            user_id=revoked_by_user_id,
            action="share_link_revoke",
            resource_type="share_link",
            resource_id=link.id,
            new_value={"status": "revoked"},
            required=True,
            session=db,
        )
        await db.flush()
    return link


async def revoke_share_links_for_integration(
    db: AsyncSession,
    *,
    integration_id: UUID,
    tenant_id: UUID | None = None,
    now: dt.datetime | None = None,
) -> int:
    """Revoke every live link minted by an integration, in the caller's transaction.

    Used by the delete/disable/auth-failure paths, before the integration row
    changes, so a copied bridge secret cannot keep a PHI link alive.
    """
    clauses = [
        ShareLink.created_by_integration_id == integration_id,
        ShareLink.status == ShareLinkStatus.ACTIVE,
    ]
    if tenant_id is not None:
        clauses.append(ShareLink.tenant_id == tenant_id)
    result = await db.execute(
        update(ShareLink)
        .where(*clauses)
        .values(
            status=ShareLinkStatus.REVOKED,
            revoked_at=_utcnow(now),
            snapshot_html=None,
            updated_at=_utcnow(now),
        )
    )
    return int(result.rowcount or 0)


async def clear_expired_share_link_snapshots(
    db: AsyncSession, *, now: dt.datetime | None = None
) -> int:
    """Erase PHI from expired snapshots; keep the metadata row for the list.

    Runs hourly from the worker and is safe to re-run: only rows that still
    carry a body are updated.
    """
    result = await db.execute(
        update(ShareLink)
        .where(
            ShareLink.expires_at <= _utcnow(now),
            ShareLink.snapshot_html.is_not(None),
        )
        .values(snapshot_html=None, updated_at=_utcnow(now))
    )
    return int(result.rowcount or 0)


async def load_link_by_token(
    db: AsyncSession,
    *,
    token: str,
    now: dt.datetime | None = None,
    for_update: bool = False,
) -> ShareLink | None:
    """Look up by hash; returns the row even when expired/revoked (caller checks)."""
    stmt = select(ShareLink).where(ShareLink.token_hash == _hash_token(token))
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def load_link_by_id(
    db: AsyncSession, *, link_id: UUID, for_update: bool = False
) -> ShareLink | None:
    stmt = select(ShareLink).where(ShareLink.id == link_id)
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


def is_live(link: ShareLink | None, *, now: dt.datetime | None = None) -> bool:
    if link is None:
        return False
    moment = _utcnow(now)
    return (
        link.status == ShareLinkStatus.ACTIVE
        and link.expires_at > moment
        and (link.locked_until is None or link.locked_until <= moment)
    )


def locked_for_minutes(link: ShareLink, *, now: dt.datetime | None = None) -> int:
    if link.locked_until is None:
        return 0
    remaining = link.locked_until - _utcnow(now)
    if remaining.total_seconds() <= 0:
        return 0
    return max(1, int((remaining.total_seconds() + 59) // 60))


def serve_snapshot(link: ShareLink) -> str | None:
    """The frozen bytes stored at creation — no re-render, no clinical read."""
    return link.snapshot_html


async def check_passcode(passcode: str, passcode_hash: str) -> bool:
    """bcrypt off the event loop and below the DB-pool-sized concurrency cap."""
    return await anyio.to_thread.run_sync(
        verify_password, passcode, passcode_hash, limiter=_BCRYPT_LIMITER
    )


async def spend_dummy_check(passcode: str) -> None:
    """Uniform timing for an unknown/dead token, without holding a DB session."""
    from app.core.security import _dummy_hash

    await anyio.to_thread.run_sync(
        verify_password, passcode, _dummy_hash(), limiter=_BCRYPT_LIMITER
    )


async def record_attempt(
    db: AsyncSession,
    *,
    link_id: UUID,
    matched: bool,
    now: dt.datetime | None = None,
) -> tuple[ShareLink, AttemptOutcome]:
    """Apply one already-verified attempt in a short transaction.

    The caller opens the session only here: no connection is held across the
    bcrypt wait. The row lock (``SELECT ... FOR UPDATE``) serialises concurrent
    attempts so the 5-per-hour and 20-lifetime caps cannot be raced.
    """
    moment = _utcnow(now)
    row = await load_link_by_id(db, link_id=link_id, for_update=True)
    if row is None:
        raise ShareUnavailableError()
    locked = locked_for_minutes(row, now=moment)
    if locked:
        raise ShareLockedError(locked)
    if row.status != ShareLinkStatus.ACTIVE or row.expires_at <= moment:
        raise ShareUnavailableError()

    if matched:
        await log_audit_action(
            tenant_id=row.tenant_id,
            user_id=None,
            action="share_link_access",
            resource_type="share_link",
            resource_id=row.id,
            outcome="ok",
            session=db,
        )
        await db.flush()
        return row, AttemptOutcome(
            ok=True, locked=False, tries_left=WINDOW_ATTEMPT_CAP, lockout_minutes=LOCKOUT_MINUTES
        )

    if (moment - row.window_started_at).total_seconds() >= WINDOW_SECONDS:
        row.window_started_at = moment
        row.window_attempts = 0
    row.window_attempts += 1
    row.attempt_count += 1
    hit_window = row.window_attempts >= WINDOW_ATTEMPT_CAP
    hit_lifetime = row.attempt_count >= row.max_attempts
    if hit_window or hit_lifetime:
        row.locked_until = moment + dt.timedelta(minutes=LOCKOUT_MINUTES)

    await log_audit_action(
        tenant_id=row.tenant_id,
        user_id=None,
        action="share_link_access",
        resource_type="share_link",
        resource_id=row.id,
        outcome="denied",
        new_value={"tries_left": max(0, WINDOW_ATTEMPT_CAP - row.window_attempts)},
        session=db,
    )
    await db.flush()
    return row, AttemptOutcome(
        ok=False,
        locked=hit_window or hit_lifetime,
        tries_left=max(0, WINDOW_ATTEMPT_CAP - row.window_attempts),
        lockout_minutes=LOCKOUT_MINUTES,
    )


async def notify_owner_link_locked(
    *, tenant_id: UUID, patient_id: UUID, link_id: UUID
) -> None:
    """Fixed, PHI-free security notice to the patient's owner (best effort)."""
    from app.core.database import AsyncSessionLocal
    from app.models.enums import (
        NotificationCategory,
        NotificationSeverity,
        NotificationSource,
        NotificationType,
    )
    from app.services.notifications.notification_service import emit

    try:
        async with AsyncSessionLocal() as db:
            owner_id = (
                await db.execute(
                    select(Patient.user_id)
                    .join(UserModel, UserModel.id == Patient.user_id)
                    .where(
                        Patient.id == patient_id,
                        Patient.tenant_id == tenant_id,
                        UserModel.tenant_id == tenant_id,
                    )
                )
            ).scalar_one_or_none()
        if owner_id is None:
            return
        await emit(
            source=NotificationSource.SYSTEM,
            type=NotificationType.SECURITY_EVENT,
            category=NotificationCategory.SECURITY,
            severity=NotificationSeverity.WARNING,
            title=LOCKED_NOTIFICATION_TITLE,
            body=LOCKED_NOTIFICATION_BODY,
            tenant_id=tenant_id,
            patient_id=patient_id,
            targets=[{"kind": "USER", "id": str(owner_id)}],
            payload={
                "code": LOCKED_NOTIFICATION_CODE,
                "subject": "share_link",
                "share_link_id": str(link_id),
            },
            source_ref={"code": LOCKED_NOTIFICATION_CODE, "subject": "share_link"},
            dedup_key=f"share_link_locked:{link_id}",
            dedup_ttl_seconds=300,
        )
    except Exception:
        # A failed notice must never turn a wrong passcode into a 500.
        return


__all__ = [
    "DEFAULT_EXPIRY_DAYS",
    "DEFAULT_PASSCODE_LENGTH",
    "LIFETIME_ATTEMPT_CAP",
    "LOCKOUT_MINUTES",
    "MAX_EXPIRY_DAYS",
    "PASSCODE_LENGTHS",
    "SHARE_COOKIE_NAME",
    "SHARE_COOKIE_TTL_SECONDS",
    "WINDOW_ATTEMPT_CAP",
    "AttemptOutcome",
    "CreatedShareLink",
    "ShareLockedError",
    "SharePasscodeError",
    "ShareUnavailableError",
    "check_passcode",
    "clear_expired_share_link_snapshots",
    "cookie_matches",
    "create_share_link",
    "is_live",
    "link_summary",
    "list_share_links",
    "load_link_by_id",
    "load_link_by_token",
    "locked_for_minutes",
    "make_share_cookie",
    "notify_owner_link_locked",
    "record_attempt",
    "revoke_share_link",
    "revoke_share_links_for_integration",
    "serve_snapshot",
    "share_url",
    "spend_dummy_check",
    "status_label",
]
