# ruff: noqa: B008,B904,E501,SIM102 -- long immutable strings; reflow when touched
import contextlib
import datetime
import hashlib
import json
import logging
import os
import re
import secrets as _py_secrets
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tenant_context
from app.core.database import get_db
from app.core.errors import DomainError
from app.core.rate_limit import (
    INTEGRATION_PROXY_BURST,
    INTEGRATION_PROXY_BURST_WINDOW,
    INTEGRATION_PROXY_IP_PER_MINUTE,
    INTEGRATION_PROXY_SUSTAINED_PER_MINUTE,
    enforce_integration_rate_limit,
    rate_limit,
    rate_limit_integration,
)
from app.core.redis import redis_client
from app.core.security import get_current_user
from app.extensions.errors import BridgeError, ExtensionError, machine_error_detail
from app.extensions.registry import domain_of, integration_registry
from app.extensions.sdk.auth import OAuthStateStore
from app.models.enums import IntegrationStatus
from app.models.fhir.patient import Patient
from app.models.user_integration import UserIntegration
from app.schemas.user import TokenData
from app.services.integration import catalog_service
from app.services.integration.system_integration_service import (
    get_disabled_domains,
    is_domain_disabled,
)

logger = logging.getLogger(__name__)

#: Domain status → the proxy's stable machine code (service refusals).
_DOMAIN_ERROR_CODES = {
    400: "validation",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
}

# Machine-route request body cap (audit 2026-08 M4). The tokenless webhook +
# api-proxy routes previously read unbounded bodies into RAM; 25 MiB matches
# the bridge's post-decode document cap (its base64 inflates ~1.37x, so the
# JSON body of a max document is ~34 MiB — allow headroom).
_MACHINE_BODY_CAP_BYTES = 40 * 1024 * 1024


def _provider_matches_domain(provider: Any, domain: Any) -> bool:
    """Compare a stored provider with a request domain under the registry's
    ``-``/``_`` canonicalization (``dev-dummy`` equals ``dev_dummy``)."""
    return domain_of(str(provider).strip().lower()) == domain_of(str(domain).strip().lower())


def _revoked(disabled: bool) -> HTTPException:
    """Typed ``integration_revoked`` refusal for a machine bridge request.

    Deleted instance → 404, disabled (non-ACTIVE) instance → 403. Both carry
    the same stable ``code`` so the client can tell a genuine revocation apart
    from every other 401 (HMAC/timestamp/replay) and 404 (a missing row on a
    live connection). The generic auth 401s stay untouched.
    """
    return HTTPException(
        status_code=403 if disabled else 404,
        detail={
            "code": "integration_revoked",
            "message": (
                "This integration is disabled."
                if disabled
                else "This integration no longer exists."
            ),
        },
    )


def _declared_inbound(provider: Any, capability: str) -> bool:
    """Declared-capability gate for the machine surfaces: an instance gets
    webhook/API provisioning exactly when the manifest declares
    ``inbound-webhook`` / ``inbound-api`` (D3 — registration-time data,
    never method-shape probing)."""
    domain = getattr(provider, "domain", None)
    if not domain:
        return False
    return integration_registry.has_capability(domain, capability)


def _generate_integration_secret() -> str:
    """A high-entropy per-instance machine secret (audit 2026-08 H1/H2)."""
    return _py_secrets.token_urlsafe(32)


async def _check_machine_body_cap(request: Request) -> bytes:
    """Read the request body with a hard cap (413 beyond it)."""
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit():
        if int(content_length) > _MACHINE_BODY_CAP_BYTES:
            raise HTTPException(status_code=413, detail="Request body too large")
    raw = await request.body()
    if len(raw) > _MACHINE_BODY_CAP_BYTES:
        raise HTTPException(status_code=413, detail="Request body too large")
    return raw


async def _is_recent_replay(scope: str, key_material: bytes) -> bool:
    """Redis GETDEL-style replay guard for bare-MAC webhook deliveries.

    Records a fingerprint of (signature, body) for 10 minutes; a second
    identical delivery within the window is rejected. Best-effort: a Redis
    outage degrades to accept (availability) — the canonical timestamped
    scheme remains the strong protection.
    """
    fingerprint = hashlib.sha256(key_material).hexdigest()
    key = f"replay:{scope}:{fingerprint}"
    try:
        acquired = await redis_client.set(key, "1", nx=True, ex=600)
        return acquired is None or acquired is False
    except Exception as e:
        logger.warning("Replay guard unavailable (allowing): %s", e)
        return False


async def _audit_bridge_call(
    session: Any,
    integration: Any,
    method: str,
    provider: Any,
    path: str,
    outcome: str,
) -> None:
    """BRG-030: one redacted audit event per bridge call.

    Records the integration id, HTTP method, templated route and outcome —
    never a path parameter, body value or any other PHI. On a successful
    dispatch the row is appended on the caller's session (``session``) so it
    commits with the call; denials/errors use the dedicated audit lane so they
    survive the request's rollback. Best-effort: an audit failure never changes
    the client's response.
    """
    try:
        template = provider.route_template(path, method)
    except Exception:
        template = None
    if not isinstance(template, str):
        template = "<unmatched>"
    try:
        from app.services.audit.audit_service import log_audit_action

        await log_audit_action(
            tenant_id=getattr(integration, "tenant_id", None),
            user_id=getattr(integration, "user_id", None),
            action="bridge.api_call",
            resource_type="integration",
            resource_id=getattr(integration, "id", None),
            outcome=outcome,
            new_value={"method": method, "route": template},
            session=session,
        )
    except Exception as e:  # never break the client on an audit failure
        logger.warning("Bridge audit write failed (integration=%s): %s", integration.id, e)


router = APIRouter()


def _frontend_origin() -> str:
    """The SPA origin for OAuth callback redirects. Defaults to dev port 3000."""
    return os.getenv("FRONTEND_URL", "http://localhost:3000").rstrip("/")


# App-side display icons per extension (the envelope's `icon` field is a
# data-URL capability, not a component-library name — the lucide mapping is
# product UI concern and lives here, keyed by domain alias).
_DOMAIN_ICONS = {
    "dev_dummy": "Bug",
    "webhook": "Webhook",
    "fhir_server": "Hospital",
    "health_assistant_bridge": "Smartphone",
    "mcp_client": "Cable",
}


def _render_wire_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Render a validated charter envelope as health's product wire
    manifest (the settings UI shape). The envelope is the source of truth;
    ``domain`` is health's product alias of the envelope id (ruling 4)."""
    from app.extensions.registry import domain_of

    domain = domain_of(str(manifest["id"]))
    locale = (
        (manifest.get("i18n") or {})
        .get("locales", {})
        .get((manifest.get("i18n") or {}).get("defaultLocale", "en"), {})
    )
    capabilities = set(manifest.get("capabilities") or [])
    data_classes = set((manifest.get("itemSchema") or {}).get("properties") or {})
    access = (
        "hybrid"
        if "chat-tools" in capabilities and domain == "mcp_client"
        else (
            "cloud"
            if {"sync", "push", "inbound-api", "inbound-webhook"} & capabilities
            else "local"
        )
    )
    integration_type = []
    if "sync" in capabilities or "inbound-webhook" in capabilities or data_classes:
        integration_type.append("pull")
    if "push" in capabilities or "inbound-webhook" in capabilities or "inbound-api" in capabilities:
        integration_type.append("push")
    return {
        "domain": domain,
        "name": locale.get("title") or domain,
        "version": manifest.get("version"),
        "integration_type": integration_type,
        "description": manifest.get("description"),
        "author": manifest.get("author"),
        "access_type": access,
        "categories": manifest.get("categories") or [],
        "icon": _DOMAIN_ICONS.get(domain),
        "kind": manifest.get("kind"),
        "capabilities": sorted(capabilities),
    }


@router.get("/host-profile")
async def extension_host_profile(
    current_user: TokenData = Depends(get_current_user),
) -> dict[str, Any]:
    """The author-visible host profile (plan 37 §6.2.4): what this host
    hosts/honors, its apiVersion ceilings, degrade rules and T2 posture —
    no secrets, no mutable state. ``t2Isolation`` is DETECTION (plan 39
    D-39: posture is reported from the platform, never a constant); the
    charter's per-platform declaration rides along as data."""
    from app.extensions import isolation
    from app.extensions.registry import _charter, _profile

    profile = _profile()
    return {
        "product": profile.get("product"),
        "class": profile.get("class"),
        "kinds": profile.get("kinds", []),
        "tiers": profile.get("tiers", []),
        "honors": profile.get("honors", []),
        "honorsByTier": profile.get("honorsByTier", {}),
        "honorsByKind": profile.get("honorsByKind", {}),
        "surfaces": profile.get("surfaces"),
        "apiVersion": {"envelope": "extension/v1", "connectorKindVersion": 1},
        "degradeRules": _charter()["surfaces"]["degradeRules"],
        "t2Isolation": isolation.posture(),
        "t2IsolationByPlatform": profile.get("t2IsolationByPlatform", {}),
        "disclosures": ["t3PerimeterDisclosure"],
    }


@router.get("/available", response_model=list[dict[str, Any]])
async def list_available_integrations(
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    List all available integrations discovered in the system.

    Integrations are enabled by default; only domains a SYSTEM_ADMIN has
    explicitly disabled are hidden. Requires an authenticated user (any role).
    """
    from app.extensions.registry import domain_of

    manifests = integration_registry.get_all_manifests()
    disabled_domains = await get_disabled_domains(db)

    return [
        _render_wire_manifest(m)
        for m in manifests
        if domain_of(str(m.get("id", ""))) not in disabled_domains
    ]


@router.get("/active", response_model=list[dict[str, Any]])
async def list_active_integrations(
    patient_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    List active integrations for the current patient context.
    """
    return await _active_overlay_entries(db, current_user, patient_id)


_CATALOG_ASSET_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


_CATALOG_ERROR_STATUS = {
    "catalog_unavailable": 503,
    "integration_not_found": 404,
    "integration_planned": 404,
    "integration_not_bundled": 404,
    "URI_INVALID": 400,
    "NET_DENIED": 400,
    "catalog_source_invalid": 400,
}


def _catalog_service_http_error(exc: catalog_service.CatalogServiceError) -> HTTPException:
    status_code = _CATALOG_ERROR_STATUS.get(exc.code, 409)
    detail: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.reason_key is not None:
        detail["reasonKey"] = exc.reason_key
    for key, value in exc.details.items():
        detail.setdefault(key, value)
    return HTTPException(status_code=status_code, detail=detail)


def _catalog_unavailable_http() -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": "catalog_unavailable",
            "message": "The official integration catalog is unavailable.",
        },
    )


async def _guard_runtime_consent(db: AsyncSession, integration: Any, domain: str) -> None:
    """Shared runtime consent gate for every provider-executing HTTP surface."""
    try:
        await catalog_service.require_runtime_consent(
            db,
            user_id=integration.user_id,
            tenant_id=integration.tenant_id,
            provider=domain,
            integration_id=integration.id,
        )
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_service_http_error(exc) from None


async def _guard_revoked_provider(
    db: AsyncSession,
    integration: Any,
    domain: str,
    *,
    machine: bool = False,
) -> None:
    """Cross-process post-load guard: never execute a revoked provider."""
    reason = await catalog_service.revoked_reason_for_provider(db, str(domain))
    if reason is None:
        return
    if integration is not None and getattr(integration, "status", None) == IntegrationStatus.ACTIVE:
        from app.services.audit.audit_service import log_audit_action

        integration.status = IntegrationStatus.ERROR
        await log_audit_action(
            tenant_id=getattr(integration, "tenant_id", None),
            user_id=getattr(integration, "user_id", None),
            action="integration.revoked_disable",
            resource_type="user_integration",
            resource_id=getattr(integration, "id", None),
            outcome="ok",
            new_value={
                "provider": str(domain),
                "reasonKey": reason,
                "trigger": "post_load_execution_check",
            },
            required=True,
            session=db,
        )
        await db.commit()
    raise HTTPException(
        status_code=403 if machine else 409,
        detail={
            "code": "integration_revoked",
            "reasonKey": reason,
            "message": "This integration has been revoked.",
        },
    )


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    quoted = f'"{etag}"'
    for raw in if_none_match.split(","):
        candidate = raw.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate in ("*", etag, quoted):
            return True
    return False


