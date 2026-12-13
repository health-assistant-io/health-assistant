import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import rate_limit
from app.core.security import (
    RoleChecker,
    get_current_user,
    get_password_hash,
    verify_password,
)
from app.models.enums import ErasureSubjectType, Role
from app.models.user_model import UserModel
from app.schemas.user import (
    PasswordResetRequest,
    SelfDeleteRequest,
    TokenData,
    UserBulkUpdate,
    UserCreate,
    UserResponse,
)
from app.services.audit.audit_service import log_audit_action
from app.services.auth import passkeys, step_up
from app.services.data_lifecycle.erasure import ErasureError, resolve_subject, run_erasure
from app.services.notifications.email_channel import EmailChannel, EmailError
from app.services.tenancy.user_service import (
    bump_token_version,
    create_user,
    get_user_by_email,
    get_user_by_id,
    home_tenant_id_for_lookup,
    reset_login_failures,
    set_login_failures,
    update_user,
)

#: `GET`/`DELETE /users/me` — the one-release identity aliases of `/me`.
router = APIRouter(prefix="/users", tags=["users"])
logger = logging.getLogger(__name__)

_ADMIN_SCOPES = frozenset({"tenant", "system"})


def _switched(current_user: TokenData) -> bool:
    return bool(getattr(current_user, "switched", False))


def _scope_tenant_filter(scope: str, current_user: TokenData) -> UUID | None:
    """The tenant filter an admin operation runs inside for its router scope.

    A tenant-scoped router always stays inside the caller's current tenant. A
    system-scoped router reaches every tenant for an unscoped SYSTEM_ADMIN, but
    a switched SYSTEM_ADMIN stays inside the tenant it switched into.
    """
    if scope == "tenant" or _switched(current_user):
        return current_user.tenant_id
    return None


def _check_requested_tenant(
    scope: str, requested: UUID | None, current_user: TokenData
) -> None:
    """Hidden-404 a tenant query that reaches outside the router's reach."""
    if requested is None:
        return
    if scope == "system" and not _switched(current_user):
        return
    if str(requested) != str(current_user.tenant_id):
        raise HTTPException(status_code=404, detail="Tenant not found")


async def _factor_aware_shape(user, passkey_count: int | None = None) -> UserResponse:
    """Serialise a user with factor-aware MFA flags (TOTP OR passkey)."""
    count = (
        passkey_count
        if passkey_count is not None
        else (await passkeys.count_active_by_user([user.id])).get(user.id, 0)
    )
    return UserResponse.model_validate(user).model_copy(
        update={
            "mfa_enabled": bool(getattr(user, "mfa_secret_enc", None)) or count > 0,
            "passkey_count": count,
        }
    )


def _user_snapshot(user) -> dict[str, Any] | None:
    """The audit-relevant fields of a user row (§17 admin-action diffs)."""
    if user is None:
        return None
    role = getattr(user, "role", None)
    return {
        "email": getattr(user, "email", None),
        "role": getattr(role, "value", role),
        "is_active": bool(getattr(user, "is_active", True)),
        "tenant_id": str(user.tenant_id) if user.tenant_id else None,
    }


async def _lock_active_admins(
    db: AsyncSession, *, tenant_id: UUID | None, role: str
) -> list[UserModel]:
    """Lock the active admin rows so a concurrent demotion cannot race.

    ``SELECT … FOR UPDATE`` is the transactional half of the last-admin
    guard (plan 88b §4.2): two mutual demotions serialize and the second
    re-counts the committed state, so at least one admin always survives.
    """
    stmt = select(UserModel).where(UserModel.role == role, UserModel.is_active.is_(True))
    if tenant_id is not None:
        stmt = stmt.where(UserModel.tenant_id == tenant_id)
    return list((await db.execute(stmt.with_for_update())).scalars().all())


