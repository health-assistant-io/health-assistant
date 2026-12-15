"""Read-only mapping of the health account user to the family profile envelope.

Plan 85 / ADR-0081. Health has no ``user_profiles`` table: the envelope is a
projection of the ``users`` row. ``details`` is the product-owned escape hatch
and carries the home tenant and account role only — never patient, condition,
medication or document data (H6/D9).

``updatedAt`` is ``users.updated_at``, the broader account-row timestamp: it
can move on security events such as a failed login. Health has no narrower
profile row to give, so the UI documents it as the account-row time and never
implies a profile edit.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.models.enums import Role
from app.models.user_model import UserModel
from app.schemas.user_profile import HealthProfileDetails, UserProfileEnvelope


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
        timezone=None,
        links=[],
        details=HealthProfileDetails(
            schemaVersion=1,
            product="health",
            tenantId=user.tenant_id,
            role=_role_value(user),
        ),
        updatedAt=updated_at,
    )
