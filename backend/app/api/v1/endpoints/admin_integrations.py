import logging
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import RoleChecker
from app.models.system_integration import SystemIntegration
from app.models.user_model import Role
from app.schemas.user import TokenData

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/registration-failures")
async def list_registration_failures(
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
) -> dict[str, str]:
    """Bundled registrations that self-disabled with a reason (plan 37 6.1)
    — a surfaced answer, never only a log line. Empty = all admitted."""
    from app.extensions.lifecycle import registration_failures

    return registration_failures()


@router.get("", response_model=list[dict[str, Any]])
async def list_system_integrations(
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
):
    """List all system integration configurations, including newly discovered ones."""
    from app.api.v1.endpoints.integrations import _render_wire_manifest
    from app.extensions.registry import domain_of, integration_registry

    # Get all discovered manifests from the filesystem
    manifests = integration_registry.get_all_manifests()

    # Get all database records
    stmt = select(SystemIntegration)
    result = await db.execute(stmt)
    db_integrations = {i.domain: i for i in result.scalars().all()}

    response = []

    # First, list all discovered integrations (combining DB state if it exists).
    # Integrations are ENABLED BY DEFAULT: a missing DB row means enabled.
    # Each row carries the wire-manifest identity fields (capabilities,
    # categories, kind…) so the admin surface can render the same catalog
    # primitives as the user-facing one — availability only differs by
    # ``is_enabled`` and by not hiding disabled domains.
    discovered_domains = set()
    for manifest in manifests:
        ext_id = manifest.get("id")
        if ext_id:
            domain = domain_of(str(ext_id))
            wire = _render_wire_manifest(manifest)
            discovered_domains.add(domain)
            db_record = db_integrations.get(domain)
            response.append(
                {
                    **wire,
                    "is_enabled": db_record.is_enabled if db_record else True,
                    "on_filesystem": True,
                }
            )

    # Then, add any stale DB records that might no longer exist on the filesystem
    for domain, record in db_integrations.items():
        if domain not in discovered_domains:
            response.append(
                {
                    "domain": domain,
                    "name": domain,
                    "version": None,
                    "integration_type": [],
                    "description": None,
                    "categories": [],
                    "kind": None,
                    "capabilities": [],
                    "is_enabled": record.is_enabled,
                    "on_filesystem": False,
                }
            )

    return response


@router.post("/{domain}/enable")
async def enable_system_integration(
    domain: str,
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
):
    """Enable an integration globally across the system."""
    stmt = select(SystemIntegration).where(SystemIntegration.domain == domain)
    result = await db.execute(stmt)
    existing = result.scalar_one_or_none()

    if existing:
        existing.is_enabled = True
    else:
        new_integration = SystemIntegration(domain=domain, is_enabled=True)
        db.add(new_integration)

    await db.commit()

    # Trigger a registry reload to make it immediately available
    from app.extensions.registry import integration_registry

    await integration_registry.initialize(db)

    return {"message": f"Integration {domain} enabled successfully."}


@router.post("/{domain}/disable")
async def disable_system_integration(
    domain: str,
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
):
    """Disable an integration globally across the system.

    Integrations are enabled by default; disabling persists an explicit
    ``is_enabled=False`` row so the registry/user-facing endpoints hide it.
    """
    stmt = select(SystemIntegration).where(SystemIntegration.domain == domain)
    result = await db.execute(stmt)
    existing = result.scalar_one_or_none()

    # A repeat disable is not a new revocation: only notify when this call
    # actually turns the domain off.
    was_enabled = existing is None or existing.is_enabled
    if existing:
        existing.is_enabled = False
    else:
        db.add(SystemIntegration(domain=domain, is_enabled=False))

    affected: list[tuple] = []
    if was_enabled:
        from app.models.enums import IntegrationStatus
        from app.models.user_integration import UserIntegration

        affected = (
            await db.execute(
                select(
                    UserIntegration.tenant_id,
                    UserIntegration.patient_id,
                    UserIntegration.id,
                ).where(
                    UserIntegration.provider == domain,
                    UserIntegration.status == IntegrationStatus.ACTIVE,
                )
            )
        ).all()

    # W3.4: disabling a provider kills every link its instances minted, in the
    # same transaction as the disable.
    from app.services.clinical.share_link_service import revoke_share_links_for_integration

    for _tenant_id, _patient_id, integration_id in affected:
        await revoke_share_links_for_integration(
            db, integration_id=integration_id, tenant_id=_tenant_id
        )

    await db.commit()

    # W3.0.14: every patient whose app depends on the disabled connector gets
    # the fixed revocation signal (one per connection, deduped by subject).
    # Emitted BEFORE the provider is dropped from the registry: the notice is
    # produced while the connector still exists, so no reload ordering can
    # swallow it.
    from app.services.notifications.revocation_signal import emit_access_revoked

    for tenant_id, patient_id, integration_id in affected:
        await emit_access_revoked(
            tenant_id=tenant_id,
            patient_id=patient_id,
            connection_id=integration_id,
        )

    # Trigger a registry reload so the provider is unloaded immediately. The
    # eviction must come first: ``initialize`` only loads enabled domains and
    # never clears a stale provider, so without it the disabled domain kept
    # serving through the provider registered at startup.
    from app.extensions.registry import integration_registry

    integration_registry.unload(domain)
    await integration_registry.initialize(db)

    return {"message": f"Integration {domain} disabled successfully."}