async def _ensure_not_last_admin(
    db: AsyncSession,
    *,
    before: UserModel,
    new_role: str | None = None,
    new_active: bool | None = None,
) -> None:
    """Refuse demoting/deactivating the last active tenant or system admin."""
    prior_role = getattr(before.role, "value", before.role)
    resulting_active = before.is_active if new_active is None else new_active
    if prior_role == Role.ADMIN.value and (
        (new_role is not None and new_role != Role.ADMIN.value) or not resulting_active
    ):
        admins = await _lock_active_admins(db, tenant_id=before.tenant_id, role=Role.ADMIN.value)
        if not any(row.id != before.id for row in admins):
            raise HTTPException(
                status_code=409,
                detail="The last tenant ADMIN cannot be demoted or deactivated.",
            )
    if prior_role == Role.SYSTEM_ADMIN.value and (
        (new_role is not None and new_role != Role.SYSTEM_ADMIN.value) or not resulting_active
    ):
        admins = await _lock_active_admins(db, tenant_id=None, role=Role.SYSTEM_ADMIN.value)
        if not any(row.id != before.id for row in admins):
            raise HTTPException(
                status_code=409,
                detail="The last SYSTEM_ADMIN cannot be demoted or deactivated.",
            )


async def _list_users_impl(
    *,
    scope: str,
    tenant_id: UUID | None,
    current_user: TokenData,
    db: AsyncSession,
) -> list[UserResponse]:
    """List users with the router scope's reach.

    A tenant-scoped router always stays inside the caller's tenant (a foreign
    ``tenant_id`` is a hidden 404, §7). The system-scoped router sees every
    tenant for an unscoped SYSTEM_ADMIN and may narrow with ``tenant_id``; a
    switched SYSTEM_ADMIN stays inside the tenant it switched into.
    """
    _check_requested_tenant(scope, tenant_id, current_user)

    query = select(UserModel)
    tenant_filter = _scope_tenant_filter(scope, current_user)
    if tenant_filter is None:
        if tenant_id is not None:
            query = query.where(UserModel.tenant_id == tenant_id)
    else:
        query = query.where(UserModel.tenant_id == tenant_filter)

    query = query.order_by(UserModel.created_at.desc())
    result = await db.execute(query)
    users = list(result.scalars().all())
    counts = await passkeys.count_active_by_user([user.id for user in users])
    return [await _factor_aware_shape(user, counts.get(user.id, 0)) for user in users]


async def _create_user_impl(
    *,
    scope: str,
    user_in: UserCreate,
    current_user: TokenData,
    db: AsyncSession,
) -> UserResponse:
    """Create a user inside the router's target scope.

    The target tenant comes from the router, never from an unguarded body:
    the tenant router always creates in the caller's tenant, and only the
    system router can mint a ``SYSTEM_ADMIN`` (with no tenant).
    """
    if user_in.role == Role.SYSTEM_ADMIN.value and (
        scope != "system"
        or current_user.role != Role.SYSTEM_ADMIN.value
        or user_in.tenant_id is not None
    ):
        raise HTTPException(
            status_code=403,
            detail="SYSTEM_ADMIN accounts can only be created by a SYSTEM_ADMIN.",
        )

    if scope == "tenant" or _switched(current_user):
        _check_requested_tenant(scope, user_in.tenant_id, current_user)
        tenant_id = current_user.tenant_id
    else:
        tenant_id = user_in.tenant_id if user_in.tenant_id is not None else current_user.tenant_id

    # Verify email doesn't exist
    existing_user = await get_user_by_email(user_in.email)
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")

    hashed_password = get_password_hash(user_in.password)

    # Same-transaction audit (S1): the §17 row rides the request session and
    # commits with the user — a failed audit write rolls the create back.
    new_user = await create_user(
        email=user_in.email,
        password_hash=hashed_password,
        tenant_id=tenant_id,
        role=user_in.role,
        full_name=user_in.full_name,
        session=db,
    )
    await log_audit_action(
        required=True,
        session=db,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.create",
        resource_type="user",
        resource_id=getattr(new_user, "id", None),
        new_value=_user_snapshot(new_user),
    )
    await db.commit()

    return await _factor_aware_shape(new_user)


