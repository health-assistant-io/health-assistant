"""User schemas — identity-auth §5/§8/§12 shapes + Class S extensions."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.timezones import valid_timezone


def validate_password_bytes(value: str) -> str:
    """bcrypt only consumes the first 72 bytes; reject longer input (§7)."""
    if len(value.encode("utf-8")) > 72:
        raise ValueError("Password must be at most 72 bytes")
    return value


class PublicUser(BaseModel):
    """The contract's ``PublicUser`` (identity-auth §12).

    Exactly ``{id, email, full_name, is_admin, is_active}`` — never hashes,
    counters, or lockout timestamps. ``is_admin`` is derived from the
    Class S role enum (ADMIN/SYSTEM_ADMIN — §17 keeps the roles).
    """

    id: UUID
    email: str
    full_name: str = ""
    is_admin: bool = False
    is_active: bool = True


class UserBase(BaseModel):
    """Base user schema"""

    email: str
    role: str = Field(default="user", description="User role: admin, manager, or user")


class UserCreate(UserBase):
    """User creation schema"""

    email: EmailStr
    password: str = Field(..., min_length=10, max_length=100)
    full_name: str = Field(default="", max_length=200)
    tenant_id: UUID | None = None

    @field_validator("password")
    @classmethod
    def _password_within_bcrypt_limit(cls, value: str) -> str:
        return validate_password_bytes(value)


class PasswordChangeRequest(BaseModel):
    """Self-service password rotation (identity-auth §12)."""

    current_password: str = Field(..., min_length=1, max_length=100)
    new_password: str = Field(..., min_length=10, max_length=100)

    @field_validator("new_password")
    @classmethod
    def _password_within_bcrypt_limit(cls, value: str) -> str:
        return validate_password_bytes(value)


class SelfDeleteRequest(BaseModel):
    """Account erasure re-authentication (§12: access + password)."""

    password: str = Field(..., min_length=1, max_length=100)


class PasswordResetRequest(BaseModel):
    """Admin-initiated password reset (identity-auth §12)."""

    new_password: str = Field(..., min_length=10, max_length=100)

    @field_validator("new_password")
    @classmethod
    def _password_within_bcrypt_limit(cls, value: str) -> str:
        return validate_password_bytes(value)


class UserBulkUpdate(BaseModel):
    """Bounded bulk account update (plan 88b task 1).

    The hard server cap is 50 ids (the contract's ``bulk_max``); erasure is
    never a bulk action. At least one field must change, otherwise the row
    set is a no-op and the request is refused.
    """

    user_ids: list[UUID] = Field(..., min_length=1, max_length=50)
    role: str | None = Field(default=None, description="New role for every id.")
    is_active: bool | None = Field(default=None, description="Activate/deactivate every id.")

    @field_validator("user_ids")
    @classmethod
    def _no_duplicates(cls, value: list[UUID]) -> list[UUID]:
        if len(set(value)) != len(value):
            raise ValueError("user_ids must not contain duplicates")
        return value

    @model_validator(mode="after")
    def _requires_a_change(self) -> "UserBulkUpdate":
        if self.role is None and self.is_active is None:
            raise ValueError("provide role or is_active")
        return self


class UserUpdate(BaseModel):
    """User update schema"""

    email: EmailStr | None = None
    role: str | None = None
    settings: dict[str, Any] | None = None
    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        zone = valid_timezone(value)
        if zone is None:
            raise ValueError("timezone must be a valid IANA timezone name")
        return zone


class TimezoneUpdate(BaseModel):
    """Self-service body for ``PATCH /api/v1/me/timezone``."""

    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        zone = valid_timezone(value)
        if zone is None:
            raise ValueError("timezone must be a valid IANA timezone name")
        return zone


class UserResponse(PublicUser):
    """Contract ``PublicUser`` + the Class S product extensions.

    ``role`` (SYSTEM_ADMIN/ADMIN/MANAGER/USER) and ``tenant_id`` are the
    frozen §17 tenancy extensions; ``settings`` is the product row
    payload. ``mfa_enabled`` / ``mfa_enforced`` (plan 16 H5) expose the
    TOTP state for the settings + admin Users UIs — booleans only, never
    the secret or recovery hashes.
    """

    role: str = Field(default="user", description="User role: admin, manager, or user")
    tenant_id: UUID
    settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("settings", mode="before")
    @classmethod
    def _settings_not_none(cls, value: Any) -> Any:
        return {} if value is None else value
    timezone: str | None = Field(
        default=None, description="IANA zone for reminder wall-clock times."
    )
    mfa_enabled: bool = Field(
        default=False, description="MFA is active (TOTP or at least one passkey)."
    )
    mfa_enforced: bool = Field(default=False, description="An admin requires MFA.")
    passkey_count: int = Field(default=0, description="Active passkeys on the account.")

    model_config = ConfigDict(from_attributes=True, arbitrary_types_allowed=True)


class TokenData(BaseModel):
    """Schema for token payload data (identity-auth §8 claims).

    Standard claims: ``sub`` (user id — Class S also mirrors it in
    ``user_id``), ``email``, ``ver`` (``users.token_version``),
    ``auth_mode`` (local-boot | password | oidc | demo), ``token_kind``
    (session | refresh | api | invite | download), ``fid`` (the
    ``auth_sessions`` family id on session/refresh tokens).

    Switched-session claims (only present when a SYSTEM_ADMIN has used the
    tenant-switch surface to operate inside another tenant):
      * ``original_tenant_id`` — the admin's real tenant.
      * ``original_user_id``   — the admin's real user id.
      * ``switched``           — flag distinguishing a switched session.

    Federated authentication facts (OIDC sign-ins only, program 12C1):
      * ``amr``       — the IdP's asserted authentication methods (RFC 8176).
      * ``auth_time`` — when the IdP authenticated the user (epoch seconds).
    Both are evidence for step-up freshness (:mod:`app.services.auth.step_up`)
    and are dropped at refresh, so freshness decays with the sign-in.

    API-token claims (only present on OAuth2 client-credentials tokens issued
    for the FHIR facade — see ``docs/dev/api-layers.md``):
      * ``scope``      — space-separated SMART-on-FHIR scopes.
      * ``client_id``  — the OAuth client id.
      * ``aud`` / ``iss`` — JWT audience / issuer.

    All extra claims are optional so every kind still validates.
    """

    model_config = ConfigDict(extra="ignore")

    user_id: UUID | None = None
    tenant_id: UUID
    role: str = ""
    sub: str | None = None
    email: str | None = None
    ver: int | None = None
    auth_mode: str | None = None
    fid: str | None = None
    amr: list[str] | None = None
    auth_time: int | None = None
    client_id: str | None = None
    original_tenant_id: UUID | None = None
    original_user_id: UUID | None = None
    switched: bool = False
    # API-token claims (defaults keep session tokens valid).
    token_kind: str = "session"
    scope: str = ""
    aud: Any | None = None
    iss: str | None = None
    bound_patient_id: UUID | None = None
    # Scoped personal-access-token claims (ADR 0054 Phase 6, program 12C2B).
    # Present only on a resolved ``pat`` principal: ``pat_permissions`` is
    # already intersected with the owner's live role, and the patient scope
    # bounds every patient-scoped resource check.
    pat_id: str | None = None
    pat_prefix: str | None = None
    pat_permissions: list[str] | None = None
    pat_patient_scope: str | None = None
    pat_patient_ids: list[str] | None = None
    # Scoped integration/extension principal claims (ADR 0054 D8, Phase 13).
    # Present only on a resolved ``integration_principal`` bearer or service
    # actor: ``integration_permissions`` is already intersected with the
    # owner's live role and the manifest declaration; the patient scope bounds
    # every patient-scoped resource check exactly like a PAT.
    integration_principal_id: str | None = None
    integration_name: str | None = None
    integration_permissions: list[str] | None = None
    integration_patient_scope: str | None = None
    integration_patient_ids: list[str] | None = None

    @property
    def scope_set(self) -> set[str]:
        """SMART scopes parsed into a set (empty for session tokens)."""
        return {s for s in (self.scope or "").split() if s}


class UserInDB(UserResponse):
    """User in database schema"""

    password_hash: str
