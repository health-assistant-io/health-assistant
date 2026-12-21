"""Aggregate tools from all integrations that expose them, for the chat.

Called from :mod:`app.ai.assistance.service` when a patient context
is active. Discovers the user's active integrations, asks each
extension that declares the ``chat-tools`` capability (the manifest is the
capability gate) for its
LangChain tools, and merges them with the built-in ``ChatbotTools``.

This module is **domain-agnostic**: it does not import or reference any
specific integration. Any extension whose manifest declares
``chat-tools`` and whose provider implements ``get_tools()`` is picked up
automatically.

Design goals:
- **Per-patient scoping (v1)**: only integrations bound to
  ``(user_id, patient_id)`` in the current tenant are loaded.
- **Error isolation**: if one integration fails to produce tools, it is
  skipped — the chat continues with the remaining integrations and
  built-ins.
- **Caps**: ``INTEGRATION_MAX_TOOLS_PER_SESSION`` bounds the total number of
  integration tools exposed in one chat turn.
- **Injection control**: every catalog/pack-text result is wrapped in the
  non-instructional data envelope at this boundary
  (:mod:`app.ai.tools.envelope`), so extension tools follow the built-in rule.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.envelope import apply_data_envelopes
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.extensions.registry import integration_registry
from app.models.enums import IntegrationStatus
from app.models.user_integration import UserIntegration
from app.services.integration import catalog_service

logger = logging.getLogger(__name__)


async def aggregate(
    db: AsyncSession,
    user_id: UUID,
    tenant_id: UUID,
    patient_id: UUID,
) -> list[Any]:
    """Return LangChain tools from all tool-exposing integrations for this context.

    Returns an empty list if no integrations expose tools, none are active,
    or every one fails (so the chat can continue with built-in tools).
    """
    stmt = (
        select(UserIntegration)
        .where(
            UserIntegration.status == IntegrationStatus.ACTIVE,
            UserIntegration.user_id == user_id,
            UserIntegration.patient_id == patient_id,
            UserIntegration.tenant_id == tenant_id,
        )
        .order_by(UserIntegration.created_at)
    )
    try:
        result = await db.execute(stmt)
    except Exception as e:
        logger.warning(f"Integration tool aggregator DB query failed: {e}")
        return []
    integrations = result.scalars().all()
    if not integrations:
        return []

    cap = settings.INTEGRATION_MAX_TOOLS_PER_SESSION
    all_tools: list[Any] = []

    for integration in integrations:
        if len(all_tools) >= cap:
            logger.info(f"Integration tool cap ({cap}) reached; skipping remaining instances.")
            break
        provider = integration_registry.get_provider(integration.provider)
        if provider is None or not integration_registry.has_capability(
            integration.provider, "chat-tools"
        ):
            continue
        # Runtime consent intersection applies before exposing any official
        # integration's tools; refusal audits/skips without touching the
        # provider. The check uses its own session so a refusal rollback
        # cannot expire the caller's ORM rows.
        try:
            if catalog_service.bundled_manifest_for_provider(integration.provider) is not None:
                async with AsyncSessionLocal() as consent_db:
                    await catalog_service.require_runtime_consent(
                        consent_db,
                        user_id=integration.user_id,
                        tenant_id=integration.tenant_id,
                        provider=integration.provider,
                        integration_id=integration.id,
                    )
        except catalog_service.CatalogServiceError as exc:
            logger.warning(
                "Skipping tools from %s/%s: runtime consent check failed (%s)",
                integration.provider,
                integration.id,
                exc.code,
            )
            continue
        except Exception as exc:
            logger.warning(
                "Skipping tools from %s/%s: runtime consent check error: %s",
                integration.provider,
                integration.id,
                exc,
            )
            continue
        try:
            # The integration's scoped identity lets the provider authorize
            # tool risk classes against its permission subset (ADR 0054 D8 /
            # T3). Read-only lookup: listing tools never provisions or stamps
            # a principal; a missing one leaves the decision to the route's
            # own permission + patient-access gates.
            from app.services.integration import integration_principals

            principal = None
            try:
                principal = await integration_principals.active_principal(db, integration)
            except Exception as principal_error:
                logger.debug(
                    "No scoped principal for %s/%s: %s",
                    integration.provider,
                    integration.id,
                    principal_error,
                )
            tools = await provider.get_tools(integration, principal=principal)
        except Exception as e:
            logger.warning(
                f"Skipping tools from {integration.provider}/{integration.id} "
                f"({integration.instance_name}): {e}"
            )
            continue
        remaining = max(0, cap - len(all_tools))
        all_tools.extend(tools[:remaining])

    if all_tools:
        logger.info(
            f"Integration tool aggregator: {len(all_tools)} tool(s) exposed "
            f"for user={user_id} patient={patient_id}"
        )
    return apply_data_envelopes(all_tools)
