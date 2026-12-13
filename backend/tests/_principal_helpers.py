"""Shared helpers for scoped integration-principal tests."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.integration_principal import IntegrationPrincipal
from app.models.user_integration import UserIntegration
from app.services.integration import integration_principals


async def narrow_principal(
    db: AsyncSession, integration: UserIntegration, scopes: list[str]
) -> IntegrationPrincipal:
    """Leave ``integration`` bound to a narrow, credential-bearing principal.

    Convergence restores a provisioning-owned principal (no bearer secret) to
    the declared ceiling on every resolve. An operator-issued narrow credential
    is represented by minting one first (rotation) and then setting the scopes
    it was issued with; the credential marker keeps it out of convergence.
    """
    await integration_principals.resolve_actor(db, integration)
    active = await integration_principals.active_principal_for_integration(db, integration)
    assert active is not None
    replacement, _secret = await integration_principals.rotate_principal(
        db,
        tenant_id=integration.tenant_id,
        principal_id=active.id,
        actor_id=active.owner_user_id,
    )
    replacement.scopes = scopes
    db.add(replacement)
    await db.flush()
    return replacement