async def _active_overlay_entries(
    db: AsyncSession, current_user: TokenData, patient_id: str
) -> list[dict[str, Any]]:
    """The caller-scoped installed/enabled overlay shared by /active and /catalog."""
    stmt = select(UserIntegration).where(
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
    )
    result = await db.execute(stmt)
    integrations = result.scalars().all()

    from sqlalchemy import desc

    from app.models.user_integration import IntegrationSyncLog
    from app.services.instances.instance_status import instance_status_surface

    surfaces: dict[str, list[Any]] = {}
    if integrations:
        logs_stmt = (
            select(IntegrationSyncLog)
            .where(
                IntegrationSyncLog.integration_id.in_([i.id for i in integrations]),
            )
            .order_by(desc(IntegrationSyncLog.started_at))
            .limit(200)
        )
        for log in (await db.execute(logs_stmt)).scalars().all():
            surfaces.setdefault(str(log.integration_id), []).append(log)

    return [
        {
            "id": str(i.id),
            "domain": i.provider,
            "instance_name": i.instance_name,
            "status": i.status.value,
            "sync_status": instance_status_surface(i, surfaces.get(str(i.id), [])),
            "last_synced_at": i.last_synced_at,
        }
        for i in integrations
    ]


async def _load_available_catalog(db: AsyncSession) -> catalog_service.ResolvedCatalog:
    try:
        return await catalog_service.load_effective_catalog(db)
    except catalog_service.CatalogServiceError:
        raise _catalog_unavailable_http() from None


@router.get("/catalog/assets/{asset_id}")
async def get_catalog_asset(
    asset_id: str,
    request: Request,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Serve one bundled catalog asset by manifest id (never path-derived)."""
    from app.extensions.catalog.parse_catalog import (
        MAX_ASSET_BYTES,
        assets_dir,
        load_asset_manifest,
    )
    from app.extensions.catalog.signing import CatalogVerificationError

    await _load_available_catalog(db)
    if not asset_id or len(asset_id) > 64 or _CATALOG_ASSET_ID_RE.fullmatch(asset_id) is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "catalog_asset_not_found",
                "message": "Catalog asset not found.",
            },
        )
    try:
        manifest = load_asset_manifest()
    except CatalogVerificationError:
        raise _catalog_unavailable_http() from None
    record = manifest.assets.get(asset_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "catalog_asset_not_found",
                "message": "Catalog asset not found.",
            },
        )
    base = assets_dir()
    target = base / record.file
    try:
        resolved_base = base.resolve()
        resolved_target = target.resolve()
        resolved_target.relative_to(resolved_base)
        if target.is_symlink() or not target.is_file():
            raise OSError("asset missing")
        with target.open("rb") as handle:
            content = handle.read(MAX_ASSET_BYTES + 1)
    except (OSError, ValueError):
        raise HTTPException(
            status_code=404,
            detail={
                "code": "catalog_asset_not_found",
                "message": "Catalog asset not found.",
            },
        ) from None
    if (
        len(content) != record.bytes
        or len(content) > MAX_ASSET_BYTES
        or hashlib.sha256(content).hexdigest() != record.sha256
    ):
        raise _catalog_unavailable_http()
    etag = f'"{record.sha256}"'
    headers = {
        "Cache-Control": "private, max-age=3600",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if _etag_matches(request.headers.get("if-none-match"), record.sha256):
        return Response(status_code=304, headers=headers)
    return Response(content=content, media_type=record.media_type, headers=headers)


@router.get("/catalog")
async def get_integration_catalog(
    patient_id: str,
    request: Request,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Signed official catalog + device catalog + caller-scoped overlay."""
    resolved = await _load_available_catalog(db)
    overlay_entries = await _active_overlay_entries(db, current_user, patient_id)
    try:
        payload = catalog_service.build_catalog_payload(
            resolved,
            patient_id=patient_id,
            overlay_entries=overlay_entries,
        )
    except catalog_service.CatalogServiceError:
        raise _catalog_unavailable_http() from None
    etag = str(payload["catalogEtag"])
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=304,
            headers={"Cache-Control": "private, no-store", "ETag": f'"{etag}"'},
        )
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "private, no-store", "ETag": f'"{etag}"'},
    )


@router.get("/{domain}/documentation")
async def get_integration_documentation(
    domain: str,
    file: str | None = None,
    current_user: TokenData = Depends(get_current_user),
) -> dict[str, Any]:
    """Get the markdown documentation for an integration if it exists.

    Requires an authenticated user (any role). Path traversal is mitigated
    via ``os.path.basename``.
    """
    import json
    import os

    # We don't check if it's enabled here, so users can read docs before enabling.
    # We do check if the domain is known to the registry (discovered).
    from app.extensions.registry import domain_of, integration_registry

    manifests = integration_registry.get_all_manifests()
    if not any(domain_of(str(m.get("id", ""))) == domain for m in manifests):
        raise HTTPException(status_code=404, detail="Integration not found")

    base_path = integration_registry.base_dir(domain)

    # 1. Check for structured docs (docs-tree.json) — the extensionDocsTree
    #    form (plan 34 §10): {version, categories: [{category, items}]},
    #    validated at registration when the manifest carries the pointer.
    docs_tree_path = os.path.join(base_path, "docs", "docs-tree.json")
    if os.path.exists(docs_tree_path):
        try:
            with open(docs_tree_path) as f:
                tree = json.load(f)

            # The landing rule (plan 34 §10.4): array order is render
            # order; the first item of the first category lands unless
            # exactly one item carries index: true.
            from app.extensions.docs import landing_file, strip_raw_html

            target_file = file or landing_file(tree)

            markdown_content = ""
            if target_file:
                # Prevent directory traversal attacks
                target_file = os.path.basename(target_file)
                target_file_path = os.path.join(base_path, "docs", target_file)
                if os.path.exists(target_file_path):
                    with open(target_file_path) as f:
                        raw_markdown = f.read()
                    # The markdown law (plan 34 §10.7): no raw HTML on
                    # extension-doc surfaces — neutralized fence-aware,
                    # the post-H3 shape (app/extensions/docs.py cites it).
                    markdown_content = strip_raw_html(raw_markdown)
                else:
                    markdown_content = (
                        f"# Error\n\nCould not find file {target_file} in docs folder."
                    )

            return {"markdown": markdown_content, "tree": tree}
        except Exception as e:
            logger.error(f"Failed to parse docs-tree.json for {domain}: {e}")

    # 2. Check for single-file docs
    doc_paths = [
        os.path.join(base_path, "README.md"),
        os.path.join(base_path, "DOCS.md"),
    ]

    for path in doc_paths:
        if os.path.exists(path):
            with open(path) as f:
                return {"markdown": f.read()}

    # 3. If no file exists, return an empty string or a default message
    return {
        "markdown": f"# {domain.capitalize()} Integration\n\nNo documentation provided for this integration."
    }


#: Published-schema document cache (audit 2026-10-18 F36). The bridge schema
#: is ~212 KB; parsing it from disk on every authenticated read made this the
#: heaviest unthrottled GET in the file. Keyed by path + (mtime_ns, size) so
#: a republished artifact invalidates without a restart; the parsed document
#: is immutable by contract (no request mutates it).
_PUBLISHED_SCHEMA_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}


def _load_published_schema(path: str) -> dict[str, Any]:
    """Return the parsed published schema, re-reading only when the file changed."""
    stat = os.stat(path)
    cached = _PUBLISHED_SCHEMA_CACHE.get(path)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    with open(path) as f:
        document = json.load(f)
    _PUBLISHED_SCHEMA_CACHE[path] = (stat.st_mtime_ns, stat.st_size, document)
    return document


#: Byte-exact schema cache for the signed ``/schema`` route (BRG-028). The
#: checksum is over the bytes actually served, so this loader never
#: re-serialises the document: the committed artifact bytes are the body.
_PUBLISHED_SCHEMA_BYTES_CACHE: dict[str, tuple[int, int, bytes, str]] = {}


def _load_published_schema_bytes(path: str) -> tuple[bytes, str]:
    """Return ``(raw_bytes, sha256_hex)`` for the committed artifact."""
    stat = os.stat(path)
    cached = _PUBLISHED_SCHEMA_BYTES_CACHE.get(path)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2], cached[3]
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    _PUBLISHED_SCHEMA_BYTES_CACHE[path] = (stat.st_mtime_ns, stat.st_size, raw, digest)
    return raw, digest


@router.get("/{domain}/schema")
async def get_integration_api_schema(
    domain: str,
    current_user: TokenData = Depends(get_current_user),
    _rl=Depends(rate_limit("integration_schema", max_requests=120, window=60)),
) -> dict[str, Any]:
    """The bridge's published sub-API schema (plan 32 D11 — schema-first SDKs).

    Serves the committed, generator-extracted schema artifact for
    schema-capable extensions (today: ``health_assistant_bridge``). Same
    authenticated-user contract as ``/{domain}/documentation``; the schema
    carries no secrets — it is the wire contract the SDK model layers and
    the cross-SDK fixtures are generated from. 404 for unknown domains and
    for extensions without a schema.

    Cached + rate limited (audit 2026-10-18 F36): the parsed document is
    reused until the artifact changes, and the route shares the default
    per-IP bucket so an authenticated caller cannot stream the 212 KB
    artifact at will.
    """
    from app.extensions.registry import domain_of

    manifests = integration_registry.get_all_manifests()
    if not any(domain_of(str(m.get("id", ""))) == domain for m in manifests):
        raise HTTPException(status_code=404, detail="Integration not found")

    schema_path = os.path.join(
        integration_registry.base_dir(domain), "schema", "bridge-api.schema.json"
    )
    if not os.path.exists(schema_path):
        raise HTTPException(status_code=404, detail="No API schema published for this integration")
    try:
        return _load_published_schema(schema_path)
    except (OSError, ValueError) as e:
        # No raw exception text on this surface.
        logger.error("Failed to load published schema for %s: %s", domain, e)
        raise HTTPException(status_code=500, detail="Failed to load API schema") from e


@router.get("/{domain}/consent")
async def get_integration_consent(
    domain: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Bundled-manifest-derived consent state for one official integration."""
    try:
        entry_ctx = await catalog_service.resolve_bundled_entry_context(db, domain)
        return await catalog_service.get_catalog_consent_payload(
            db,
            tenant_id=current_user.tenant_id,
            user_id=current_user.user_id,
            binding=entry_ctx.binding,
        )
    except catalog_service.CatalogServiceError as exc:
        raise _catalog_service_http_error(exc) from None


@router.post("/{domain}/consent")
async def record_integration_consent(
    domain: str,
    body: dict[str, Any] = Body(...),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Record echo-verified consent decisions for an official integration."""
    if (
        not isinstance(body, dict)
        or "decisions" not in body
        or set(body.keys()) - {"decisions", "echo"}
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "invalid",
                "message": "the consent body must carry decisions and echo",
            },
        )
    try:
        entry_ctx = await catalog_service.resolve_bundled_entry_context(db, domain)
        await catalog_service.record_catalog_consent(
            db,
            user_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            binding=entry_ctx.binding,
            decisions=body.get("decisions"),
            echo=body.get("echo"),
            decided_by=current_user.user_id,
        )
        payload = await catalog_service.get_catalog_consent_payload(
            db,
            tenant_id=current_user.tenant_id,
            user_id=current_user.user_id,
            binding=entry_ctx.binding,
        )
        await db.commit()
        return payload
    except ExtensionError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail={"code": exc.code, "message": exc.detail}
        ) from None
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_service_http_error(exc) from None


