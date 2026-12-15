"""Shared scope helpers for the AI-config and persona handlers (plan 87c §4.8).

The AI-config endpoints and the persona routers both accept a target scope and
optional owner ids, then must prove the caller may act on that layer. The
helpers live here so the two surfaces share one reviewed answer instead of two
near-copies; the route gate already decides *whether* the caller may reach the
surface, these decide *which rows* the surface may touch.

``system_admin_user_read`` is the plan-87c switch: personas are private prompt
text, so a SYSTEM_ADMIN gets no read/write reach into a user-scope row through
the normal admin surface. AI-config keeps the historical default (a system
admin may inspect any layer); the persona routers pass ``False``.

Errors are typed (``403`` with ``{"code": "forbidden_scope", ...}``) so the SPA
can tell an authorization denial from a validation failure without parsing
English.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status

from app.models.enums import AIScope, Role
from app.schemas.user import TokenData

FORBIDDEN_SCOPE = "forbidden_scope"


def _forbidden(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": code, "message": message},
    )


def _same(left: object, right: object) -> bool:
    return left is not None and right is not None and str(left) == str(right)


def check_scope_access(
    scope: AIScope | str,
    current_user: TokenData,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    *,
    system_admin_user_read: bool = True,
    allow_manager_tenant: bool = False,
) -> None:
    """Verify the caller may act on a configuration/persona scope layer."""
    normalized = str(scope).lower()
    is_system_admin = current_user.role == Role.SYSTEM_ADMIN.value

    if normalized == "system":
        if not is_system_admin:
            raise _forbidden(
                FORBIDDEN_SCOPE, "Only system admins can manage system configuration"
            )
        return

    if normalized == "tenant":
        allowed = {Role.SYSTEM_ADMIN.value, Role.ADMIN.value}
        if allow_manager_tenant:
            allowed.add(Role.MANAGER.value)
        if current_user.role not in allowed:
            raise _forbidden(
                FORBIDDEN_SCOPE, "Only admins can manage tenant configuration"
            )
        if (
            current_user.role != Role.SYSTEM_ADMIN.value
            and not _same(tenant_id, current_user.tenant_id)
        ):
            raise _forbidden(
                FORBIDDEN_SCOPE, "Cannot manage configuration for another tenant"
            )
        return

    if normalized == "user":
        owned = _same(user_id, current_user.user_id)
        if owned:
            return
        if system_admin_user_read and is_system_admin:
            return
        raise _forbidden(
            FORBIDDEN_SCOPE, "Not authorized to manage this user's configuration"
        )


def check_requested_scope(
    current_user: TokenData,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    *,
    system_admin_user_read: bool = True,
) -> None:
    """Refuse a caller-supplied read target outside the caller's authority.

    Resolution/list endpoints accept ``tenant_id``/``user_id`` to read a
    broader layer's configuration. Without this guard those query parameters
    resolve another tenant's or another user's rows. System admins may inspect
    any tenant layer; with ``system_admin_user_read=False`` they still may not
    read a user's private persona. Tenant admins their own tenant; every other
    role only its own tenant and user.
    """
    is_system_admin = current_user.role == Role.SYSTEM_ADMIN.value
    if (
        tenant_id is not None
        and not is_system_admin
        and not _same(tenant_id, current_user.tenant_id)
    ):
        raise _forbidden(FORBIDDEN_SCOPE, "Cannot read configuration for another tenant")
    if (
        user_id is not None
        and not _same(user_id, current_user.user_id)
        and not (system_admin_user_read and is_system_admin)
    ):
        raise _forbidden(
            FORBIDDEN_SCOPE,
            "Not authorized to read this user's configuration",
        )


__all__ = [
    "FORBIDDEN_SCOPE",
    "check_requested_scope",
    "check_scope_access",
]
