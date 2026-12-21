"""Catalog audit helpers and failure persistence.

Extracted from ``catalog_service`` (plan 0024 H3c). Audit actions, payload
shapes, caps and error messages are unchanged. Other catalog modules call
``audit.log_audit_action`` so the canonical patch seam is this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.extension_catalog_model import IntegrationCatalogState
from app.services.audit.audit_service import log_audit_action

from . import state as _state
from .constants import _OVERSIZE_CODES, CATALOG_STATE_SCHEMA_VERSION, MAX_ERROR_MESSAGE_CHARS
from .types import CatalogServiceError

__all__ = [
    "_audit_catalog",
    "_failure_audit_action",
    "_persist_failure",
    "_record_failure_state",
    "log_audit_action",
]


async def _audit_catalog(
    db: AsyncSession,
    action: str,
    *,
    actor_id: Any = None,
    tenant_id: Any = None,
    outcome: str = "ok",
    new_value: Mapping[str, Any] | None = None,
    required: bool = True,
) -> None:
    await log_audit_action(
        tenant_id=tenant_id,
        user_id=actor_id,
        action=action,
        resource_type="integration_catalog",
        resource_id=None,
        outcome=outcome,
        new_value=dict(new_value) if new_value is not None else None,
        required=required,
        session=db,
    )


def _failure_audit_action(code: str) -> str:
    if code in _OVERSIZE_CODES:
        return "integration_catalog.state_cap_refused"
    return "integration_catalog.refresh_failed"


def _record_failure_state(
    base_state: Mapping[str, Any] | None,
    *,
    code: str,
    message: str,
    now_iso: str,
) -> dict[str, Any]:
    state = _state._normalized_state(base_state)
    state["schemaVersion"] = CATALOG_STATE_SCHEMA_VERSION
    state["lastCheckedAt"] = now_iso
    state["lastError"] = {
        "code": code,
        "message": message[:MAX_ERROR_MESSAGE_CHARS],
    }
    try:
        _state._check_state_caps(state)
    except CatalogServiceError:
        return _state._normalized_state(base_state)
    return state


async def _persist_failure(
    db: AsyncSession,
    row: IntegrationCatalogState,
    base_state: Mapping[str, Any] | None,
    *,
    code: str,
    message: str,
    trigger: str,
    actor_id: Any,
    tenant_id: Any,
    now_iso: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    state = _record_failure_state(base_state, code=code, message=message, now_iso=now_iso)
    cast(Any, row).state = state
    flag_modified(row, "state")
    audit_value: dict[str, Any] = {
        "trigger": trigger,
        "code": code,
        "lastCheckedAt": now_iso,
    }
    if extra:
        audit_value.update(dict(extra))
    await _audit_catalog(
        db,
        _failure_audit_action(code),
        actor_id=actor_id,
        tenant_id=tenant_id,
        outcome="error",
        new_value=audit_value,
    )
    base = dict(base_state or {})
    return {
        "status": "failed",
        "code": code,
        "message": message[:MAX_ERROR_MESSAGE_CHARS],
        "lastCheckedAt": now_iso,
        "catalogVersion": base.get("catalogVersion"),
        "catalogDigest": base.get("catalogDigest"),
    }