@router.get("/{domain}/config-flow", response_model=dict[str, Any])
async def get_config_flow(
    domain: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    Get the configuration UI schema for an integration.
    """
    # Integrations are enabled by default — only an explicit admin disable blocks this.
    if await is_domain_disabled(db, domain):
        raise HTTPException(status_code=400, detail="Integration is not enabled by system admin.")

    config_flow = integration_registry.get_config_flow(domain)
    if not config_flow:
        raise HTTPException(status_code=404, detail="Integration config flow not found")

    return await config_flow.get_schema()


@router.post("/{domain}/config-flow", response_model=dict[str, Any])
async def submit_config_flow(
    domain: str,
    patient_id: str,
    payload: dict[str, Any],
    integration_id: str | None = None,
    dry_run: bool = False,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    Submit configuration data and setup the integration.

    ``dry_run=true`` validates only: no instance is created or mutated and
    no secret is persisted (plan 37 §8C / the kit G2 validate-only channel).
    """
    # Integrations are enabled by default — only an explicit admin disable blocks this.
    if await is_domain_disabled(db, domain):
        raise HTTPException(status_code=400, detail="Integration is not enabled by system admin.")

    config_flow = integration_registry.get_config_flow(domain)
    if not config_flow:
        raise HTTPException(status_code=404, detail="Integration config flow not found")

    try:
        entry_ctx = await catalog_service.resolve_bundled_entry_context(db, domain)
    except catalog_service.CatalogServiceError as exc:
        raise _catalog_service_http_error(exc) from None

    try:
        validated_config = await config_flow.validate_input(payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if dry_run:
        # Validate-only: no instance, no secret, no side effect.
        return {
            "ok": True,
            "dryRun": True,
            "fields": sorted(str(key) for key in validated_config),
        }

    # Resolve the target instance BEFORE consent and encrypting. User-entered
    # secrets are row-bound exactly like platform-provisioned machine secrets
    # (audit 2026-10-18 F21): the instance id is the cipher context, so a
    # ciphertext copied into another instance fails to decrypt. For a create
    # we mint the id here and reuse it for the row. Updating also validates
    # the target id/lookup/provider before any consent check so malformed,
    # missing or cross-provider targets return their own 4xx.
    existing: UserIntegration | None = None
    if integration_id:
        try:
            integration_uuid = UUID(integration_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid integration ID format")

        stmt = select(UserIntegration).where(
            UserIntegration.id == integration_uuid,
            UserIntegration.user_id == current_user.user_id,
            UserIntegration.patient_id == patient_id,
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        if not existing:
            raise HTTPException(status_code=404, detail="Integration instance not found")
        if not _provider_matches_domain(existing.provider, domain):
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid", "message": "Integration domain mismatch"},
            )
        instance_uuid = existing.id
    else:
        instance_uuid = uuid4()

    try:
        await catalog_service.require_runtime_consent(
            db,
            user_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            provider=domain,
            integration_id=existing.id if existing is not None else None,
        )
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_service_http_error(exc) from None

    # Extract instance_name if provided, otherwise default to domain
    instance_name = validated_config.pop("instance_name", domain.capitalize())

    # Generic: let the config flow encrypt any secret fields it declared.
    # No-op for integrations with no secret fields (no key required).
    try:
        validated_config = await config_flow.prepare_for_storage(
            validated_config, context=str(instance_uuid)
        )
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Generic: enforce per-user instance cap if the config flow declared one.
    if not integration_id and config_flow.max_instances_per_user is not None:
        from sqlalchemy import func as _func

        count_stmt = (
            select(_func.count())
            .select_from(UserIntegration)
            .where(
                UserIntegration.user_id == current_user.user_id,
                UserIntegration.provider == domain,
            )
        )
        count_res = await db.execute(count_stmt)
        existing_count = int(count_res.scalar() or 0)
        cap = config_flow.max_instances_per_user
        if existing_count >= cap:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"You already have {existing_count} instance(s) of "
                    f"{domain} configured. The per-user limit is {cap}."
                ),
            )

    generated: dict[str, str] = {}
    created_integration: UserIntegration | None = None
    # Check if this is an update to an existing instance
    if existing is not None:
        existing.user_config = validated_config
        existing.instance_name = instance_name
        integration_row = existing
    else:
        # Create new integration since we allow multiples
        # Verify the patient belongs to the user or their tenant
        stmt_patient = (
            select(Patient)
            .where(Patient.id == patient_id, Patient.tenant_id == current_user.tenant_id)
            .limit(1)
        )
        res_patient = await db.execute(stmt_patient)
        patient = res_patient.scalar_one_or_none()

        if not patient:
            raise HTTPException(status_code=400, detail="Invalid Patient record.")

        # OAuth integrations start PENDING only when THIS instance actually
        # needs the OAuth round-trip (auth_mode == "smart"). Tokenless instances
        # (auth_mode == "none", e.g. a local HAPI FHIR) go straight to ACTIVE.
        needs_oauth = config_flow.is_oauth and validated_config.get("auth_mode", "smart") == "smart"

        # Audit 2026-08 H1/H2: every webhook- or API-capable instance is
        # provisioned with a machine secret (HMAC) — the integration UUID is
        # an identifier, never a credential. The plaintext is returned ONCE
        # here (like OAuth client secrets) and stored Fernet-encrypted with
        # the instance id as context binding. The machine routes below
        # reject instances without a configured secret.
        provider = integration_registry.get_provider(domain)
        wants_webhook = provider is not None and _declared_inbound(provider, "inbound-webhook")
        wants_api = provider is not None and _declared_inbound(provider, "inbound-api")
        try:
            from app.extensions.sdk.secrets import SecretCipher

            cipher = SecretCipher.from_settings()
            if wants_webhook and not validated_config.get("webhook_secret"):
                generated["webhook_secret"] = _generate_integration_secret()
                validated_config["webhook_secret"] = cipher.encrypt_value(
                    generated["webhook_secret"], context=str(instance_uuid)
                )
            if wants_api and not validated_config.get("api_secret"):
                generated["api_secret"] = _generate_integration_secret()
                validated_config["api_secret"] = cipher.encrypt_value(
                    generated["api_secret"], context=str(instance_uuid)
                )
        except RuntimeError:
            # No Fernet key configured — the machine routes will 503 rather
            # than accept UUID-only traffic (fail-closed).
            logger.warning(
                "HA_DATA_KEY unset; cannot provision machine secret "
                "for %s instance. Webhook/API routes will refuse this instance.",
                domain,
            )

        new_integration = UserIntegration(
            id=instance_uuid,
            user_id=current_user.user_id,
            patient_id=patient.id,
            provider=domain,
            instance_name=instance_name,
            status=IntegrationStatus.PENDING if needs_oauth else IntegrationStatus.ACTIVE,
            user_config=validated_config,
            tenant_id=current_user.tenant_id,
        )
        db.add(new_integration)
        integration_row = new_integration
        created_integration = new_integration

    try:
        from app.services.integration.integration_principals import (
            provision_for_integration,
        )

        await provision_for_integration(db, integration_row, actor_id=current_user.user_id)
    except Exception:
        await db.rollback()
        raise

    # Credential-store slots (plan 8 W1): flows that collect a secret for
    # ``integration_credentials`` seal it here — after the instance row
    # exists (the cipher context is the instance id) and before commit, so
    # the stored user_config never carries credential material. A failure
    # aborts the whole submit: a credential that cannot be sealed must not
    # fall back to plaintext storage.
    try:
        await config_flow.store_credentials(db, integration_row, validated_config)
    except RuntimeError as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=f"Credential could not be sealed: {e}")
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Storing the credential failed.")

    if created_integration is not None:
        from app.services.audit.audit_service import log_audit_action

        await log_audit_action(
            tenant_id=current_user.tenant_id,
            user_id=current_user.user_id,
            action="integration.catalog_install",
            resource_type="user_integration",
            resource_id=created_integration.id,
            outcome="ok",
            new_value={
                "provider": domain,
                "extensionId": entry_ctx.binding.extension_id,
                "version": entry_ctx.binding.version,
                "manifestDigest": entry_ctx.binding.manifest_digest,
                "capabilities": list(entry_ctx.binding.capabilities),
            },
            required=True,
            session=db,
        )

    await db.commit()
    response_payload: dict[str, Any] = {"message": "Integration configured successfully."}
    if generated:
        # Show-once machine secrets (mirrors OAuth client-secret UX).
        response_payload.update(generated)
        response_payload["secret_notice"] = (
            "Store these secrets now — they are shown only once and are "
            "required to sign webhook/API requests (HMAC-SHA256)."
        )
    return response_payload


# ---------------- OAuth round-trip (opt-in via config_flow.is_oauth) ----------------


async def _load_enabled_oauth(domain: str, db: AsyncSession, *, current_user: TokenData):
    """Resolve the enabled OAuth integration after catalog, revocation and consent gates."""
    # Integrations are enabled by default — only an explicit admin disable blocks this.
    if await is_domain_disabled(db, domain):
        raise HTTPException(status_code=400, detail="Integration is not enabled by system admin.")
    try:
        await catalog_service.resolve_bundled_entry_context(db, domain)
        await catalog_service.require_runtime_consent(
            db,
            user_id=current_user.user_id,
            tenant_id=current_user.tenant_id,
            provider=domain,
        )
    except catalog_service.CatalogServiceError as exc:
        await db.rollback()
        raise _catalog_service_http_error(exc) from None
    provider = integration_registry.get_provider(domain)
    config_flow = integration_registry.get_config_flow(domain)
    if not provider or not config_flow:
        raise HTTPException(status_code=404, detail="Integration not loaded.")
    if not getattr(config_flow, "is_oauth", False):
        raise HTTPException(status_code=400, detail=f"{domain} is not an OAuth integration.")
    return provider, config_flow


