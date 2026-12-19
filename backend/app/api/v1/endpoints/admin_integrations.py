import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import RoleChecker
from app.extensions.catalog.canonical import CanonicalJSONError, canonical_bytes, loads_strict
from app.models.system_integration import SystemIntegration
from app.models.user_model import Role
from app.schemas.user import TokenData
from app.services.integration import catalog_service

logger = logging.getLogger(__name__)

router = APIRouter()

_CATALOG_STATUS_FOR_CODE = {
    "catalog_unavailable": 503,
    "catalog_refresh_locked": 409,
    "catalog_refresh_not_configured": 409,
    "catalog_refresh_rate_limited": 429,
    "catalog_source_changed": 409,
    "catalog_stale": 409,
    "catalog_conflict": 409,
    "catalog_state_oversize": 413,
    "catalog_document_oversize": 413,
    "catalog_parse_error": 400,
    "catalog_schema_invalid": 400,
    "catalog_source_invalid": 400,
    "URI_INVALID": 400,
    "NET_DENIED": 400,
    "net-denied": 400,
    "rate-limited": 429,
    "unreachable": 502,
    "provider": 502,
    "auth": 502,
    "catalog_http_status": 502,
    "catalog_content_type_invalid": 502,
}


def _catalog_error(code: str, message: str, *, reason_key: str | None = None) -> HTTPException:
    detail: dict[str, Any] = {"code": code, "message": message[:200]}
    if reason_key is not None:
        detail["reasonKey"] = reason_key
    return HTTPException(status_code=_CATALOG_STATUS_FOR_CODE.get(code, 422), detail=detail)


class CatalogSourceUpdateRequest(BaseModel):
    """Admin catalog source update (POST, camelCase JSON contract)."""

    model_config = ConfigDict(populate_by_name=True)

    mode: str
    url: str | None = None
    auto_refresh: bool = Field(default=True, alias="autoRefresh")
    refresh_interval_minutes: int = Field(default=360, alias="refreshIntervalMinutes")


@router.get("/catalog/source")
async def get_catalog_source(
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Catalog source configuration + derived safe status (no envelope/secrets)."""
    return await catalog_service.get_catalog_source_status(db)


@router.post("/catalog/source")
async def update_catalog_source(
    body: CatalogSourceUpdateRequest,
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Validate + persist the instance-level catalog source; audited."""
    try:
        result = await catalog_service.update_catalog_source(
            db,
            mode=body.mode,
            url=body.url,
            auto_refresh=body.auto_refresh,
            refresh_interval_minutes=body.refresh_interval_minutes,
            actor_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            commit=False,
        )
        await db.commit()
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_error(exc.code, exc.message, reason_key=exc.reason_key) from None
    status_payload = await catalog_service.get_catalog_source_status(db)
    return {"result": result["status"], **status_payload}


@router.post("/catalog/refresh")
async def refresh_catalog_now(
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Synchronous guarded refresh under the single-flight lock; audited."""
    acquired, token = await catalog_service.acquire_catalog_refresh_lock()
    if not acquired:
        raise _catalog_error("catalog_refresh_locked", "A catalog refresh is already in progress.")
    try:
        result = await catalog_service.refresh_catalog(
            db,
            trigger="admin",
            actor_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            commit=False,
        )
        await db.commit()
        if result["status"] == "failed":
            raise _catalog_error(str(result["code"]), str(result["message"]))
        if result["status"] == "skipped":
            if result.get("reason") == "source_changed":
                raise _catalog_error(
                    "catalog_source_changed",
                    "Catalog source changed during refresh — retry.",
                )
            raise _catalog_error(
                "catalog_refresh_not_configured",
                "Catalog source is not a configured remote URL.",
            )
        if result["status"] == "throttled":
            raise _catalog_error(str(result["code"]), str(result["message"]))
        catalog_service.unload_revoked_domains(result.get("revokedDomains") or [])
        return result
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_error(exc.code, exc.message, reason_key=exc.reason_key) from None
    finally:
        await catalog_service.release_catalog_refresh_lock(token)


@router.post("/catalog/import")
async def import_catalog_document(
    request: Request,
    force: bool = False,
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Offline import of a bounded signed envelope; force overrides ordering; audited."""
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > catalog_service.MAX_IMPORT_BODY_BYTES
    ):
        raise _catalog_error(
            "catalog_document_oversize", "Catalog import body exceeds the size cap."
        )
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > catalog_service.MAX_IMPORT_BODY_BYTES:
            raise _catalog_error(
                "catalog_document_oversize", "Catalog import body exceeds the size cap."
            )
        chunks.append(chunk)
    raw_body = b"".join(chunks)
    if not raw_body:
        raise _catalog_error("catalog_parse_error", "Catalog import body is empty.")
    try:
        parsed = loads_strict(raw_body, max_bytes=catalog_service.MAX_IMPORT_BODY_BYTES)
    except CanonicalJSONError:
        raise _catalog_error(
            "catalog_parse_error", "Catalog import body is not valid strict JSON."
        ) from None
    if not isinstance(parsed, dict):
        raise _catalog_error("catalog_schema_invalid", "Catalog import body must be an object.")
    effective_force = bool(force)
    document: Any = parsed
    if "document" in parsed:
        if not set(parsed.keys()) <= {"document", "force"}:
            raise _catalog_error(
                "catalog_schema_invalid", "Catalog import wrapper has unexpected fields."
            )
        body_force = parsed.get("force", False)
        if not isinstance(body_force, bool):
            raise _catalog_error(
                "catalog_schema_invalid", "Catalog import force must be a boolean."
            )
        effective_force = effective_force or body_force
        document = parsed.get("document")
    if not isinstance(document, dict):
        raise _catalog_error("catalog_schema_invalid", "Catalog import document must be an object.")
    try:
        document_bytes = canonical_bytes(document)
    except CanonicalJSONError:
        raise _catalog_error(
            "catalog_parse_error", "Catalog import document is not canonical JSON."
        ) from None
    try:
        result = await catalog_service.import_catalog_document(
            db,
            document_bytes,
            force=effective_force,
            actor_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            commit=False,
        )
        await db.commit()
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_error(exc.code, exc.message, reason_key=exc.reason_key) from None
    if result["status"] == "failed":
        raise _catalog_error(str(result["code"]), str(result["message"]))
    catalog_service.unload_revoked_domains(result.get("revokedDomains") or [])
    return result


@router.post("/catalog/reset")
async def reset_catalog_source(
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008 -- framework default idiom (FastAPI/Pydantic)
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Reset to bundled defaults, clearing cache but preserving baseline/revocations."""
    result = await catalog_service.reset_catalog(
        db,
        actor_id=current_user.user_id,
        tenant_id=current_user.tenant_id,
        commit=False,
    )
    await db.commit()
    if result["status"] == "failed":
        raise _catalog_error(str(result["code"]), str(result["message"]))
    status_payload = await catalog_service.get_catalog_source_status(db)
    return {"result": result["status"], **status_payload}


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
