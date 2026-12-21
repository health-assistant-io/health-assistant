"""Official catalog consent responses, runtime gate and consent recording.

Extracted from ``catalog_service`` (plan 0024 H3c). Consent payload shape,
echo verification, carry-over call sequence, refusal details and audit/log
contract are unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.extensions import lifecycle
from app.extensions.catalog.parse_catalog import BundledManifest
from app.extensions.errors import ExtensionError
from app.models.extension_catalog_model import CatalogEntryVersion

from . import audit as _audit
from . import entries as _entries
from . import state as _state
from .log import logger
from .types import CatalogServiceError


def consent_payload(binding: BundledManifest, decisions: Mapping[str, str]) -> dict[str, Any]:
    """The bundled-manifest-derived consent response shape (host echo included)."""
    return {
        "extensionId": binding.extension_id,
        "domain": binding.extension_id.replace("-", "_"),
        "version": binding.version,
        "manifestDigest": binding.manifest_digest,
        "capabilities": list(binding.capabilities),
        "dataClasses": list(binding.data_classes),
        "decisions": dict(sorted(decisions.items())),
        "echo": lifecycle.consent_echo(dict(binding.envelope), binding.manifest_digest),
    }


async def get_catalog_consent_payload(
    db: AsyncSession, *, tenant_id: Any, user_id: Any, binding: BundledManifest
) -> dict[str, Any]:
    """Read the effective decisions for the bundled manifest digest.

    Current explicit rows win; capabilities without a current row inherit the
    most recent prior decision only when the immediately preceding digest also
    declared them (granted retained, denied not resurrected; removed-then-
    re-added capabilities need fresh consent). This merge keeps GET truthful
    after a partial POST and for pre-existing digests.
    """
    row = await _entries.load_catalog_entry_version(db, binding)
    declared = set(binding.capabilities)
    from app.services.integration import extension_consent_service as consent_service

    if row is not None:
        decisions = await consent_service.resolve_effective_decisions(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            catalog_entry_version=row,
            declared=declared,
        )
    else:
        decisions = await consent_service.resolve_effective_decisions(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            extension_id=binding.extension_id,
            official=True,
            declared=declared,
        )
    decisions = {
        capability: decision for capability, decision in decisions.items() if capability in declared
    }
    return consent_payload(binding, decisions)


async def require_catalog_consent(
    db: AsyncSession,
    *,
    user_id: Any,
    tenant_id: Any,
    binding: BundledManifest,
) -> CatalogEntryVersion:
    """Ensure every declared capability is granted for the current digest.

    The low-level gate; callers on user-facing/execution surfaces normally use
    :func:`require_runtime_consent` so a ``consent_required`` refusal also
    records the shared PHI-free audit/log contract.
    """
    from app.services.integration import extension_consent_service as consent_service

    current = await _entries.ensure_catalog_entry_version(db, binding)
    declared = set(binding.capabilities)
    await consent_service.carry_over_grants(
        db,
        user_id=user_id,
        tenant_id=tenant_id,
        catalog_entry_version=current,
        declared=declared,
    )
    decisions = await consent_service.resolve_effective_decisions(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        catalog_entry_version=current,
        declared=declared,
    )
    missing = sorted(
        capability for capability in declared if decisions.get(capability) != "granted"
    )
    if missing:
        raise CatalogServiceError(
            "consent_required",
            "Consent is required for all declared capabilities before enabling this integration.",
            reason_key="consent_required",
            details={"missingCapabilities": missing},
        )
    return current


def bundled_manifest_for_provider(provider: Any) -> BundledManifest | None:
    """The bundled official manifest binding for a provider alias, if any.

    Normalizes ``-``/``_`` aliases so ``withings``, ``fhir_client`` /
    ``fhir-client`` and ``health_assistant_bridge`` /
    ``health-assistant-bridge`` resolve to the same bundled entry.
    """
    bindings = _state._load_bundled_bindings()
    normalized = str(provider).replace("-", "_")
    for extension_id, binding in bindings.items():
        if extension_id.replace("-", "_") == normalized:
            return binding
    return None


async def require_runtime_consent(
    db: AsyncSession,
    *,
    user_id: Any,
    tenant_id: Any,
    provider: Any,
    integration_id: Any | None = None,
) -> BundledManifest | None:
    """Intersect a bundled provider's declared capabilities with consent at runtime.

    Non-bundled/imported providers (no bundled manifest binding) pass through
    unchanged. For a bundled provider this delegates to the same canonical
    current-digest consent gate (``require_catalog_consent``) used across
    every consent-gated surface — install/update, OAuth start/callback, resume,
    sync, actions, signed webhook/API traffic, proposal approval and chat tool
    exposure: unchanged grants from the running/baseline digest carry over,
    while a newly added or removed-then-re-added capability raises the typed
    ``consent_required`` refusal before any provider work runs. A refusal rolls
    the transaction back and records one PHI-free
    ``integration.sync_consent_required`` audit row (best-effort, non-required;
    keyed to the instance when known, else to the user) so every entry point
    shares the same observable contract.
    """
    binding = bundled_manifest_for_provider(provider)
    if binding is None:
        return None
    try:
        await require_catalog_consent(
            db,
            user_id=user_id,
            tenant_id=tenant_id,
            binding=binding,
        )
    except CatalogServiceError as exc:
        if exc.code == "consent_required":
            missing = list(exc.details.get("missingCapabilities") or [])
            await db.rollback()
            logger.warning(
                "Runtime consent required for %s (integration=%s); missing capabilities: %s",
                provider,
                integration_id,
                missing,
            )
            resource_type = "user_integration" if integration_id is not None else "user"
            resource_id = integration_id if integration_id is not None else user_id
            try:
                await _audit.log_audit_action(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    action="integration.sync_consent_required",
                    resource_type=resource_type,
                    resource_id=resource_id,
                    outcome="denied",
                    new_value={
                        "provider": str(provider),
                        "extensionId": binding.extension_id,
                        "missingCapabilities": missing,
                    },
                    required=False,
                    session=db,
                )
                await db.commit()
            except Exception:
                await db.rollback()
                logger.exception("Failed to audit runtime consent refusal")
        raise
    return binding


async def record_catalog_consent(
    db: AsyncSession,
    *,
    user_id: Any,
    tenant_id: Any,
    binding: BundledManifest,
    decisions: Mapping[str, Any],
    echo: Any,
    decided_by: Any,
) -> CatalogEntryVersion:
    """Verify the host echo and record official consent rows in this transaction."""
    if not isinstance(decisions, Mapping) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in decisions.items()
    ):
        raise ExtensionError("invalid", "decisions must map capability names to granted|denied")
    if echo is None:
        raise ExtensionError(
            "invalid",
            "the consent echo must carry exactly {digest, capabilities, version}",
        )
    lifecycle.verify_consent_echo(echo, dict(binding.envelope), binding.manifest_digest)
    current = await _entries.ensure_catalog_entry_version(db, binding)
    from app.services.integration import extension_consent_service as consent_service

    await consent_service.carry_over_grants(
        db,
        user_id=user_id,
        tenant_id=tenant_id,
        catalog_entry_version=current,
        declared=set(binding.capabilities),
        exclude_capabilities=set(decisions),
    )
    await consent_service.record_decisions(
        db,
        user_id=user_id,
        tenant_id=tenant_id,
        catalog_entry_version=current,
        decisions=dict(decisions),
        decided_by=decided_by,
        echo=echo,
    )
    return current


__all__ = [
    "bundled_manifest_for_provider",
    "consent_payload",
    "get_catalog_consent_payload",
    "record_catalog_consent",
    "require_catalog_consent",
    "require_runtime_consent",
]