async def _get_user_impl(
    *, scope: str, user_id: str, current_user: TokenData
) -> UserResponse:
    """Get one user. Either you are the user, or an admin/manager in reach."""
    is_self = str(current_user.user_id) == user_id
    is_admin = current_user.role in [
        Role.ADMIN.value,
        Role.MANAGER.value,
        Role.SYSTEM_ADMIN.value,
    ]

    user = await get_user_by_id(
        user_id, tenant_id=_scope_tenant_filter(scope, current_user)
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if not is_self and not is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to view this user")

    return await _factor_aware_shape(user)


async def _update_user_impl(
    *,
    scope: str,
    user_id: str,
    email: str | None,
    role: str | None,
    settings_body: dict[str, Any] | None,
    current_user: TokenData,
    db: AsyncSession,
) -> UserResponse:
    """Update a user account (admin surface, ADR 0054).

    The central route gate requires ``user:role_assign @ tenant`` — held by
    ADMIN and SYSTEM_ADMIN only — so account administration is not a
    self-service surface: profile edits go through ``/settings/user``. The
    handler re-asserts the admin fact at its door as defense-in-depth (a
    redundant check, not a compat shim), keeping MANAGER out of the allowed
    set: MANAGERs manage content, not accounts.
    """
    from app.core import token_store

    if current_user.role not in (Role.ADMIN.value, Role.SYSTEM_ADMIN.value):
        raise HTTPException(status_code=403, detail="Not authorized to update this user")

    tenant_id = _scope_tenant_filter(scope, current_user)

    # If updating role, must be a real admin (MANAGERs manage content, not
    # accounts), and SYSTEM_ADMIN grants require a SYSTEM_ADMIN caller
    # (audit 2026-08 C-2 — tenant ADMIN/MANAGER must not escalate).
    if role:
        if current_user.role not in (Role.ADMIN.value, Role.SYSTEM_ADMIN.value):
            raise HTTPException(status_code=403, detail="Only admins can change roles")
        if role == Role.SYSTEM_ADMIN.value and current_user.role != Role.SYSTEM_ADMIN.value:
            raise HTTPException(
                status_code=403,
                detail="SYSTEM_ADMIN can only be granted by a SYSTEM_ADMIN.",
            )

    # Snapshot the pre-update state for the §17 audit diff (also gives
    # the 404 for a missing row before any mutation is attempted).
    before = await get_user_by_id(user_id, tenant_id=tenant_id)
    if not before:
        raise HTTPException(status_code=404, detail="User not found")

    # Privilege changes need fresh proof of presence (program 12C1): the
    # proof is bound to this sign-in family and consumed here, so a stolen
    # bearer cannot promote an account without the owner's password/TOTP.
    prior_role = getattr(before.role, "value", before.role)
    if role and role != prior_role:
        # Self-demotion/self-promotion is not an admin surface operation and
        # would let an account reshape its own authority; refuse it outright.
        if str(before.id) == str(current_user.user_id):
            raise HTTPException(
                status_code=400,
                detail="An admin cannot change their own role; ask another admin.",
            )
        await step_up.enforce(current_user, step_up.StepUpAction.ROLE_CHANGE)
        await _ensure_not_last_admin(db, before=before, new_role=role)

    # Same-transaction audit (S1): the change and its §17 row commit (or
    # roll back) together — a privilege change cannot land unrecorded.
    user = await update_user(
        user_id,
        email,
        role,
        settings_body,
        tenant_id=tenant_id,
        allow_system_admin=current_user.role == Role.SYSTEM_ADMIN.value,
        session=db,
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # §17: user updates are admin actions (role changes get their own
    # action so the trail answers "who changed privileges?" directly).
    prior_snapshot = _user_snapshot(before)
    new_snapshot = _user_snapshot(user)
    role_changed = prior_snapshot.get("role") != new_snapshot.get("role")
    await log_audit_action(
        required=True,
        session=db,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.role_change" if role_changed else "user.update",
        resource_type="user",
        resource_id=user.id,
        old_value=prior_snapshot,  # gate-allow: *, audit diff
        new_value=new_snapshot,
    )
    await db.commit()

    # A role change must take effect immediately: bump ``token_version``
    # (every outstanding token fails its ``ver`` check — §8) and kill the
    # Redis hot layer so stale privileged claims cannot outlive the change
    # (audit 2026-08 H2). The demoted user simply re-logs-in.
    if role and str(user.id) != str(current_user.user_id):
        await bump_token_version(str(user.id))
        await token_store.revoke_everything(str(user.id))

    return user


async def _reset_user_password_impl(
    *,
    scope: str,
    user_id: str,
    payload: PasswordResetRequest,
    current_user: TokenData,
    db: AsyncSession,
) -> None:
    """Admin-initiated password reset (identity-auth §12).

    Sets a new password, then bumps ``token_version`` and revokes every
    token family so the old credential and its live sessions stop working
    immediately. A tenant ADMIN cannot reset a SYSTEM_ADMIN.
    """
    from app.core import token_store

    tenant_id = _scope_tenant_filter(scope, current_user)
    target = await get_user_by_id(user_id, tenant_id=tenant_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target.role == Role.SYSTEM_ADMIN.value and current_user.role != Role.SYSTEM_ADMIN.value:
        raise HTTPException(status_code=403, detail="Only SYSTEM_ADMIN may reset that account")

    await step_up.enforce(current_user, step_up.StepUpAction.RESET_CREDENTIAL)

    # Same-transaction audit (S1): the reset and its §17 row commit together.
    updated = await update_user(
        user_id,
        password_hash=get_password_hash(payload.new_password),
        tenant_id=tenant_id,
        session=db,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found")

    await log_audit_action(
        required=True,
        session=db,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.password_reset",
        resource_type="user",
        resource_id=str(updated.id),
    )
    await db.commit()

    await bump_token_version(str(updated.id))
    await token_store.revoke_everything(str(updated.id))

    # Best-effort one-time notice: the new password is never mailed, so the
    # message carries only a sign-in link. A delivery failure never undoes a
    # completed reset.
    if updated.email:
        try:
            channel = EmailChannel.from_settings()
            await channel.send_admin_reset(recipient=updated.email)
        except EmailError as exc:
            logger.warning(
                "Password-reset notice not sent (%s); the reset still completed",
                type(exc).__name__,
            )
    return None


async def _force_logout_user_impl(
    *, scope: str, user_id: str, current_user: TokenData
) -> dict[str, bool]:
    """Revoke every outstanding token for a user (identity-auth §12)."""
    from app.core import token_store

    tenant_id = _scope_tenant_filter(scope, current_user)
    target = await get_user_by_id(user_id, tenant_id=tenant_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if target.role == Role.SYSTEM_ADMIN.value and current_user.role != Role.SYSTEM_ADMIN.value:
        raise HTTPException(status_code=403, detail="Only SYSTEM_ADMIN may revoke that account")

    await step_up.enforce(current_user, step_up.StepUpAction.FORCE_LOGOUT)

    await bump_token_version(str(target.id))
    await token_store.revoke_everything(str(target.id))
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.force_logout",
        resource_type="user",
        resource_id=str(target.id),
    )
    return {"revoked": True}


async def _bulk_update_users_impl(
    *,
    scope: str,
    payload: UserBulkUpdate,
    current_user: TokenData,
    db: AsyncSession,
) -> list[UserResponse]:
    """Bounded bulk account update (role/active only, never erasure).

    The server cap is the schema's ``max_length=50`` (the contract's
    ``bulk_max``); over-cap requests answer 422 before any row is read.
    Every target must be visible to the caller (tenant isolation), and the
    mutation + required audit row commit in one transaction. Deactivation
    and demotion still obey the last-admin guard across the whole batch.
    """
    from app.core import token_store

    new_role = payload.role
    if new_role is not None:
        try:
            parsed_role = Role(new_role)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid role: {new_role}.") from exc
        if parsed_role == Role.SYSTEM_ADMIN and current_user.role != Role.SYSTEM_ADMIN.value:
            raise HTTPException(
                status_code=403,
                detail="SYSTEM_ADMIN can only be granted by a SYSTEM_ADMIN.",
            )

    target_ids = list(payload.user_ids)
    if str(current_user.user_id) in {str(uid) for uid in target_ids} and (
        new_role is not None or payload.is_active is False
    ):
        raise HTTPException(
            status_code=400,
            detail="An admin cannot change their own role or deactivate themselves.",
        )

    await step_up.enforce(current_user, step_up.StepUpAction.BULK)

    stmt = select(UserModel).where(UserModel.id.in_(target_ids)).with_for_update()
    tenant_filter = _scope_tenant_filter(scope, current_user)
    if tenant_filter is not None:
        stmt = stmt.where(UserModel.tenant_id == tenant_filter)
    rows = list((await db.execute(stmt)).scalars().all())
    if len(rows) != len(target_ids):
        # A foreign or missing id is hidden, never enumerated (§7).
        raise HTTPException(status_code=404, detail="User not found")

    if current_user.role != Role.SYSTEM_ADMIN.value:
        for row in rows:
            if row.role == Role.SYSTEM_ADMIN:
                raise HTTPException(
                    status_code=403,
                    detail="Only SYSTEM_ADMIN may modify that account",
                )

    target_by_id = {row.id: row for row in rows}
    prior_snapshots = {row.id: _user_snapshot(row) for row in rows}

    # Last-admin guard, evaluated across the batch *after* the requested
    # change: lock the active admin rows and count only survivors.
    losing_tenants = {
        row.tenant_id
        for row in rows
        if row.role == Role.ADMIN
        and ((new_role is not None and new_role != Role.ADMIN.value) or payload.is_active is False)
    }
    for tenant in losing_tenants:
        admins = await _lock_active_admins(db, tenant_id=tenant, role=Role.ADMIN.value)
        survivors = 0
        for admin in admins:
            if admin.id not in target_by_id:
                survivors += 1
                continue
            resulting_role = (
                new_role if new_role is not None else (admin.role.value if admin.role else None)
            )
            resulting_active = payload.is_active if payload.is_active is not None else True
            if resulting_role == Role.ADMIN.value and resulting_active:
                survivors += 1
        if survivors == 0:
            raise HTTPException(
                status_code=409,
                detail="The last tenant ADMIN cannot be demoted or deactivated.",
            )

    for row in rows:
        if new_role is not None:
            row.role = Role(new_role)
        if payload.is_active is not None:
            row.is_active = payload.is_active

    changed_ids = [row.id for row in rows if prior_snapshots[row.id] != _user_snapshot(row)]
    await log_audit_action(
        required=True,
        session=db,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.bulk_update",
        resource_type="user",
        new_value={
            "user_ids": [str(uid) for uid in target_ids],
            "role": new_role,
            "is_active": payload.is_active,
            "changed": len(changed_ids),
        },
    )
    await db.commit()

    for uid in changed_ids:
        await bump_token_version(str(uid))
        await token_store.revoke_everything(str(uid))

    counts = await passkeys.count_active_by_user(list(target_by_id))
    return [await _factor_aware_shape(row, counts.get(row.id, 0)) for row in rows]


async def _delete_user_impl(
    *,
    scope: str,
    user_id: str,
    current_user: TokenData,
    db: AsyncSession,
) -> dict[str, str]:
    """Erase a user account and every record it owns (data-subject erasure)."""
    from app.core import token_store

    tenant_id = _scope_tenant_filter(scope, current_user)

    # Snapshot for the §17 audit trail before the row disappears.
    before = await get_user_by_id(user_id, tenant_id=tenant_id)
    if before is None:
        raise HTTPException(status_code=404, detail="User not found")
    if str(before.id) == str(current_user.user_id):
        # Account self-erasure is password-confirmed; the admin route has no
        # password body, so it must not be a side door.
        raise HTTPException(
            status_code=400,
            detail="Use DELETE /api/v1/me (password-confirmed) to erase your own account.",
        )

    await step_up.enforce(current_user, step_up.StepUpAction.DELETE)

    # Erasure commits in several steps (durable ``erasure_requests`` row +
    # the owned-record walk). The required pre-write audit row is written
    # first, on its own lane, so a failure in the walk cannot silently
    # destroy an account without a trail (plan 88b §4.2).
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.delete",
        resource_type="user",
        resource_id=user_id,
        old_value=_user_snapshot(before),  # gate-allow: *, audit diff
    )

    try:
        subject = await resolve_subject(db, ErasureSubjectType.USER, before.id, tenant_id=tenant_id)
        request = await run_erasure(
            db,
            subject_type=ErasureSubjectType.USER,
            subject_id=subject.id,
            requested_by=current_user.user_id,
            dry_run=False,
        )
    except ErasureError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc

    # Deleted users must lose access at once — not when their tokens
    # happen to expire (audit 2026-08 H2).
    await token_store.revoke_everything(user_id)
    return {"message": "User deleted successfully", "erasure_id": str(request.id)}


@router.get("/me", response_model=UserResponse, deprecated=True)  # gate-allow: deprecated
async def get_current_user_endpoint(
    current_user: TokenData = Depends(get_current_user),
):
    """Get current user information (old-path ``/users/me`` alias).

    ``GET /api/v1/me`` is the canonical family identity path; this thin alias
    reuses the same handler and dependencies so the response cannot drift.
    For a switched SYSTEM_ADMIN the JWT's ``tenant_id`` is the target tenant,
    but the user row lives in the admin's original tenant. We therefore look
    up by ``original_tenant_id`` when switched, and skip the tenant filter
    entirely for non-switched SYSTEM_ADMIN (whose user row is in their own
    tenant).
    """
    user = await get_user_by_id(
        current_user.user_id,
        tenant_id=home_tenant_id_for_lookup(current_user),
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found in database")

    return await _factor_aware_shape(user)


async def erase_current_user_account(
    payload: SelfDeleteRequest,
    current_user: TokenData,
    db: AsyncSession,
) -> dict[str, str]:
    """Shared self-service account erasure (``USER`` deletes self).

    Destructive and irreversible, so identity-auth §7/§12 require the
    account password (with the shared login lockout) — a hijacked session
    alone must not be able to erase the account and every owned patient.
    Runs the same ordered cascade as admin erasure and revokes every token
    family. Dry-run first at ``POST /data-lifecycle/erasures``.

    Both ``DELETE /api/v1/me`` (canonical) and ``DELETE /api/v1/users/me``
    (superseded one-release alias) call this function, so the password check,
    the last-admin guard, the cascade and token revocation cannot drift
    between the two paths.
    """
    from app.core import token_store

    if current_user.user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    user = await get_user_by_id(current_user.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if not verify_password(payload.password, user.password_hash or ""):
        failed = int(user.failed_login_attempts or 0) + 1
        locked = user.locked_until
        if failed >= settings.HA_AUTH_LOCKOUT_THRESHOLD:
            locked = datetime.now(UTC) + timedelta(minutes=settings.HA_AUTH_LOCKOUT_MINUTES)
        await set_login_failures(user.id, failed, locked)
        raise HTTPException(status_code=403, detail="Current password is incorrect")
    await reset_login_failures(user.id)

    if user.role == Role.SYSTEM_ADMIN.value:
        remaining = await db.execute(
            select(func.count(UserModel.id)).where(
                UserModel.role == Role.SYSTEM_ADMIN.value,
                UserModel.is_active.is_(True),
                UserModel.id != user.id,
            )
        )
        if int(remaining.scalar_one() or 0) == 0:
            raise HTTPException(
                status_code=409,
                detail="The last SYSTEM_ADMIN cannot erase their own account.",
            )

    # Required pre-write audit before the multi-commit erasure walk (§4.2).
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.self_delete",
        resource_type="user",
        resource_id=str(current_user.user_id),
    )
    try:
        request = await run_erasure(
            db,
            subject_type=ErasureSubjectType.USER,
            subject_id=current_user.user_id,
            requested_by=current_user.user_id,
            dry_run=False,
        )
    except ErasureError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.detail},
        ) from exc
    await token_store.revoke_everything(str(current_user.user_id))
    return {"message": "Account erased", "erasure_id": str(request.id)}


@router.delete("/me", deprecated=True)  # gate-allow: deprecated
async def delete_current_user_endpoint(
    payload: SelfDeleteRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rl=Depends(rate_limit("self_delete", max_requests=5, window=60, bucket="auth")),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
):
    """Deprecated alias for ``DELETE /api/v1/me`` (one release).

    Kept so existing clients keep working after the canonical family URL
    lands. Delegates to :func:`erase_current_user_account`, so password
    confirmation, the last-admin guard, the cascade and token revocation are
    identical to the canonical route. Removal target: the release after the
    canonical route ships (plan 86d.2).
    """
    return await erase_current_user_account(payload, current_user, db)


def build_admin_router(*, scope: str) -> APIRouter:
    """Build the tenant or system user-administration router.

    The scope is a construction argument, never request-derived. The same
    tenant router object is mounted at ``/admin/users`` and, as the old path, at
    ``/users`` so the alias shares the handler and dependency graph; the
    system router mounts only at ``/admin/system/users``.
    """
    if scope not in _ADMIN_SCOPES:
        raise ValueError(f"unknown admin scope: {scope!r}")
    dependencies = (
        [Depends(RoleChecker([Role.SYSTEM_ADMIN]))] if scope == "system" else []
    )
    router = APIRouter(tags=["users"], dependencies=dependencies)

    @router.get("", response_model=list[UserResponse])
    async def list_users(
        tenant_id: UUID | None = Query(
            default=None,
            description="System-admin filter: one tenant. Tenant callers are always "
            "scoped to their own tenant; a foreign id answers hidden-404.",
        ),
        current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.MANAGER])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
        db: AsyncSession = Depends(get_db),
    ):
        return await _list_users_impl(
            scope=scope, tenant_id=tenant_id, current_user=current_user, db=db
        )

    @router.post("", response_model=UserResponse)
    async def create_user_endpoint(
        user_in: UserCreate,
        current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
        db: AsyncSession = Depends(get_db),
    ):
        """Create a new user within the router's target scope."""
        return await _create_user_impl(
            scope=scope, user_in=user_in, current_user=current_user, db=db
        )

    @router.post("/bulk", response_model=list[UserResponse])
    async def bulk_update_users_endpoint(
        payload: UserBulkUpdate,
        current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
        db: AsyncSession = Depends(get_db),
    ):
        return await _bulk_update_users_impl(
            scope=scope, payload=payload, current_user=current_user, db=db
        )

    @router.get("/{user_id}", response_model=UserResponse)
    async def get_user_endpoint(
        user_id: str, current_user: TokenData = Depends(get_current_user)
    ):
        return await _get_user_impl(scope=scope, user_id=user_id, current_user=current_user)

    @router.put("/{user_id}", response_model=UserResponse)
    async def update_user_endpoint(
        user_id: str,
        email: str | None = None,
        role: str | None = None,
        settings: dict[str, Any] | None = None,
        current_user: TokenData = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ):
        return await _update_user_impl(
            scope=scope,
            user_id=user_id,
            email=email,
            role=role,
            settings_body=settings,
            current_user=current_user,
            db=db,
        )

    @router.post("/{user_id}/reset-password", status_code=204)
    async def reset_user_password_endpoint(
        user_id: str,
        payload: PasswordResetRequest,
        current_user: TokenData = Depends(RoleChecker([Role.ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
        db: AsyncSession = Depends(get_db),
    ):
        return await _reset_user_password_impl(
            scope=scope, user_id=user_id, payload=payload, current_user=current_user, db=db
        )

    @router.post("/{user_id}/force-logout")
    async def force_logout_user_endpoint(
        user_id: str,
        current_user: TokenData = Depends(RoleChecker([Role.ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    ):
        return await _force_logout_user_impl(
            scope=scope, user_id=user_id, current_user=current_user
        )

    @router.delete("/{user_id}")
    async def delete_user_endpoint(
        user_id: str,
        current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
        db: AsyncSession = Depends(get_db),
    ):
        return await _delete_user_impl(
            scope=scope, user_id=user_id, current_user=current_user, db=db
        )

    return router


# --- Direct-call compatibility shims ---------------------------------------
# The security suite exercises these handlers directly (outside the router),
# pinning the tenant-scope behaviour. They are not mounted; the routers above
# are the served surface.


async def reset_user_password_endpoint(
    user_id: str,
    payload: PasswordResetRequest,
    current_user: TokenData = Depends(RoleChecker([Role.ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
):
    return await _reset_user_password_impl(
        scope="tenant", user_id=user_id, payload=payload, current_user=current_user, db=db
    )


async def force_logout_user_endpoint(
    user_id: str,
    current_user: TokenData = Depends(RoleChecker([Role.ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
):
    return await _force_logout_user_impl(
        scope="tenant", user_id=user_id, current_user=current_user
    )


async def delete_user_endpoint(
    user_id: str,
    current_user: TokenData = Depends(RoleChecker([Role.ADMIN, Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
):
    return await _delete_user_impl(
        scope="tenant", user_id=user_id, current_user=current_user, db=db
    )


__all__ = ["build_admin_router", "erase_current_user_account", "router"]
