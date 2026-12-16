"""Persona audit vocabulary and the same-transaction audit helper (plan 87c §4.8.3).

Config mutations ride the caller's transaction (``session=`` to
:func:`log_audit_action`) so an audit failure rolls the mutation back. Per-turn
selection/fallback/denial rows use the same helper but remain best-effort:
they never refuse a chat turn that is otherwise safe.

Only ids, scope, version, changed field names, content hashes and stable
reasons are written. Prompt text, PHI matches and tool arguments are never
part of a persona audit payload; the redaction map additionally masks
``prompt_template``/``language_notes``/``variables`` if a caller ever passes
them.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.audit.audit_service import (
    OUTCOME_DENIED,
    OUTCOME_ERROR,
    OUTCOME_OK,
    log_audit_action,
)

RESOURCE_TYPE = "persona"

PERSONA_CREATE = "persona.create"
PERSONA_UPDATE = "persona.update"
PERSONA_PUBLISH = "persona.publish"
PERSONA_ARCHIVE = "persona.archive"
PERSONA_DUPLICATE = "persona.duplicate"
PERSONA_DEFAULT_SET = "persona.default.set"
PERSONA_DEFAULT_LOCK = "persona.default.lock"
PERSONA_VERSION_RESTORE = "persona.version.restore"
PERSONA_PHI_BLOCKED = "persona.phi_blocked"
PERSONA_PHI_ATTESTED = "persona.phi_attested"
PERSONA_TOOL_DENIED = "persona.tool_denied"
PERSONA_SELECTED = "persona.selected"
PERSONA_FALLBACK = "persona.fallback"
PERSONA_SWITCH = "persona.switch"
PERSONA_DRAFT_DISCARD = "persona.draft.discard"
PERSONA_LOCALE_REVIEW = "persona.locale.review"
PERSONA_MEDIA_UPLOAD = "persona.media.upload"
PERSONA_LOCALIZE = "persona.localize"

ADMIN_MUTATION_ACTIONS = frozenset(
    {
        PERSONA_CREATE,
        PERSONA_UPDATE,
        PERSONA_PUBLISH,
        PERSONA_ARCHIVE,
        PERSONA_DUPLICATE,
        PERSONA_DEFAULT_SET,
        PERSONA_DEFAULT_LOCK,
        PERSONA_VERSION_RESTORE,
        PERSONA_DRAFT_DISCARD,
        PERSONA_LOCALE_REVIEW,
        PERSONA_MEDIA_UPLOAD,
    }
)


def _payload(
    *,
    scope: str | None = None,
    version: int | None = None,
    changed: list[str] | None = None,
    content_hash: str | None = None,
    reason: str | None = None,
    actor_scope: str | None = None,
    fallback_from: str | None = None,
    fallback_to: str | None = None,
) -> dict[str, Any]:
    """Build the audit payload with an allowlisted key set only.

    ``reason`` is a *stable machine reason*, never free text from a request or
    model output. The key is ``deny_reason`` because ``reason`` is a redaction
    key (audit diffs drop it).
    """
    payload: dict[str, Any] = {}
    if scope is not None:
        payload["scope"] = scope
    if version is not None:
        payload["version"] = version
    if changed:
        payload["changed"] = list(changed)
    if content_hash is not None:
        payload["content_hash"] = content_hash
    if reason is not None:
        payload["deny_reason"] = reason
    if actor_scope is not None:
        payload["actor_scope"] = actor_scope
    if fallback_from is not None:
        payload["fallback_from"] = fallback_from
    if fallback_to is not None:
        payload["fallback_to"] = fallback_to
    return payload


async def audit_persona(
    db: AsyncSession,
    *,
    action: str,
    tenant_id: UUID | None,
    user_id: UUID | None,
    resource_id: UUID | None = None,
    outcome: str = OUTCOME_OK,
    scope: str | None = None,
    version: int | None = None,
    changed: list[str] | None = None,
    content_hash: str | None = None,
    reason: str | None = None,
    actor_scope: str | None = None,
    fallback_from: str | None = None,
    fallback_to: str | None = None,
    required: bool | None = None,
) -> None:
    """Write one persona audit row on the caller's transaction.

    ``required`` defaults to True for admin mutations and False for the
    per-turn selection/fallback/denial observations. Pass ``required=True``
    explicitly for any new security-critical action.
    """
    if required is None:
        required = action in ADMIN_MUTATION_ACTIONS
    await log_audit_action(
        tenant_id=tenant_id,
        user_id=user_id,
        action=action,
        resource_type=RESOURCE_TYPE,
        resource_id=resource_id,
        outcome=outcome,
        new_value=_payload(
            scope=scope,
            version=version,
            changed=changed,
            content_hash=content_hash,
            reason=reason,
            actor_scope=actor_scope,
            fallback_from=fallback_from,
            fallback_to=fallback_to,
        ),
        required=required,
        session=db,
    )


async def audit_persona_localize(
    db: AsyncSession,
    *,
    tenant_id: UUID | None,
    user_id: UUID | None,
    persona_id: UUID | None,
    scope: str | None,
    request_id: str,
    source_locale: str,
    target_locales: list[str],
    outcome: str = OUTCOME_OK,
    error_code: str | None = None,
    model: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    cost_micros: int | None = None,
) -> None:
    """Audit one ``persona.localize`` attempt with a closed, text-free schema.

    Only ids, locale codes, counts, model name, token/cost metadata and stable
    outcome/error codes are written. Source metadata and generated text never
    enter the payload (ADR-0087 §13).
    """
    payload: dict[str, Any] = {
        "scope": scope,
        "task": "persona_localize",
        "request_id": request_id,
        "source_locale": source_locale,
        "target_locales": list(target_locales),
        "target_count": len(target_locales),
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cost_micros": cost_micros,
    }
    if error_code:
        payload["error_code"] = error_code
    await log_audit_action(
        tenant_id=tenant_id,
        user_id=user_id,
        action=PERSONA_LOCALIZE,
        resource_type=RESOURCE_TYPE,
        resource_id=persona_id,
        outcome=outcome,
        new_value=payload,
        required=True,
        session=db,
    )


__all__ = [
    "ADMIN_MUTATION_ACTIONS",
    "OUTCOME_DENIED",
    "OUTCOME_ERROR",
    "OUTCOME_OK",
    "PERSONA_ARCHIVE",
    "PERSONA_CREATE",
    "PERSONA_DEFAULT_LOCK",
    "PERSONA_DEFAULT_SET",
    "PERSONA_DRAFT_DISCARD",
    "PERSONA_DUPLICATE",
    "PERSONA_FALLBACK",
    "PERSONA_LOCALE_REVIEW",
    "PERSONA_LOCALIZE",
    "PERSONA_MEDIA_UPLOAD",
    "PERSONA_PHI_ATTESTED",
    "PERSONA_PHI_BLOCKED",
    "PERSONA_PUBLISH",
    "PERSONA_SELECTED",
    "PERSONA_SWITCH",
    "PERSONA_TOOL_DENIED",
    "PERSONA_UPDATE",
    "PERSONA_VERSION_RESTORE",
    "RESOURCE_TYPE",
    "audit_persona",
    "audit_persona_localize",
]
