"""Read-only mapping of the health account user to the family profile envelope.

Plan 85 / ADR-0081. Health has no ``user_profiles`` table: the envelope is a
projection of the ``users`` row. ``details`` is the product-owned escape hatch
and carries the home tenant and account role only — never patient, condition,
medication or document data (H6/D9).

``updatedAt`` is ``users.updated_at``, the broader account-row timestamp: it
can move on security events such as a failed login. Health has no narrower
profile row to give, so the UI documents it as the account-row time and never
implies a profile edit.

``timezone`` maps the account's stored IANA zone only when it satisfies the
family contract (``UTC`` or ``Area/City``); unset, invalid and alias values
(``GMT``/``EST``/``CET``) project as ``null``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from app.core.timezones import MAX_TIMEZONE_LENGTH, valid_timezone
from app.models.enums import Role
from app.models.user_model import UserModel
from app.schemas.user_profile import HealthProfileDetails, UserProfileEnvelope

# Mirrors ``timezone.pattern`` in contracts/user-profile.schema.json.
_TIMEZONE_PATTERN = re.compile(r"^(?:UTC|[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+)+)$")


def effective_display_name(user: UserModel) -> str:
    """Stored full name, else the email local part, truncated to 160.

    The envelope schema requires a non-empty ``displayName``; the fallback
    chain keeps it non-empty even when ``users.full_name`` is ``""``.
    """
    full_name = (user.full_name or "").strip()
    if full_name:
        return full_name[:160]
    email = (user.email or "").strip()
    local_part = email.split("@", 1)[0].strip()
    return (local_part or email or "user")[:160]


def envelope_timezone(raw: str | None) -> str | None:
    """Map a stored user timezone onto the envelope's contract field.

    Only ``UTC`` or a zoneinfo-backed ``Area/City`` name matching the vendored
    schema pattern within 64 characters is emitted; unknown names, fixed
    abbreviations/aliases (``GMT``, ``EST``, ``CET``), offsets and blank
    values become ``None`` instead of a schema-invalid envelope.
    """
    if not isinstance(raw, str):
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > MAX_TIMEZONE_LENGTH:
        return None
    zone = valid_timezone(candidate)
    if zone is None or len(zone) > MAX_TIMEZONE_LENGTH:
        return None
    if _TIMEZONE_PATTERN.fullmatch(zone) is None:
        return None
    return zone


def _role_value(user: UserModel) -> str:
    role = getattr(user, "role", None)
    return str(role.value if isinstance(role, Role) else role)


def build_user_profile_envelope(user: UserModel) -> UserProfileEnvelope:
    """Project an account user into the family envelope (health, schema 1)."""
    updated_at = user.updated_at or user.created_at or datetime.now(UTC)
    return UserProfileEnvelope(
        schemaVersion=1,
        userId=user.id,
        displayName=effective_display_name(user),
        fullName=user.full_name or "",
        email=user.email,
        avatarUrl=None,
        bio="",
        timezone=envelope_timezone(user.timezone),
        links=[],
        details=HealthProfileDetails(
            schemaVersion=1,
            product="health",
            tenantId=user.tenant_id,
            role=_role_value(user),
        ),
        updatedAt=updated_at,
    )