@router.post("/{domain}/oauth/start")
async def oauth_start(
    domain: str,
    integration_id: str,
    patient_id: str,
    request: Request,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Begin the OAuth Authorization Code flow: discover + DCR + authorize URL.

    The caller (frontend) redirects the user's browser to the returned
    ``authorize_url``. The PKCE verifier + SMART endpoints + ``integration_id``/
    ``user_id`` are stored under an opaque ``state`` in Redis (short TTL).
    """
    provider, _ = await _load_enabled_oauth(domain, db, current_user=current_user)

    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID format")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
    )
    existing = (await db.execute(stmt)).scalar_one_or_none()
    if not existing:
        raise HTTPException(status_code=404, detail="Integration instance not found")
    if existing.provider != domain:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid", "message": "Integration domain mismatch"},
        )

    # INT-M4 (audit 2026-08): pin the redirect URI to the configured
    # public APP_URL — never the client-supplied Host header (DCR
    # registration poisoning).
    from app.core.config import get_settings as _gs

    app_url = (_gs().APP_URL or str(request.base_url).rstrip("/")).rstrip("/")
    redirect_uri = f"{app_url}/api/v1/integrations/{domain}/oauth/callback"
    try:
        authorize_url, state = await provider.begin_oauth(
            existing,
            redirect_uri,
            extra_state={
                "integration_id": str(existing.id),
                "user_id": str(current_user.user_id),
                "tenant_id": str(current_user.tenant_id),
            },
        )
    except ExtensionError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return {"authorize_url": authorize_url, "state": state}


@router.get("/{domain}/oauth/callback")
async def oauth_callback(
    domain: str,
    state: str,
    code: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rl=Depends(rate_limit("integration_oauth_callback", max_requests=30, window=60)),
):
    """OAuth callback (browser redirect) — secured by state **and session**.

    Consumes the one-shot ``state`` (which carries ``integration_id``),
    verifies the completing browser is the principal that started the flow
    (ADR-0052 §3 / E12 — same rule as the calendar lane), exchanges the code
    for tokens via the provider, persists them encrypted, flips the instance
    to ACTIVE, then 302-redirects to the SPA ``/connected`` landing.
    """
    provider, _ = await _load_enabled_oauth(domain, db, current_user=current_user)

    pending = await OAuthStateStore().consume(state)
    if not pending:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state.")

    integration_id = pending.get("integration_id")
    user_id = pending.get("user_id")
    if not integration_id or not user_id:
        raise HTTPException(status_code=400, detail="Malformed OAuth state payload.")

    try:
        integration_uuid = UUID(integration_id)
        user_uuid = UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Malformed identifiers in OAuth state.")

    # Bind-CSRF: the browser completing the flow must be the user who
    # started it. The state was already burned above, so a refused flow
    # cannot be replayed.
    if str(current_user.user_id) != str(user_uuid):
        raise HTTPException(
            status_code=403,
            detail="This OAuth state belongs to a different session — flow refused.",
        )

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid, UserIntegration.user_id == user_uuid
    )
    integration = (await db.execute(stmt)).scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration instance not found.")
    if integration.provider != domain:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid", "message": "Integration domain mismatch"},
        )

    try:
        await provider.complete_oauth(integration, pending, code)
    except ExtensionError:
        redirect = (
            f"{_frontend_origin()}/integrations/{domain}/connected"
            f"?integration_id={integration_id}&status=error"
        )
        return Response(status_code=302, headers={"Location": redirect})

    if integration.status == IntegrationStatus.PENDING:
        integration.status = IntegrationStatus.ACTIVE
    await db.commit()

    redirect = (
        f"{_frontend_origin()}/integrations/{domain}/connected"
        f"?integration_id={integration_id}&status=connected"
    )
    return Response(status_code=302, headers={"Location": redirect})


@router.get("/instance/{integration_id}/details")
async def get_integration_details(
    integration_id: str,
    patient_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get detailed information about an active integration."""
    from sqlalchemy import desc, func

    from app.models.biomarker_model import BiomarkerDefinition
    from app.models.examination_model import ExaminationModel
    from app.models.fhir.patient import Observation
    from app.models.user_integration import IntegrationSyncLog, UserIntegration

    try:
        integration_uuid = UUID(integration_id)
        patient_uuid = UUID(patient_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid UUID format for user or patient")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_uuid,
    )
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found or not active")

    domain = integration.provider

    # Fetch sync logs
    logs_stmt = (
        select(IntegrationSyncLog)
        .where(IntegrationSyncLog.integration_id == integration.id)
        .order_by(desc(IntegrationSyncLog.started_at))
        .limit(20)
    )
    logs_result = await db.execute(logs_stmt)
    sync_logs = logs_result.scalars().all()

    from sqlalchemy import or_

    # Fetch exposed items (distinct biomarkers synced by this integration)
    # Match on the Integration UUID reference OR the domain display name
    obs_stmt = (
        select(
            Observation.biomarker_id,
            func.max(Observation.effective_datetime).label("last_seen"),
        )
        .where(
            Observation.tenant_id == integration.tenant_id,
            Observation.subject["reference"].astext == f"Patient/{patient_id}",
            or_(
                Observation.performer[0]["reference"].astext == f"Integration/{integration.id}",
                Observation.performer[0]["display"].astext == domain,
            ),
            Observation.biomarker_id.isnot(None),
        )
        .group_by(Observation.biomarker_id)
    )

    obs_res = await db.execute(obs_stmt)
    exposed_rows = obs_res.all()

    exposed_items = []
    b_defs = {}
    if exposed_rows:
        b_ids = [row[0] for row in exposed_rows]
        b_stmt = select(BiomarkerDefinition).where(BiomarkerDefinition.id.in_(b_ids))
        b_res = await db.execute(b_stmt)
        b_defs = {b.id: b for b in b_res.scalars().all()}

        for row in exposed_rows:
            b_id = row[0]
            last_seen = row[1]
            if b_id in b_defs:
                b = b_defs[b_id]
                exposed_items.append(
                    {
                        "id": str(b.id),
                        "name": b.name,
                        "slug": b.slug,
                        "class_concept_name": b.class_concept.name if b.class_concept else None,
                        "last_seen": last_seen.isoformat() if last_seen else None,
                    }
                )

    # Fetch recent actual measurements
    recent_obs_stmt = (
        select(Observation)
        .where(
            Observation.tenant_id == integration.tenant_id,
            Observation.subject["reference"].astext == f"Patient/{patient_id}",
            or_(
                Observation.performer[0]["reference"].astext == f"Integration/{integration.id}",
                Observation.performer[0]["display"].astext == domain,
            ),
            Observation.biomarker_id.isnot(None),
        )
        .order_by(desc(Observation.effective_datetime))
        .limit(30)
    )

    recent_obs_res = await db.execute(recent_obs_stmt)
    recent_obs = recent_obs_res.scalars().all()

    recent_data = []
    for obs in recent_obs:
        b_name = (
            b_defs.get(obs.biomarker_id).name
            if obs.biomarker_id in b_defs
            else obs.code.get("text", "Unknown Metric")
        )
        b_slug = b_defs.get(obs.biomarker_id).slug if obs.biomarker_id in b_defs else None
        unit = obs.value_quantity.get("unit", "") if obs.value_quantity else ""
        recent_data.append(
            {
                "id": str(obs.id),
                "date": obs.effective_datetime.isoformat() if obs.effective_datetime else None,
                "sync_time": obs.created_at.isoformat()
                if hasattr(obs, "created_at") and obs.created_at
                else None,
                "metric": b_name,
                "slug": b_slug,
                "biomarker_id": str(obs.biomarker_id) if obs.biomarker_id else None,
                "value": obs.raw_value,
                "unit": unit,
                "examination_id": str(obs.examination_id) if obs.examination_id else None,
            }
        )

    # Fetch synced examinations
    exam_stmt = (
        select(ExaminationModel)
        .where(
            ExaminationModel.tenant_id == integration.tenant_id,
            ExaminationModel.patient_id == patient_uuid,
            ExaminationModel.source_integration_id == integration.id,
        )
        .order_by(desc(ExaminationModel.examination_date))
    )

    exam_res = await db.execute(exam_stmt)
    synced_examinations = [exam.to_dict() for exam in exam_res.scalars().all()]

    provider = integration_registry.get_provider(domain)
    custom_actions = []
    if provider and hasattr(provider, "get_custom_actions"):
        custom_actions = provider.get_custom_actions()

    # Generic: let the config flow mask secret fields before returning to UI.
    config_flow = integration_registry.get_config_flow(domain)
    if config_flow:
        returned_config = config_flow.prepare_for_read(integration.user_config or {})
    else:
        returned_config = integration.user_config

    # Read-side twin of ``_resolve_secret_field``'s undeclared-wrapper
    # handling: platform-provisioned machine secrets (audit 2026-08 H1/H2)
    # are stored encrypted even when the flow doesn't declare them, and the
    # plaintext is show-once at creation/rotation — details must never echo
    # the ciphertext wrapper.
    from app.extensions.sdk.secrets import mask_wrapped_secrets

    returned_config = mask_wrapped_secrets(returned_config or {}, ("api_secret", "webhook_secret"))

    # Surface the last push result + per-stream sync health. Cursors/health are
    # rows in ``integration_sync_state`` (plan 8 W1): the old
    # ``user_config["_sync_state"]`` JSONB bag is gone.
    from app.models.enums import IntegrationSyncStream
    from app.models.user_integration import IntegrationSyncState
    from app.services.integration.integration_sync_state import stream_health

    push_row = (
        await db.execute(
            select(IntegrationSyncState.cursor_value).where(
                IntegrationSyncState.user_integration_id == integration.id,
                IntegrationSyncState.stream == IntegrationSyncStream.OBSERVATIONS,
                IntegrationSyncState.cursor_key == "push_result",
            )
        )
    ).scalar_one_or_none()
    push_status = json.loads(push_row) if push_row else None

    from app.services.instances.instance_status import instance_status_surface

    return {
        "id": str(integration.id),
        "domain": integration.provider,
        "instance_name": integration.instance_name,
        "status": integration.status.value,
        "sync_status": instance_status_surface(integration, sync_logs),
        "streams": await stream_health(db, integration),
        "user_config": returned_config,
        "is_debug_enabled": integration.is_debug_enabled,
        "last_synced_at": integration.last_synced_at.isoformat()
        if integration.last_synced_at
        else None,
        "sync_direction": (integration.user_config or {}).get("sync_direction"),
        "push_status": push_status,
        "sync_history": [
            {
                "id": str(log.id),
                "status": log.status,
                "records_synced": log.records_synced,
                "started_at": log.started_at.isoformat(),
                "completed_at": log.completed_at.isoformat() if log.completed_at else None,
                "error_message": log.error_message,
            }
            for log in sync_logs
        ],
        "exposed_items": exposed_items,
        "recent_data": recent_data,
        "synced_examinations": synced_examinations,
        "custom_actions": custom_actions,
    }


@router.get("/instance/{integration_id}/diagnostics")
async def get_integration_diagnostics(
    integration_id: str,
    patient_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Caller-scoped diagnostics from existing sync state/log rows (no secrets)."""
    from app.services.integration.integration_diagnostics import build_diagnostics

    try:
        integration_uuid = UUID(integration_id)
        patient_uuid = UUID(patient_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid", "message": "Invalid UUID format for integration or patient"},
        )
    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_uuid,
        UserIntegration.tenant_id == current_user.tenant_id,
    )
    integration = (await db.execute(stmt)).scalar_one_or_none()
    if not integration:
        raise HTTPException(
            status_code=404,
            detail={"code": "integration_not_found", "message": "Integration not found."},
        )
    return await build_diagnostics(db, integration)


@router.get("/instance/{integration_id}/debug-logs")
async def get_integration_debug_logs(
    integration_id: str,
    patient_id: str,
    limit: int = 200,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Fetch debug logs for a specific integration instance."""
    from sqlalchemy import desc

    from app.models.user_integration import IntegrationDebugLog, UserIntegration

    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    # Verify ownership
    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
    )
    result = await db.execute(stmt)
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Integration not found")

    logs_stmt = (
        select(IntegrationDebugLog)
        .where(IntegrationDebugLog.integration_id == integration_uuid)
        .order_by(desc(IntegrationDebugLog.timestamp))
        .limit(limit)
    )

    logs_result = await db.execute(logs_stmt)
    debug_logs = logs_result.scalars().all()

    return [
        {
            "id": str(log.id),
            "timestamp": log.timestamp.isoformat(),
            "level": log.level,
            "title": log.title,
            "payload": log.payload,
        }
        for log in debug_logs
    ]


@router.post("/instance/{integration_id}/toggle-debug")
async def toggle_integration_debug(
    integration_id: str,
    patient_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Toggle debug mode for a specific integration instance."""
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
    )
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    integration.is_debug_enabled = not integration.is_debug_enabled
    await db.commit()
    return {
        "message": f"Debug mode {'enabled' if integration.is_debug_enabled else 'disabled'}.",
        "is_debug_enabled": integration.is_debug_enabled,
    }


async def _load_owned_instance_for_lifecycle(
    db: AsyncSession,
    integration_id: str,
    *,
    current_user: TokenData,
    patient_id: str | None = None,
) -> UserIntegration:
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid", "message": "Invalid integration ID"},
        )
    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.tenant_id == current_user.tenant_id,
    )
    if patient_id is not None:
        try:
            patient_uuid = UUID(patient_id)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid", "message": "Invalid patient ID"},
            )
        stmt = stmt.where(UserIntegration.patient_id == patient_uuid)
    integration = (await db.execute(stmt)).scalar_one_or_none()
    if not integration:
        raise HTTPException(
            status_code=404,
            detail={"code": "integration_not_found", "message": "Integration not found."},
        )
    return integration


@router.post("/instance/{integration_id}/pause")
async def pause_integration(
    integration_id: str,
    patient_id: str | None = None,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Pause an instance: the sync beat, machine routes and overlay skip it."""
    from app.services.audit.audit_service import log_audit_action

    integration = await _load_owned_instance_for_lifecycle(
        db, integration_id, current_user=current_user, patient_id=patient_id
    )
    if integration.status == IntegrationStatus.PAUSED:
        return {
            "id": str(integration.id),
            "domain": integration.provider,
            "status": IntegrationStatus.PAUSED.value,
            "message": "Integration is already paused.",
        }
    try:
        await catalog_service.assert_integration_installable(db, integration.provider)
    except catalog_service.CatalogServiceError as exc:
        raise _catalog_service_http_error(exc) from None
    previous_status = (
        integration.status.value
        if hasattr(integration.status, "value")
        else str(integration.status)
    )
    integration.status = IntegrationStatus.PAUSED
    await log_audit_action(
        tenant_id=integration.tenant_id,
        user_id=current_user.user_id,
        action="integration.pause",
        resource_type="user_integration",
        resource_id=integration.id,
        outcome="ok",
        new_value={
            "provider": integration.provider,
            "previousStatus": previous_status,
            "status": IntegrationStatus.PAUSED.value,
        },
        required=True,
        session=db,
    )
    await db.commit()
    return {
        "id": str(integration.id),
        "domain": integration.provider,
        "status": IntegrationStatus.PAUSED.value,
        "message": "Integration paused.",
    }


@router.post("/instance/{integration_id}/resume")
async def resume_integration(
    integration_id: str,
    patient_id: str | None = None,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Resume an instance after re-checking revocation, compatibility and consent."""
    from app.services.audit.audit_service import log_audit_action

    integration = await _load_owned_instance_for_lifecycle(
        db, integration_id, current_user=current_user, patient_id=patient_id
    )
    entry_ctx: catalog_service.BundledEntryContext | None
    try:
        entry_ctx = await catalog_service.resolve_bundled_entry_context(db, integration.provider)
    except catalog_service.CatalogServiceError as exc:
        if exc.code in ("integration_not_bundled", "integration_not_found"):
            try:
                await catalog_service.assert_integration_installable(db, integration.provider)
            except catalog_service.CatalogServiceError as rev_exc:
                await db.rollback()
                raise _catalog_service_http_error(rev_exc) from None
            entry_ctx = None
        else:
            await db.rollback()
            raise _catalog_service_http_error(exc) from None
    if entry_ctx is not None:
        try:
            await catalog_service.require_runtime_consent(
                db,
                user_id=current_user.user_id,
                tenant_id=current_user.tenant_id,
                provider=integration.provider,
                integration_id=integration.id,
            )
        except catalog_service.CatalogServiceError as exc:
            await db.rollback()
            raise _catalog_service_http_error(exc) from None
    if integration.status == IntegrationStatus.ACTIVE:
        return {
            "id": str(integration.id),
            "domain": integration.provider,
            "status": IntegrationStatus.ACTIVE.value,
            "message": "Integration is already enabled.",
        }
    previous_status = (
        integration.status.value
        if hasattr(integration.status, "value")
        else str(integration.status)
    )
    integration.status = IntegrationStatus.ACTIVE
    audit_value: dict[str, Any] = {
        "provider": integration.provider,
        "previousStatus": previous_status,
        "status": IntegrationStatus.ACTIVE.value,
    }
    if entry_ctx is not None:
        audit_value.update(
            {
                "extensionId": entry_ctx.binding.extension_id,
                "version": entry_ctx.binding.version,
                "manifestDigest": entry_ctx.binding.manifest_digest,
            }
        )
    await log_audit_action(
        tenant_id=integration.tenant_id,
        user_id=current_user.user_id,
        action="integration.enable",
        resource_type="user_integration",
        resource_id=integration.id,
        outcome="ok",
        new_value=audit_value,
        required=True,
        session=db,
    )
    await db.commit()
    return {
        "id": str(integration.id),
        "domain": integration.provider,
        "status": IntegrationStatus.ACTIVE.value,
        "message": "Integration enabled.",
    }


@router.delete("/instance/{integration_id}")
async def remove_integration(
    integration_id: str,
    patient_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    Remove an active integration instance.
    """
    try:
        integration_uuid = UUID(integration_id)
        patient_uuid = UUID(patient_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid", "message": "Invalid UUID format for integration or patient"},
        )

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_uuid,
        UserIntegration.tenant_id == current_user.tenant_id,
    )
    result = await db.execute(stmt)
    existing = result.scalar_one_or_none()

    if not existing:
        raise HTTPException(
            status_code=404,
            detail={"code": "integration_not_found", "message": "Integration not found"},
        )

    # Best-effort token revocation on disconnect (RFC 7009) — prevents stale
    # tokens from lingering on the remote server. Wrapped in try/except so a
    # revocation failure never blocks the delete.
    provider = integration_registry.get_provider(existing.provider)
    if provider and hasattr(provider, "revoke"):
        try:
            await provider.revoke(existing)
        except Exception:
            logger.warning("Token revocation failed for %s — deleting anyway", integration_id)

    # W3.4: a link dies with the credential that minted it. Revoke inside the
    # delete transaction, before the integration row goes, so a copied bridge
    # secret cannot leave a live PHI link behind.
    from app.services.clinical.share_link_service import revoke_share_links_for_integration

    await revoke_share_links_for_integration(
        db, integration_id=existing.id, tenant_id=existing.tenant_id
    )

    from app.services.integration.integration_principals import (
        active_principal_for_integration,
        delete_for_integration,
        revoke_principal,
    )

    principal = await active_principal_for_integration(db, existing)
    if principal is not None:
        await revoke_principal(
            db,
            tenant_id=existing.tenant_id,
            principal_id=principal.id,
            actor_id=current_user.user_id,
        )
    # The principal row cannot survive the connector: the FK would null
    # ``integration_id`` on an ``integration``-kind row, which the check
    # constraint refuses. Revocation above is the audited accountability
    # record; the row itself goes with the connector.
    await delete_for_integration(db, tenant_id=existing.tenant_id, integration_id=existing.id)

    revoked_patient_id = existing.patient_id
    revoked_tenant_id = existing.tenant_id
    revoked_integration_id = existing.id

    # W3.0.14: tell the patient's owner the app's connection stopped working so
    # the companion can purge the reported connector. Emitted BEFORE the row is
    # deleted: the notice's delivery (Celery) resolves the owner's push targets
    # afterwards, and a device that was bound to this integration must still be
    # there to receive it. The FK is ON DELETE SET NULL (migration 0042), so the
    # device row survives the delete — only the binding is cleared.
    #
    # A device bound to a *deleted* connector must not keep receiving for the
    # 365-day retention window: its id rides the notice's server-only
    # ``source_ref`` and the row is deactivated with this delete. The worker
    # still reaches the deactivated row for this one notice via the id, and a
    # different live integration's target is untouched.
    from app.models.notification import MobilePushTarget
    from app.services.notifications.revocation_signal import emit_access_revoked

    target_ids = list(
        (
            await db.execute(
                select(MobilePushTarget.id).where(
                    MobilePushTarget.integration_id == existing.id,
                    MobilePushTarget.challenge_id.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )

    await emit_access_revoked(
        tenant_id=revoked_tenant_id,
        patient_id=revoked_patient_id,
        connection_id=revoked_integration_id,
        retire_push_target_ids=target_ids,
    )

    from app.services.audit.audit_service import log_audit_action

    retention = {
        "deleted": [
            "integration_instance",
            "integration_credentials",
            "integration_sync_state",
            "integration_sync_history",
            "integration_debug_logs",
            "integration_principal",
        ],
        "retained": [
            "stored_observations_and_clinical_records",
            "consent_decisions",
            "audit_events",
            "revoked_share_links",
            "deactivated_mobile_push_targets",
        ],
    }
    await log_audit_action(
        tenant_id=existing.tenant_id,
        user_id=current_user.user_id,
        action="integration.uninstall",
        resource_type="user_integration",
        resource_id=existing.id,
        outcome="ok",
        new_value={
            "provider": existing.provider,
            "dataRetention": retention,
        },
        required=True,
        session=db,
    )

    await db.delete(existing)
    # Flush so the FK's SET NULL has run before deciding which targets are
    # still unbound; the ``integration_id IS NULL`` guard means a target that
    # concurrently re-bound to a live integration is never retired.
    await db.flush()
    if target_ids:
        await db.execute(
            update(MobilePushTarget)
            .where(
                MobilePushTarget.id.in_(target_ids),
                MobilePushTarget.integration_id.is_(None),
            )
            .values(
                is_active=False,
                updated_at=datetime.datetime.now(datetime.UTC),
            )
        )
    await db.commit()
    return {
        "message": "Integration removed successfully.",
        "dataRetention": retention,
    }


@router.post("/instance/{integration_id}/action/{action_id}")
async def execute_custom_action(
    integration_id: str,
    action_id: str,
    patient_id: str,
    payload: dict[str, Any] | None = Body(default=None),
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Execute a custom action defined by the integration provider.

    ``payload`` is an optional JSON body of action inputs (e.g.
    ``{"query": "Smith"}`` for a patient-search action). It is spread as
    keyword arguments into ``provider.execute_custom_action``. Actions
    that take no input (the historical behaviour) are sent with no body
    and receive no kwargs — fully backward compatible.
    """
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
    )
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")

    domain = integration.provider
    await _guard_revoked_provider(db, integration, domain)
    if integration.status != IntegrationStatus.ACTIVE:
        raise HTTPException(
            status_code=409,
            detail={"code": "integration_not_active", "message": "Integration is not active."},
        )
    provider = integration_registry.get_provider(domain)
    if not provider:
        raise HTTPException(status_code=404, detail="Integration provider not loaded")

    await _guard_runtime_consent(db, integration, domain)

    if not hasattr(provider, "execute_custom_action"):
        raise HTTPException(status_code=400, detail="Provider does not support custom actions")

    try:
        # Cursors/health are rows: hydrate the instance buffer, run the
        # action, flush the dirty cursor writes in the same transaction.
        from app.services.integration.integration_sync_state import flush as flush_cursors
        from app.services.integration.integration_sync_state import hydrate

        await hydrate(db, integration)
        response = await provider.execute_custom_action(integration, action_id, **(payload or {}))
        await flush_cursors(db, integration)
        await db.commit()
        return response
    except NotImplementedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Custom action {action_id} failed for {domain}: {e}")
        raise HTTPException(status_code=500, detail=f"Action failed: {e!s}")


@router.post("/{domain}/notification-action/{integration_id}/{action_id}")
async def execute_notification_action(
    domain: str,
    integration_id: str,
    action_id: str,
    payload: dict[str, Any] | None = None,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Dispatch a clicked notification action button to the provider.

    Triggered by the notification detail modal when a user clicks an action
    of ``type="post"`` (the endpoint path is the action's ``endpoint`` URL).
    Routes to ``provider.handle_notification_action(integration, action_id,
    payload)`` — providers return an ActionResult dict that the frontend
    renders as a follow-up modal.

    Tenant-scoped to the caller (must own the integration).
    """
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
    )
    integration = (await db.execute(stmt)).scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")
    if integration.provider != domain:
        raise HTTPException(status_code=400, detail="Integration domain mismatch")

    await _guard_revoked_provider(db, integration, domain)
    if integration.status != IntegrationStatus.ACTIVE:
        raise HTTPException(
            status_code=409,
            detail={"code": "integration_not_active", "message": "Integration is not active."},
        )
    provider = integration_registry.get_provider(domain)
    if provider is None:
        raise HTTPException(status_code=404, detail="Integration provider not loaded")
    await _guard_runtime_consent(db, integration, domain)
    from app.extensions.registry import integration_registry as _registry

    if not _registry.has_capability(getattr(provider, "domain", ""), "notify"):
        raise HTTPException(
            status_code=400,
            detail="Provider does not support notification actions",
        )

    try:
        response = await provider.handle_notification_action(integration, action_id, payload or {})
        # Persist any provider-side state changes (cursor bumps, ack flags, etc.)
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(integration, "user_config")
        await db.commit()
        return response
    except NotImplementedError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("Notification action %s failed for %s: %s", action_id, domain, e)
        raise HTTPException(status_code=500, detail=f"Action failed: {e!s}")


# ---------------------------------------------------------------------------
# Integration proposals (HITL — workstream G)
# ---------------------------------------------------------------------------


async def _load_owned_integration(
    integration_id: str,
    *,
    current_user: TokenData,
    db: AsyncSession,
    require_active: bool = False,
) -> UserIntegration:
    """Load a ``UserIntegration`` row scoped to the requesting user.

    The triple ``(id, user_id, tenant_id)`` is the de-facto ownership
    check used across this endpoint. Raises ``HTTPException(404)`` if the
    row doesn't exist or doesn't belong to the caller.

    Set ``require_active=True`` to additionally require
    ``status=IntegrationStatus.ACTIVE`` (e.g. the manual-sync endpoint
    needs an active instance; the proposal endpoints accept any owned
    integration so a paused instance's pending proposals are still
    reviewable).
    """
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.tenant_id == current_user.tenant_id,
    )
    if require_active:
        stmt = stmt.where(UserIntegration.status == IntegrationStatus.ACTIVE)
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()
    if integration is None:
        raise HTTPException(
            status_code=404,
            detail="Integration instance not found for this user.",
        )
    return integration


@router.get(
    "/instance/{integration_id}/proposals",
    response_model=list[dict[str, Any]],
)
async def list_integration_proposals(
    integration_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> Any:
    """List HITL proposals for an integration instance.

    Optional ``status`` filter accepts a ``ProposalStatus`` value (``proposed``
    / ``approved`` / ``applied`` / ``rejected`` / ``failed`` / ``expired`` /
    ``superseded``). The endpoint returns proposals regardless of integration
    state so a paused integration's pending queue is still reviewable.
    """
    from app.models.enums import ProposalStatus
    from app.schemas.integration_proposal import proposal_response
    from app.services.integration import integration_proposal_service as proposal_svc

    integration = await _load_owned_integration(integration_id, current_user=current_user, db=db)

    status_filter: ProposalStatus | None = None
    if status is not None:
        try:
            status_filter = ProposalStatus(status.lower())
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=(f"Unknown status {status!r}. Valid: {[s.value for s in ProposalStatus]}"),
            )

    proposals = await proposal_svc.list_proposals(
        db,
        integration_id=integration.id,
        status=status_filter,
        limit=limit,
        offset=offset,
    )
    return [proposal_response(p) for p in proposals]


@router.get(
    "/instance/{integration_id}/proposals/{proposal_id}",
    response_model=dict[str, Any],
)
async def get_integration_proposal(
    integration_id: str,
    proposal_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Fetch one HITL proposal by id (scoped to the owned integration)."""
    from app.schemas.integration_proposal import proposal_response
    from app.services.integration import integration_proposal_service as proposal_svc

    integration = await _load_owned_integration(integration_id, current_user=current_user, db=db)
    try:
        proposal_uuid = UUID(proposal_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid proposal ID")

    proposal = await proposal_svc.get_proposal(
        db, integration_id=integration.id, proposal_id=proposal_uuid
    )
    if proposal is None:
        raise HTTPException(status_code=404, detail="Proposal not found")
    return proposal_response(proposal)


@router.post(
    "/instance/{integration_id}/proposals/{proposal_id}/resolve",
    response_model=dict[str, Any],
)
async def resolve_integration_proposal(
    integration_id: str,
    proposal_id: str,
    body: dict[str, Any],
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Resolve a pending HITL proposal.

    Body shape (``IntegrationProposalResolveRequest``):

    .. code-block:: json

        {
          "action": "approve" | "reject" | "cancel",
          "payload": {"...": "..."},   // optional override on approve
          "note": "free-text reason"   // optional audit note
        }

    - ``approve`` → validate the payload against the kind's contract schema,
      then apply it through the kind's server-side resolver (catalog service or
      the canonical clinical service). ``applied`` on success, ``failed`` on an
      apply error.
    - ``reject`` / ``cancel`` → ``rejected``, no apply.

    Idempotent: repeating the recorded outcome returns the stored result (200);
    a conflicting decision on a terminal row returns 409.
    """
    from app.models.enums import Role
    from app.schemas.integration_proposal import (
        IntegrationProposalResolveRequest,
        proposal_response,
    )
    from app.services.integration import integration_proposal_service as proposal_svc
    from app.services.proposals.proposal_resolvers import ProposalApplyError
    from app.services.proposals.proposal_service import ProposalPayloadInvalid, UnknownProposalKind
    from app.services.proposals.proposal_state import (
        IllegalProposalTransition,
        ProposalConflict,
    )

    integration = await _load_owned_integration(integration_id, current_user=current_user, db=db)
    try:
        proposal_uuid = UUID(proposal_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid proposal ID")

    try:
        req = IntegrationProposalResolveRequest(**body)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid resolve body: {exc}")

    # Catalog writes (biomarker / medication / concept / edge) require
    # ADMIN+ under the catalog policy. Patient-record writes are gated by the
    # same rule (a USER can review but not approve a write).
    if req.action == "approve" and current_user.role == Role.USER.value:
        raise HTTPException(
            status_code=403,
            detail=("Approving proposals requires ADMIN or higher. Ask a tenant admin to review."),
        )

    provider = integration_registry.get_provider(integration.provider)
    if req.action == "approve" and provider is not None:
        await _guard_runtime_consent(db, integration, integration.provider)

    try:
        result = await proposal_svc.resolve_proposal(
            db,
            integration=integration,
            proposal_id=proposal_uuid,
            action=req.action,
            actor=current_user,
            payload_override=req.payload,
            note=req.note,
            provider=provider,
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Proposal not found")
    except ProposalConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except (
        IllegalProposalTransition,
        ProposalPayloadInvalid,
        UnknownProposalKind,
        ProposalApplyError,
    ) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    response = proposal_response(result.proposal)
    response["applied_entity_id"] = (
        str(result.applied_entity_id) if result.applied_entity_id else None
    )
    response["error"] = result.error
    return response


@router.post("/instance/{integration_id}/rotate-secret")
async def rotate_instance_secret(
    integration_id: str,
    patient_id: str,
    field: str = "api_secret",
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """Rotate a machine (HMAC) secret for an integration instance.

    Audit 2026-08 H1/H2 pairing follow-up: the stored plaintext can never be
    re-displayed (Fernet-encrypted, row-bound), so the recovery path for
    instances created before mandatory secrets — or whose creation-time
    plaintext was lost — is rotation. Mints a fresh secret, stores it
    encrypted with the instance id as context, and returns the plaintext
    EXACTLY ONCE. The previous secret stops working immediately.

    ``field``: ``api_secret`` (default; bridge/API-proxy clients) or
    ``webhook_secret`` (inbound webhook senders).
    """
    if field not in ("api_secret", "webhook_secret"):
        raise HTTPException(status_code=400, detail="field must be api_secret or webhook_secret")

    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
    )
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration instance not found")

    try:
        from app.extensions.sdk.secrets import SecretCipher

        cipher = SecretCipher.from_settings()
    except RuntimeError as e:
        raise HTTPException(
            status_code=503,
            detail=str(e),
        )

    new_secret = _generate_integration_secret()
    cfg = dict(getattr(integration, "user_config", None) or {})
    cfg[field] = cipher.encrypt_value(new_secret, context=str(integration.id))
    integration.user_config = cfg

    from sqlalchemy.orm.attributes import flag_modified

    flag_modified(integration, "user_config")
    await db.commit()

    return {
        field: new_secret,
        "secret_notice": (
            "Store this secret now — it is shown only once and the previous "
            "secret stopped working the moment this was generated."
        ),
    }


@router.post("/instance/{integration_id}/sync")
async def sync_integration(
    integration_id: str,
    patient_id: str,
    current_user: TokenData = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """
    Manually trigger a sync for an active integration instance.
    """
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID")

    stmt = select(UserIntegration).where(
        UserIntegration.id == integration_uuid,
        UserIntegration.user_id == current_user.user_id,
        UserIntegration.patient_id == patient_id,
        UserIntegration.status == IntegrationStatus.ACTIVE,
    )
    result = await db.execute(stmt)
    integration = result.scalar_one_or_none()

    if not integration:
        raise HTTPException(status_code=404, detail="Active integration not found")

    domain = integration.provider
    await _guard_revoked_provider(db, integration, domain)
    provider = integration_registry.get_provider(domain)
    if not provider:
        raise HTTPException(status_code=404, detail="Integration provider not loaded")

    from app.services.integration_sync_service import run_sync

    result = await run_sync(db, integration, provider, source="manual")

    if result.status == "skipped":
        if result.error_type == "circuit_open":
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "circuit_open",
                    "message": "The integration circuit breaker is open; retries are paused until "
                    "the cooldown elapses.",
                },
            )
        if result.error_type == "circuit_probe_throttled":
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "circuit_probe_throttled",
                    "message": "A manual sync probe is throttled while the circuit breaker is "
                    "open; try again after the probe interval.",
                },
            )
        if result.error_type == "consent_required":
            detail: dict[str, Any] = {
                "code": "consent_required",
                "reasonKey": "consent_required",
                "message": result.error
                or "Consent is required for all declared capabilities before syncing "
                "this integration.",
            }
            if result.missing_capabilities is not None:
                detail["missingCapabilities"] = result.missing_capabilities
            raise HTTPException(status_code=409, detail=detail)
        raise HTTPException(
            status_code=409,
            detail="A sync is already in progress for this integration. Try again in a moment.",
        )
    if result.status == "failed":
        if result.error_type == "auth":
            raise HTTPException(
                status_code=401,
                detail="Integration authentication failed. Please re-authenticate.",
            )
        if result.error_type == "rate-limited":
            raise HTTPException(
                status_code=429,
                detail="Third-party API rate limit exceeded. Try again later.",
            )
        raise HTTPException(status_code=500, detail=f"Sync failed: {result.error}")

    message = (
        "Sync completed successfully"
        if result.dropped_invalid == 0
        else f"Sync completed with {result.dropped_invalid} invalid observation(s) dropped"
    )
    return {
        "message": message,
        "metrics_synced": result.fhir_persisted + result.telemetry_persisted,
        "pulled": result.pulled,
        "dropped_invalid": result.dropped_invalid,
        "status": result.status,
        "last_synced_at": integration.last_synced_at,
    }


def _resolve_secret_field(
    domain: str,
    config: dict[str, Any],
    field_name: str,
    context: str | None = None,
) -> str | None:
    """Return the plaintext value of a secret config field, decrypting if needed.

    Integration config flows declare secret fields via ``get_secret_fields()``
    and the platform Fernet-encrypts them at rest (stored as
    ``{"_encrypted": "<token>", "_kid": "<tag>"}``). The HMAC verifiers below
    need the **plaintext** secret to recompute the MAC — passing the encrypted
    wrapper verbatim would raise ``AttributeError`` on ``.encode()`` (a dict
    has no ``encode``) and the request would 500 instead of authenticating.

    This helper resolves the config flow for ``domain`` via the registry and
    delegates to its ``decrypt_for_use`` when ``field_name`` is declared
    secret; otherwise the raw value is returned (non-secret fields need no
    decryption). Returns ``None`` when the field is absent, empty, masked
    (``"***"``), or decryption fails (key rotation mismatch) — callers treat
    ``None`` as "no secret configured".
    """
    if not isinstance(config, dict):
        return None
    raw = config.get(field_name)
    if raw is None or raw == "" or raw == "***":
        return None
    flow = integration_registry.get_config_flow(domain)
    secret_fields = flow.get_secret_fields() if flow else []
    if field_name not in secret_fields and isinstance(raw, dict) and "_encrypted" in raw:
        # Platform-provisioned machine secret (audit 2026-08 H1/H2): stored
        # as a context-bound encrypted wrapper even though the config flow
        # doesn't declare the field. Decrypt directly with the instance id
        # as context.
        try:
            from app.extensions.sdk.secrets import SecretCipher

            decrypted = SecretCipher.from_settings().decrypt_value(raw, context=context)
            return decrypted if isinstance(decrypted, str) and decrypted else None
        except Exception:
            return None
    if field_name not in secret_fields:
        # Not declared secret — return as-is (already plaintext).
        return raw if isinstance(raw, str) else None
    try:
        decrypted = flow.decrypt_for_use(config, context=context)
        val = decrypted.get(field_name)
        if val == "***" or not val:
            return None
        return val
    except Exception as e:
        logger.warning(
            "Failed to decrypt %s for integration domain=%s: %s "
            "(key rotation mismatch? set HA_DATA_KEY_PREVIOUS).",
            field_name,
            domain,
            e,
        )
        return None


def _verify_webhook_signature(secret: str, raw_body: bytes, provided_signature: str) -> bool:
    """Constant-time HMAC-SHA256 verification of a webhook payload.

    Used to authenticate inbound webhook deliveries when an integration has
    configured a ``webhook_secret``. The route verifies an HMAC-SHA256
    signature over the raw body before processing the payload.

    Supported header formats (case-insensitive lookup by caller):
      - ``X-Webhook-Signature``: ``<hex digest>``
      - ``X-Webhook-Signature-256``: ``<hex digest>``
      - ``X-Hub-Signature-256`` (GitHub): ``sha256=<hex digest>``
      - ``X-Signature`` (Life Dashboard Companion): ``sha256=<hex digest>``

    Returns True iff the computed HMAC matches the provided signature.

    Thin wrapper around :func:`app.extensions.sdk.webhook_security.verify_hmac_signature`
    — the canonical implementation lives in the SDK so providers can
    reuse it without re-implementing the algorithm.
    """
    from app.extensions.sdk.webhook_security import verify_hmac_signature

    return verify_hmac_signature(secret, raw_body, provided_signature)


def _verify_api_signature(
    secret: str,
    method: str,
    path: str,
    raw_body: bytes,
    provided_signature: str,
    provided_timestamp: str | None = None,
    max_skew_seconds: int = 300,
) -> bool:
    """Constant-time HMAC-SHA256 verification of an inbound two-way API call.

    Audit item B8: the generic API proxy at
    ``/{domain}/api/{integration_id}/{path}`` historically used the
    integration UUID itself as the only credential. UUIDs leak via logs,
    browser history, JSON responses — anyone who has seen one had full
    bidirectional API access for the lifetime of the integration.

    When an integration configures ``api_secret`` in its ``user_config``,
    the proxy now requires a valid HMAC-SHA256 signature over a canonical
    request string:

        <METHOD>\n<path>\n<raw_body>

    Supported header:
      - ``X-Api-Signature``: ``<hex digest>`` (required when api_secret set)
      - ``X-Api-Timestamp``: ``<epoch_seconds>`` (optional but recommended;
        if present, request is rejected when skew > ``max_skew_seconds``
        and the timestamp is folded into the signed payload to prevent
        replay)

    Returns True iff the computed HMAC matches the provided signature
    AND (when timestamp is supplied) the timestamp is within the allowed
    skew window. Returns False when ``secret`` or ``provided_signature``
    is empty.

    Thin wrapper around
    :func:`app.extensions.sdk.webhook_security.verify_canonical_signature`.
    """
    from app.extensions.sdk.webhook_security import verify_canonical_signature

    return verify_canonical_signature(
        secret,
        method,
        path,
        raw_body,
        provided_signature,
        provided_timestamp=provided_timestamp,
        max_skew_seconds=max_skew_seconds,
    )


@router.post("/{domain}/webhook/{integration_id}")
async def integration_webhook(
    domain: str,
    integration_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _rl_ip=Depends(rate_limit("integration_webhook", max_requests=120, window=60)),
    _rl_int=Depends(rate_limit_integration("integration_webhook", max_requests=60, window=60)),
) -> Any:
    """
    Handle incoming webhooks for a specific integration.

    Audit 2026-08 H1/M1: a webhook secret is REQUIRED — the integration
    UUID is an identifier, not a credential (it leaks via logs/history and
    cannot be rotated). Every request must carry a valid HMAC-SHA256
    signature over the raw body. When ``X-Webhook-Timestamp`` is present,
    the canonical timestamped scheme applies (replay-proof within the skew
    window); otherwise the bare body-MAC is accepted with a Redis-backed
    replay guard against identical deliveries.
    """
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID format")

    # Bootstrap lookup (ADR 0054 Phase 5): the tokenless-HMAC machine
    # principal has no session — the integration id resolves system-side,
    # then the webhook runs under the integration's tenant once the
    # signature below proves possession of its secret.
    with tenant_context.system_scope("integrations:webhook"):
        stmt = select(UserIntegration).where(
            UserIntegration.id == integration_uuid,
            UserIntegration.provider == domain,
            UserIntegration.status == IntegrationStatus.ACTIVE,
        )
        result = await db.execute(stmt)
        integration = result.scalar_one_or_none()
    if not integration:
        raise HTTPException(status_code=404, detail="Active integration not found")

    provider = integration_registry.get_provider(domain)
    if not provider:
        raise HTTPException(status_code=404, detail="Integration provider not loaded")

    if not hasattr(provider, "handle_webhook"):
        raise HTTPException(status_code=400, detail="Provider does not support webhooks")

    # Read the raw body ONCE (capped — audit M4) so the signature check and
    # the downstream JSON parse share the exact bytes.
    raw_body = await _check_machine_body_cap(request)

    cfg = getattr(integration, "user_config", None) or {}
    webhook_secret = _resolve_secret_field(
        domain, cfg, "webhook_secret", context=str(integration.id)
    )
    if not webhook_secret:
        # Fail closed: no secret configured → no unauthenticated writes
        # into the health record (audit 2026-08 H1).
        raise HTTPException(
            status_code=401,
            detail="Webhook secret not configured for this integration.",
        )

    provided_sig = (
        request.headers.get("X-Webhook-Signature")
        or request.headers.get("X-Webhook-Signature-256")
        or request.headers.get("X-Hub-Signature-256")
        or request.headers.get("X-Signature")
    )
    provided_ts = request.headers.get("X-Webhook-Timestamp")

    sig_ok = False
    if provided_sig and provided_ts:
        sig_ok = _verify_api_signature(
            webhook_secret,
            method="POST",
            path="",
            raw_body=raw_body,
            provided_signature=provided_sig,
            provided_timestamp=provided_ts,
        )
    elif provided_sig:
        sig_ok = _verify_webhook_signature(webhook_secret, raw_body, provided_sig)
        if sig_ok and await _is_recent_replay(
            f"wh:{integration.id}", provided_sig.encode("utf-8") + b"\n" + raw_body
        ):
            logger.warning("Webhook replay rejected for integration %s", integration_id)
            raise HTTPException(status_code=401, detail="Webhook signature verification failed")
    if not sig_ok:
        logger.warning(
            "Webhook signature verification failed for %s (Integration: %s)",
            domain,
            integration_id,
        )
        raise HTTPException(status_code=401, detail="Webhook signature verification failed")

    # The secret is proven — the rest of the webhook runs under the
    # integration's tenant (ADR 0054 Phase 5).
    tenant_context.set_tenant(integration.tenant_id, actor=f"integration:{integration.id}")

    await _guard_revoked_provider(db, integration, domain, machine=True)
    await _guard_runtime_consent(db, integration, domain)

    from app.models.enums import IntegrationSyncErrorClass
    from app.models.user_integration import IntegrationSyncLog
    from app.services.integration.integration_sync_state import flush as flush_cursors
    from app.services.integration.integration_sync_state import (
        hydrate,
        record_failure,
        restore_identity,
    )

    try:
        payload = raw_body.decode("utf-8") if raw_body else ""
        import json as _json

        payload = _json.loads(payload) if payload else {}
    except Exception as exc:
        # A machine surface must reject, never guess: an unparseable body is
        # a typed protocol rejection, not an empty payload handed to a parser.
        await record_failure(db, integration, IntegrationSyncErrorClass.PROTOCOL)
        db.add(
            IntegrationSyncLog(
                integration_id=integration.id,
                tenant_id=integration.tenant_id,
                status="failed",
                records_synced=0,
                started_at=datetime.datetime.now(datetime.UTC),
                error_class=IntegrationSyncErrorClass.PROTOCOL,
                error_message="[protocol] Malformed JSON webhook payload",
            )
        )
        await db.commit()
        raise HTTPException(
            status_code=422,
            detail={"code": "protocol", "message": "Malformed JSON webhook payload"},
        ) from exc

    try:
        start_time = datetime.datetime.now(datetime.UTC)
        # Cursors/health are rows (plan 8 W1): hydrate the buffer, then flush
        # whatever the handler advanced.
        await hydrate(db, integration)
        observations_data = await provider.handle_webhook(integration, payload, request)
        count = 0
        # Initialized here so the post-sync notification dispatch below has
        # real per-channel counts regardless of whether the provider returned
        # any observations.
        telemetry_count = 0
        fhir_count = 0
        webhook_status = "success"
        webhook_error_class = None
        webhook_error_message = None
        if observations_data:
            # The ingest funnel is the one inbound path (plan 8 W2): mapping,
            # dedup, the FHIR/telemetry split and mapping-gap recording all
            # live there, so webhook deliveries are idempotent on re-delivery.
            from app.services.integration.integration_ingest import ingest_observations

            ingest_report = await ingest_observations(
                db,
                integration,
                observations_data,
                provider_name=integration.provider,
                instance_name=integration.instance_name,
            )
            count += ingest_report.written
            telemetry_count = ingest_report.written_by_stream.get("telemetry", 0)
            fhir_count = ingest_report.written_by_stream.get("observations", 0)
            webhook_status = ingest_report.status
            if ingest_report.has_mapping_gaps:
                webhook_error_class = "mapping_gap"
                webhook_error_message = ingest_report.summary()
            elif ingest_report.rejected or ingest_report.has_possible_duplicates:
                webhook_error_message = ingest_report.summary()

        integration.last_synced_at = datetime.datetime.now(datetime.UTC)

        # Log the sync
        sync_log = IntegrationSyncLog(
            integration_id=integration.id,
            tenant_id=integration.tenant_id,
            status=webhook_status,
            records_synced=count,
            error_class=webhook_error_class,
            error_message=webhook_error_message,
            started_at=start_time,
            completed_at=integration.last_synced_at,
        )
        db.add(sync_log)
        await flush_cursors(db, integration)

        await db.commit()
        # Best-effort notification dispatch (baseline + provider-authored).
        # Closes the webhook→notification gap: previously webhooks bypassed
        # run_sync entirely, so neither the "synced N records" baseline nor
        # any provider-authored threshold/HITL notifications fired for
        # webhook-driven integrations.
        try:
            from app.services.integration_sync_service import post_sync_notifications

            await post_sync_notifications(
                provider,
                integration,
                pulled=count,
                fhir_persisted=fhir_count,
                telemetry_persisted=telemetry_count,
                status=webhook_status,
                started_at=start_time,
                completed_at=integration.last_synced_at,
                observations=observations_data or [],
            )
        except Exception as webhook_notif_err:
            logger.warning(
                "Webhook post-sync notification dispatch failed for %s: %s",
                domain,
                webhook_notif_err,
            )
        return {"message": "Webhook processed successfully", "metrics_synced": count}
    except ExtensionError as typed_error:
        # Typed parser rejection (plan 8 W4): the payload was schema-invalid
        # for this parser, so the delivery is refused with a machine code and
        # a typed failure row — never a silent empty result.
        await db.rollback()
        await restore_identity(db, integration)
        logger.warning(
            "Webhook payload rejected for %s (Integration: %s): [%s] %s",
            domain,
            integration_id,
            typed_error.code,
            typed_error.detail,
        )
        failure_completed = datetime.datetime.now(datetime.UTC)
        error_class = (
            typed_error.code
            if typed_error.code in {c.value for c in IntegrationSyncErrorClass}
            else IntegrationSyncErrorClass.INVALID.value
        )
        await record_failure(db, integration, error_class)
        db.add(
            IntegrationSyncLog(
                integration_id=integration.id,
                tenant_id=integration.tenant_id,
                status="failed",
                records_synced=0,
                started_at=start_time,
                completed_at=failure_completed,
                error_class=error_class,
                error_message=f"[{typed_error.code}] {typed_error.detail}"[:2000],
            )
        )
        await db.commit()
        status_code = 400 if typed_error.code == "invalid" else 422
        raise HTTPException(
            status_code=status_code,
            detail={"code": typed_error.code, "message": typed_error.detail},
        )
    except Exception as e:
        await db.rollback()
        await restore_identity(db, integration)
        logger.error(f"Webhook failed for {domain} (Integration: {integration_id}): {e}")
        # Audit 2026-10-18 F22: this is a machine surface. Persist/echo a
        # typed code + capped detail, never the raw exception string. The
        # full traceback stays in the server log above.
        failure = machine_error_detail(e)

        if integration.is_debug_enabled and hasattr(provider, "log_debug_payload"):
            with contextlib.suppress(Exception):
                await provider.log_debug_payload(
                    integration, "Webhook Error", failure, level="error"
                )

        # Log failure
        failure_completed = datetime.datetime.now(datetime.UTC)
        error_class = (
            failure["code"]
            if failure["code"] in {c.value for c in IntegrationSyncErrorClass}
            else IntegrationSyncErrorClass.IO.value
        )
        await record_failure(db, integration, error_class)
        sync_log = IntegrationSyncLog(
            integration_id=integration.id,
            tenant_id=integration.tenant_id,
            status="failed",
            records_synced=0,
            started_at=start_time,
            completed_at=failure_completed,
            error_class=error_class,
            error_message=f"[{failure['code']}] {failure['detail']}",
        )
        db.add(sync_log)
        await db.commit()
        # Best-effort failure notification — webhooks previously failed silently
        # from the user's POV (no row in the inbox, no admin escalation).
        try:
            from app.services.integration_sync_service import post_sync_notifications

            await post_sync_notifications(
                provider,
                integration,
                pulled=0,
                fhir_persisted=0,
                telemetry_persisted=0,
                status="failed",
                started_at=start_time,
                completed_at=failure_completed,
                # ``error_type`` keeps the notification service's failure
                # routing (auth/data); the typed charter code rides the text.
                error=f"[{failure['code']}] {failure['detail']}",
                error_type="auth" if failure["code"] == "auth" else "data",
                observations=[],
            )
        except Exception as webhook_notif_err:
            logger.warning(
                "Webhook failure-notification dispatch failed for %s: %s",
                domain,
                webhook_notif_err,
            )
        raise HTTPException(
            status_code=500,
            detail={"code": failure["code"], "message": failure["detail"]},
        )


async def _serve_signed_schema(
    request: Request, integration: Any, provider: Any, domain: str
) -> Response:
    """Serve the committed bridge schema on the signed API base path (BRG-028).

    Intercepted inside the proxy *after* signature + replay verification and
    *before* provider dispatch, so it inherits both rate limiters and the one
    HMAC implementation. The body is the committed byte sequence (never a
    re-serialised dict) so ``sha256(body)`` is the advertised checksum.
    """
    schema_path = os.path.join(
        integration_registry.base_dir(domain), "schema", "bridge-api.schema.json"
    )
    try:
        raw, digest = _load_published_schema_bytes(schema_path)
    except OSError as e:
        logger.error("Published bridge schema unreadable for %s: %s", domain, e)
        raise HTTPException(
            status_code=404, detail="No API schema published for this integration"
        ) from e

    etag = f'"sha256:{digest}"'
    headers = {
        "ETag": etag,
        "X-Schema-Checksum": digest,
        "Cache-Control": "private, max-age=0, must-revalidate",
    }
    # One audit event per request (BRG-030), including the 304 path: the
    # normal post-dispatch audit never runs for this intercept.
    await _audit_bridge_call(None, integration, request.method, provider, "schema", "ok")
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and any(
        token.strip().removeprefix("W/") == etag for token in if_none_match.split(",")
    ):
        return Response(status_code=304, headers=headers)
    return Response(content=raw, media_type="application/json", headers=headers)


@router.api_route(
    "/{domain}/api/{integration_id}/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE"],
)
async def integration_api_proxy(
    domain: str,
    integration_id: str,
    path: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _rl_ip=Depends(
        rate_limit(
            "integration_api_proxy",
            max_requests=INTEGRATION_PROXY_IP_PER_MINUTE,
            window=60,
            knob="HA_INTEGRATION_PROXY_RATE_IP",
        )
    ),
    _rl_int=Depends(
        rate_limit_integration(
            "integration_api_proxy",
            max_requests=INTEGRATION_PROXY_SUSTAINED_PER_MINUTE,
            window=60,
            knob="HA_INTEGRATION_PROXY_RATE_LIMIT",
            burst=INTEGRATION_PROXY_BURST,
            burst_window=INTEGRATION_PROXY_BURST_WINDOW,
            burst_knob="HA_INTEGRATION_PROXY_RATE_BURST",
        )
    ),
) -> Any:
    """
    Handle generic two-way API requests for a specific integration.

    Audit 2026-08 H1/H2/M2/M3: an ``api_secret`` is REQUIRED — instances
    are provisioned with one automatically at creation. Requests must carry
    ``X-Api-Signature`` (HMAC-SHA256 of ``METHOD\\n<path>[?query]\\n<timestamp>\\n<raw_body>``)
    AND ``X-Api-Timestamp`` (mandatory — kills the unlimited-replay hole).
    The MAC covers the query string, so query parameters cannot be tampered
    with on a captured request. ``GET /status`` remains the unsigned
    pairing/connectivity probe but returns only minimal fields.

    See ``_verify_api_signature`` for the canonical signing scheme.
    """
    try:
        integration_uuid = UUID(integration_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid integration ID format")

    # Bootstrap lookup (ADR 0054 Phase 5): machine principal — see the
    # webhook route; the id resolves system-side, the signature proves it.
    with tenant_context.system_scope("integrations:api"):
        # Resolve the live row *without* the status filter: a deleted row and
        # a non-ACTIVE row must be distinguishable, so the revoked signal is
        # not collapsed into one ambiguous 404 (W3 revocation code).
        stmt = select(UserIntegration).where(
            UserIntegration.id == integration_uuid,
            UserIntegration.provider == domain,
        )
        result = await db.execute(stmt)
        integration = result.scalar_one_or_none()

    if not integration:
        # Deleted instance (or an id that never existed for this domain) →
        # the credential is gone for good.
        raise _revoked(disabled=False)
    if integration.status != IntegrationStatus.ACTIVE:
        # Disabled / expired / errored instance → stopped serving.
        raise _revoked(disabled=True)

    provider = integration_registry.get_provider(domain)
    if not provider:
        if await is_domain_disabled(db, domain):
            # A SYSTEM_ADMIN disabled the whole domain: its instances are
            # revoked from the client's point of view even though the row
            # still says ACTIVE.
            raise _revoked(disabled=True)
        raise HTTPException(status_code=404, detail="Integration provider not loaded")

    if not hasattr(provider, "handle_api_request"):
        raise HTTPException(status_code=400, detail="Provider does not support API requests")

    # Body cap (audit M4) — read once; signature + JSON parse share bytes.
    raw_body = await _check_machine_body_cap(request)
    cfg = getattr(integration, "user_config", None) or {}
    api_secret = _resolve_secret_field(domain, cfg, "api_secret", context=str(integration.id))

    # GET /status without a signature stays the pre-pairing connectivity
    # probe (QR flow) but leaks nothing beyond liveness + server time
    # (audit M3; server_time also lets SDKs resync skewed clocks). A SIGNED
    # status probe falls through to the provider and returns the full
    # payload (SDK versions, cursor, frontend URL).
    is_status_probe = path == "status" and request.method == "GET"
    provided_sig = request.headers.get("X-Api-Signature")
    provided_ts = request.headers.get("X-Api-Timestamp")
    if is_status_probe and not provided_sig:
        return {
            "status": "active",
            "server_time": int(datetime.datetime.now(datetime.UTC).timestamp()),
        }

    if not api_secret:
        # Fail closed — no secret, no machine API (audit H1/H2).
        raise HTTPException(
            status_code=401,
            detail="API secret not configured for this integration.",
        )

    if not provided_ts:
        # Mandatory timestamp (audit M2) — without it a captured signature
        # was replayable forever.
        raise HTTPException(
            status_code=401,
            detail="Missing X-Api-Timestamp header.",
        )
    query = request.url.query
    signed_path = path + (f"?{query}" if isinstance(query, str) and query else "")
    if not provided_sig or not _verify_api_signature(
        api_secret,
        method=request.method,
        path=signed_path,
        raw_body=raw_body,
        provided_signature=provided_sig,
        provided_timestamp=provided_ts,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-Api-Signature.",
        )

    # BRG-011: replay defence. The signature already binds the method, path,
    # query, timestamp and body, so sha256(signature‖timestamp) is a stable
    # fingerprint of one signed request — two legitimate requests with a
    # different body/timestamp differ here and are not blocked. SETNX for the
    # 10-minute skew window; a second identical delivery is refused.
    if await _is_recent_replay(
        f"api:{integration.id}",
        provided_sig.encode("utf-8") + b"|" + provided_ts.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=401,
            detail={"code": "replay", "message": "This signed request was already processed."},
        )

    # The secret is proven — the rest of the proxy runs under the
    # integration's tenant (ADR 0054 Phase 5).
    tenant_context.set_tenant(integration.tenant_id, actor=f"integration:{integration.id}")

    await _guard_revoked_provider(db, integration, domain, machine=True)
    await _guard_runtime_consent(db, integration, domain)

    # BRG-028: the signed schema artifact shares the HMAC base path. It is a
    # virtual route (not a ``_ROUTES`` row), so intercept it here — after
    # signature + replay verification, before dispatch — and audit explicitly.
    if request.method == "GET" and path == "schema":
        return await _serve_signed_schema(request, integration, provider, domain)

    # AI budget: every ``ai/*`` path plus the provider-declared AI paths that
    # lack the prefix (the bridge's ``/map`` — audit 2026-10-18 F19) draws
    # from one per-instance bucket, so a signed client cannot bypass the
    # 30/5-min AI ceiling by calling an LLM-backed route off-prefix.
    if path.startswith("ai/") or path in getattr(provider, "ai_api_paths", ()):
        await enforce_integration_rate_limit(
            "integration_api_proxy_ai",
            str(integration.id),
            max_requests=30,
            window=300,
            bucket="ai",
        )

    # The endpoint-challenge confirm is a cheap proof probe; cap it per
    # integration so a leaked secret cannot brute-force challenge ids.
    if path == "notifications/confirm-device":
        await enforce_integration_rate_limit(
            "integration_api_proxy_push_confirm",
            str(integration.id),
            max_requests=30,
            window=300,
            bucket="push_confirm",
        )

    try:
        # Cursors are rows (plan 8 W1): hydrate before the handler runs so its
        # ``get_cursor`` sees stored values, and flush what it advances.
        from app.services.integration.integration_sync_state import flush as flush_cursors
        from app.services.integration.integration_sync_state import hydrate

        await hydrate(db, integration)
        response_data = await provider.handle_api_request(
            integration=integration, path=path, method=request.method, request=request
        )
        # Streaming (SSE) provider responses pass through untouched — the
        # provider owns its DB-session lifetime inside the generator (the
        # request-scoped session must not be touched by the stream body).
        from fastapi.responses import StreamingResponse as _StreamingResponse

        if isinstance(response_data, _StreamingResponse):
            await _audit_bridge_call(None, integration, request.method, provider, path, "ok")
            return response_data
        await flush_cursors(db, integration)
        await _audit_bridge_call(db, integration, request.method, provider, path, "ok")
        await db.commit()
        return response_data
    except NotImplementedError:
        await _audit_bridge_call(None, integration, request.method, provider, path, "denied")
        raise HTTPException(
            status_code=400,
            detail={
                "code": "validation",
                "message": "This path is not supported by the integration.",
            },
        )
    except BridgeError as e:
        # Bridge errors are already the client-facing typed vocabulary; the
        # message is authored/capped, never a raw exception string (F22).
        await _audit_bridge_call(
            None,
            integration,
            request.method,
            provider,
            path,
            "denied" if e.status_code < 500 else "error",
        )
        detail: dict[str, Any] = {"code": e.code, "message": str(e)}
        if path == "sync":
            # BRG-001 compatibility: older clients branch on a
            # ``{success, error_code}`` body for /sync; keep those keys
            # alongside the typed envelope (the HTTP status is now non-2xx).
            detail["success"] = False
            detail["error_code"] = e.code
        raise HTTPException(status_code=e.status_code, detail=detail)
    except DomainError as e:
        # Service-layer refusals (a scoped credential without the write
        # permission, a hidden row, a conflict) are the client's 4xx — not an
        # internal failure. The domain detail is authored for the client and
        # safe to echo; mapping it here keeps a service-seam refusal from
        # surfacing as the generic ``io`` 500.
        await _audit_bridge_call(
            None,
            integration,
            request.method,
            provider,
            path,
            "denied" if e.status_code < 500 else "error",
        )
        code = _DOMAIN_ERROR_CODES.get(e.status_code, "io")
        detail: dict[str, Any] = {"code": code, "message": e.detail}
        if path == "sync":
            detail.update(success=False, error_code=code)
        raise HTTPException(status_code=e.status_code, detail=detail)
    except ValueError:
        # Bare ValueErrors are the service-level validation class. Answer the typed
        # envelope with a stable message — the raw text may carry internal
        # detail (audit 2026-10-18 F22). Providers that need a specific
        # client message raise BridgeError.
        await _audit_bridge_call(None, integration, request.method, provider, path, "denied")
        detail = {"code": "validation", "message": "Invalid request."}
        if path == "sync":
            detail.update(success=False, error_code="validation")
        raise HTTPException(status_code=400, detail=detail)
    except Exception as e:
        # Machine-only detail: SQLAlchemy/asyncpg exceptions embed the SQL
        # statement and bound parameters (patient values/notes). Even the
        # traceback's final line carries them, so this sink logs the stable
        # code and exception class only (W2.0a security review).
        failure = machine_error_detail(e)
        logger.error(
            "API request failed for %s (Integration: %s): code=%s type=%s",
            domain,
            integration_id,
            failure["code"],
            type(e).__name__,
        )
        await _audit_bridge_call(None, integration, request.method, provider, path, "error")
        detail = {"code": failure["code"], "message": failure["detail"]}
        if path == "sync":
            detail.update(success=False, error_code=failure["code"])
        raise HTTPException(status_code=500, detail=detail)
