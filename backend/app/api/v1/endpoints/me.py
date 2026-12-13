"""Self-service identity endpoints (identity-auth §12).

Credential rotation plus the read-only family user-profile envelope. They are
deliberately separate from ``/users`` so the contract paths are stable and
self-service actions are not mixed with tenant user administration.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.users import (
    erase_current_user_account,
    get_current_user_endpoint,
)
from app.core import token_store
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import rate_limit
from app.core.security import get_current_user, get_password_hash, verify_password
from app.schemas.user import (
    PasswordChangeRequest,
    SelfDeleteRequest,
    TimezoneUpdate,
    TokenData,
    UserResponse,
)
from app.schemas.user_profile import UserProfileEnvelope
from app.services.audit.audit_service import log_audit_action
from app.services.tenancy.user_service import (
    bump_token_version,
    get_user_by_id,
    home_tenant_id_for_lookup,
    reset_login_failures,
    set_login_failures,
    update_user,
)
from app.services.user_profile_service import build_user_profile_envelope

router = APIRouter(prefix="/me", tags=["me"])

# Canonical identity read. It reuses the ``/users/me`` alias handler so the
# current-user lookup (including the switched-SYSTEM_ADMIN home tenant) cannot
# drift between the canonical and superseded paths.
router.add_api_route(
    "",
    get_current_user_endpoint,
    methods=["GET"],
    response_model=UserResponse,
)


@router.get("/profile", response_model=UserProfileEnvelope)
async def get_my_profile_endpoint(
    response: Response,
    current_user: TokenData = Depends(get_current_user),
):
    """The caller's family user-profile envelope (plan 85, read-only).

    Derived from the account row; ``details`` carries the home tenant and
    role only — never patient, doctor or clinical data. ``/me`` is
    profile-independent, so no ``X-Profile-Id`` is read or required.
    ``updatedAt`` is ``users.updated_at``, the broader account-row timestamp
    (it may move on security events such as a failed login); health has no
    narrower profile row. The body is personal data, hence ``private,
    no-store``.
    """
    user = await get_user_by_id(
        current_user.user_id,
        tenant_id=home_tenant_id_for_lookup(current_user),
    )
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    response.headers["Cache-Control"] = "private, no-store"
    return build_user_profile_envelope(user)


@router.patch("/timezone")
async def update_my_timezone_endpoint(
    payload: TimezoneUpdate,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Set (or clear) the caller's IANA zone for reminder wall-clock times.

    Reminders resolve their zone as trigger config → this value → tenant →
    UTC (BUG-004). ``null`` clears it and falls through to the tenant.
    """
    user = await get_user_by_id(
        current_user.user_id,
        tenant_id=home_tenant_id_for_lookup(current_user),
    )
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    updated = await update_user(
        user.id,
        timezone=payload.timezone,
        clear_timezone="timezone" in payload.model_fields_set and payload.timezone is None,
        tenant_id=user.tenant_id,
        session=db,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found")
    await db.commit()
    return {"timezone": updated.timezone}


@router.patch("/password", status_code=204)
async def change_password_endpoint(
    payload: PasswordChangeRequest,
    current_user: TokenData = Depends(get_current_user),
    _rl=Depends(rate_limit("password_change", max_requests=5, window=60, bucket="auth")),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
):
    """Rotate the caller's password after re-authenticating (§7/§12).

    Wrong current passwords share the login lockout counter. On success the
    password hash is replaced and every outstanding token family is revoked,
    so a stolen credential or session stops working immediately. The caller
    must sign in again with the new password.
    """
    user = await get_user_by_id(current_user.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    if not verify_password(payload.current_password, user.password_hash or ""):
        failed = int(user.failed_login_attempts or 0) + 1
        locked = user.locked_until
        if failed >= settings.HA_AUTH_LOCKOUT_THRESHOLD:
            locked = datetime.now(UTC) + timedelta(minutes=settings.HA_AUTH_LOCKOUT_MINUTES)
        await set_login_failures(user.id, failed, locked)
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    updated = await update_user(
        user.id,
        password_hash=get_password_hash(payload.new_password),
        tenant_id=user.tenant_id,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found")

    await reset_login_failures(user.id)
    await bump_token_version(str(user.id))
    await token_store.revoke_everything(str(user.id))
    await log_audit_action(
        required=True,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        action="user.password_change",
        resource_type="user",
        resource_id=str(user.id),
    )
    return None


@router.delete("")
async def delete_my_account_endpoint(
    payload: SelfDeleteRequest,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rl=Depends(rate_limit("self_delete", max_requests=5, window=60, bucket="auth")),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
):
    """Erase the caller's own account (identity-auth §7/§12).

    The canonical family deletion URL. Password-confirmed with the shared
    login lockout, refuses to remove the last active ``SYSTEM_ADMIN``, runs
    the ordered erasure cascade and revokes every token family. ``DELETE
    /api/v1/users/me`` is the superseded one-release alias and calls the same
    handler, so the two paths cannot drift.
    """
    return await erase_current_user_account(payload, current_user, db)
