"""Tenant/system tool-policy ceiling (plan 87c §4.6.3 / Q3).

``ai_tool_policy_sets`` is the per-scope ceiling; ``ai_tool_policies`` holds
the locked allow/deny rows the resolver reads. User pages only *read* locked
rows ("Managed by your organization"); tenant/system admins edit the ceiling.
The resolver is the vendored ``contracts/personas/policy.py`` — these tables
supply its ``scope_policies`` input and never grant a tool the caller lacks.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.models.base import Base, UUIDMixin
from app.models.persona_enums import (
    AllowlistMode,
    PersonaScope,
    ToolDecision,
    persona_enum,
)

_SCOPE_CHECK = "scope IN ('system', 'tenant', 'user')"
_SCOPE_OWNER_CHECK = (
    "(scope = 'system' AND tenant_id IS NULL AND user_id IS NULL) "
    "OR (scope = 'tenant' AND tenant_id IS NOT NULL AND user_id IS NULL) "
    "OR (scope = 'user' AND tenant_id IS NOT NULL AND user_id IS NOT NULL)"
)


class AIToolPolicySet(Base, UUIDMixin):
    """One tool-ceiling row per scope owner (partial uniques enforce one)."""

    __tablename__ = "ai_tool_policy_sets"
    __table_args__ = (
        CheckConstraint(_SCOPE_CHECK, name="scope_allowed"),
        CheckConstraint(_SCOPE_OWNER_CHECK, name="scope_owner_shape"),
        CheckConstraint(
            "allowlist_mode IN ('open', 'closed')",
            name="allowlist_mode_allowed",
        ),
        Index(
            "uq_ai_tool_policy_sets_user",
            "user_id",
            unique=True,
            postgresql_where=text("scope = 'user'"),
        ),
        Index(
            "uq_ai_tool_policy_sets_tenant",
            "tenant_id",
            unique=True,
            postgresql_where=text("scope = 'tenant'"),
        ),
        Index(
            "uq_ai_tool_policy_sets_system",
            "scope",
            unique=True,
            postgresql_where=text("scope = 'system'"),
        ),
    )

    scope = Column(persona_enum(PersonaScope, 10), nullable=False)
    tenant_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=True,
    )
    user_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    allowlist_mode = Column(
        persona_enum(AllowlistMode, 10), nullable=False, server_default=text("'open'")
    )
    updated_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class AIToolPolicy(Base, UUIDMixin):
    """One locked allow/deny row inside a tool-policy set."""

    __tablename__ = "ai_tool_policies"
    __table_args__ = (
        UniqueConstraint(
            "policy_set_id",
            "tool_key",
            name="uq_ai_tool_policies_policy_set_id_tool_key",
        ),
        CheckConstraint("decision IN ('allow', 'deny')", name="decision_allowed"),
    )

    policy_set_id = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("ai_tool_policy_sets.id", ondelete="CASCADE"),
        nullable=False,
    )
    tool_key = Column(String(128), nullable=False)
    decision = Column(persona_enum(ToolDecision, 10), nullable=False)
    locked = Column(Boolean, nullable=False, server_default=text("false"))
    # Reserved tool-config binding; tools.* owns the profile rows, so this is
    # a plain UUID (no cross-lane FK), exactly like the policy contract.
    config_profile_id = Column(PG_UUID(as_uuid=True), nullable=True)
    updated_by = Column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
