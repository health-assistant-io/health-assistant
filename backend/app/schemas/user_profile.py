"""Family user-profile envelope (schema 1) — health's read-only projection.

Plan 85 / ADR-0081. The envelope is a wire-level projection of the signed-in
account, not a shared table. Health has no ``user_profiles`` row; the common
fields come from the ``users`` identity row and ``details`` carries the
product-owned account context (home tenant + role) only — never patient,
condition, medication or document data (H6/D9).

The envelope is camelCase on the wire because the family contract names the
fields that way (plan §3.4); the rest of the health API keeps snake_case.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class UserProfileLink(BaseModel):
    """One ordered profile link (always empty for health in v1)."""

    kind: str
    url: str
    label: str = ""


class HealthProfileDetails(BaseModel):
    """Health's product-owned ``details`` document.

    Open by contract: the family schema fixes only ``schemaVersion`` and
    ``product``; health adds the home ``tenantId`` and the account ``role``
    and nothing else.
    """

    model_config = ConfigDict(extra="allow")

    schemaVersion: int = Field(default=1, ge=1)
    product: str = "health"
    tenantId: UUID
    role: str


class UserProfileEnvelope(BaseModel):
    """The closed family envelope (schema 1), camelCase on the wire."""

    schemaVersion: int = Field(default=1, ge=1)
    userId: UUID
    displayName: str = Field(min_length=1, max_length=160)
    fullName: str = Field(default="", max_length=200)
    email: str = Field(min_length=3, max_length=320)
    avatarUrl: str | None = Field(default=None, max_length=500)
    bio: str = Field(default="", max_length=2000)
    timezone: str | None = Field(default=None, max_length=64)
    links: list[UserProfileLink] = Field(default_factory=list)
    details: HealthProfileDetails
    updatedAt: datetime
