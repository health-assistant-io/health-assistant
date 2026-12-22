# ruff: noqa: B904 -- long immutable strings; reflow when touched
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.providers import setup as byok_setup
from app.ai.providers.enums import ProviderType
from app.ai.providers.service import AIProviderService, AssignmentReferenceError
from app.ai.providers.task_registry import TaskPhiClass, get_task_def, task_scope_allows
from app.ai.schemas.config import (
    AIConfigSummary,
    AIConfigUpdate,
    AIModelCreate,
    AIModelResponse,
    AIModelUpdate,
    AIProviderCreate,
    AIProviderResponse,
    AIProviderUpdate,
    AIProviderWithModelsResponse,
    AITaskAssignmentCreate,
    AITaskAssignmentResponse,
    AITaskAssignmentUpdate,
    AIUsageResponse,
    AIUsageTaskRow,
    ProviderPresetResponse,
    ProviderPresetsResponse,
    ProviderSetDefaultRequest,
    ProviderSetDefaultResponse,
    ProviderSetupRequest,
    ProviderSetupResponse,
)
from app.core.authz.scope_checks import (
    check_requested_scope,
    check_scope_access,
)
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.ai_provider_model import AIModel, AIProviderModel, AIScope
from app.models.ai_task_model import AICallLog, AITaskDef
from app.models.enums import AICallStatus, AIModelCapability, Role
from app.schemas.user import TokenData
from app.services.audit.audit_service import (
    OUTCOME_ERROR,
    OUTCOME_OK,
    log_audit_action,
)
from app.services.auth import step_up

# Product-specific configuration (summary, settings, defaults, usage and the
# public preset surface) keeps the historical ``/ai-config`` prefix. Providers,
# models and task assignments are canonical under ``/ai`` and stay mounted at
# ``/ai-config`` as old-path aliases (ADR-0084); the canonical and alias routes
# share the handler functions and dependency graph declared below.
router = APIRouter(prefix="/ai-config", tags=["AI Configuration"])
providers_router = APIRouter(tags=["AI Configuration"])
assignments_router = APIRouter(tags=["AI Configuration"])
assignments_alias_router = APIRouter(tags=["AI Configuration"])


def verify_provider_access(provider, current_user: TokenData) -> None:
    """Ensure ``current_user`` may read or modify ``provider``.

    Provider records carry an api_key, so reads + writes are scope-checked
    against the row's ``tenant_id``/``user_id``/``scope`` before any response
    is built.
    """
    check_scope_access(
        provider.scope,
        current_user,
        tenant_id=provider.tenant_id,
        user_id=provider.user_id,
    )


def verify_model_access(model, provider, current_user: TokenData) -> None:
    """Scope-check via the model's owning provider."""
    if provider is None:
        # Caller couldn't resolve the provider — treat as forbidden rather
        # than leak the existence/absence of the model.
        raise HTTPException(status_code=403, detail="Access denied")
    verify_provider_access(provider, current_user)


async def _enforce_admin_scope(scope: Any, current_user: TokenData) -> None:
    """Demand a fresh ``ai_config`` proof for a SYSTEM/TENANT mutation.

    AI configuration at the SYSTEM or TENANT layer is shared infrastructure:
    a live ADMIN session is not proof of presence, so every mutation asks for
    the product-local step-up action. ``USER``-scope rows are the caller's own
    personal configuration (personal API key, personal task preferences), so
    they stay un-gated — step-up protects admin authority, not a user's own
    data.

    Callers must run their authorization/scope check and any hidden-404
    resolution **before** this helper, so a non-admin sees the ordinary
    ``403 forbidden_scope`` and never a step-up challenge. ``scope`` is the
    resolved row's scope (update/delete) or the payload/default scope
    (create); an unresolved target must not reach this helper.
    """
    if str(scope).lower() in ("system", "tenant"):
        await step_up.enforce(current_user, step_up.StepUpAction.AI_CONFIG)


# Provider endpoints
@providers_router.post(
    "/providers", response_model=AIProviderResponse, status_code=status.HTTP_201_CREATED
)
async def create_provider(
    provider_data: AIProviderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Create a new AI provider"""
    service = AIProviderService(db, actor=current_user)

    check_scope_access(
        provider_data.scope,
        current_user,
        tenant_id=provider_data.tenant_id,
        user_id=provider_data.user_id or current_user.user_id,
    )

    if provider_data.scope == AIScope.TENANT and not provider_data.tenant_id:
        provider_data.tenant_id = current_user.tenant_id

    if provider_data.scope == AIScope.USER and not provider_data.user_id:
        provider_data.user_id = current_user.user_id

    await _enforce_admin_scope(provider_data.scope, current_user)

    try:
        provider = await service.create_provider(provider_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AIProviderResponse.model_validate(provider)


@providers_router.get("/providers", response_model=list[AIProviderResponse])
async def get_providers(
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    scope: AIScope | None = None,
    is_active: bool | None = True,
    include_models: bool | None = False,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get all AI providers with optional filtering"""
    service = AIProviderService(db, actor=current_user)

    # Security: validate requested scope
    if scope:
        check_scope_access(scope, current_user, tenant_id=tenant_id, user_id=user_id)

    # If no scope specified, we filter based on user context
    search_tenant_id = tenant_id
    search_user_id = user_id

    if not scope:
        # Standard users see system and their own
        # Admins see system, their tenant, and their own
        if current_user.role == Role.USER.value:
            # We need to fetch both system and user scope.
            # The service.get_providers might need to be called multiple times or updated.
            # For simplicity, if no scope is requested, we show what they have access to.
            search_user_id = current_user.user_id
            search_tenant_id = None  # Don't show tenant providers to users
        elif current_user.role == Role.ADMIN.value:
            search_tenant_id = current_user.tenant_id
            search_user_id = current_user.user_id
        # SYSTEM_ADMIN sees everything if no filters applied

    providers = await service.get_providers(
        tenant_id=search_tenant_id,
        user_id=search_user_id,
        is_active=is_active,
        include_models=include_models,
        scope=scope,
    )

    return [AIProviderResponse.model_validate(p) for p in providers]


@providers_router.get("/providers/{provider_id}", response_model=AIProviderResponse)
async def get_provider(
    provider_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get a specific AI provider.

    Tenant/user scoped via :func:`verify_provider_access` so cross-tenant
    reads are impossible (provider rows carry an api_key).
    """
    service = AIProviderService(db, actor=current_user)
    provider = await service.get_provider(provider_id)

    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")

    verify_provider_access(provider, current_user)
    return AIProviderResponse.model_validate(provider)


@providers_router.get(
    "/providers/{provider_id}/with-models", response_model=AIProviderWithModelsResponse
)
async def get_provider_with_models(
    provider_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get a specific AI provider with its models (scope-checked)."""
    service = AIProviderService(db, actor=current_user)
    provider = await service.get_provider(provider_id)

    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")

    verify_provider_access(provider, current_user)

    models = await service.get_models(provider_id=provider_id, is_active=True)

    provider_dict = provider.to_dict()
    provider_dict["models"] = [AIModelResponse.model_validate(m) for m in models]

    return AIProviderWithModelsResponse(**provider_dict)


@providers_router.put("/providers/{provider_id}", response_model=AIProviderResponse)
async def update_provider(
    provider_id: UUID,
    provider_data: AIProviderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Update an AI provider"""
    service = AIProviderService(db, actor=current_user)

    # Security: Fetch existing to check scope
    existing = await service.get_provider(provider_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Provider not found")

    check_scope_access(
        existing.scope,
        current_user,
        tenant_id=existing.tenant_id,
        user_id=existing.user_id,
    )

    await _enforce_admin_scope(existing.scope, current_user)

    try:
        updated = await service.update_provider(provider_id, provider_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AIProviderResponse.model_validate(updated)


@providers_router.delete("/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(
    provider_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Delete an AI provider"""
    service = AIProviderService(db, actor=current_user)

    # Security: Check ownership
    existing = await service.get_provider(provider_id)
    if not existing:
        return None  # Already gone

    check_scope_access(
        existing.scope,
        current_user,
        tenant_id=existing.tenant_id,
        user_id=existing.user_id,
    )

    await _enforce_admin_scope(existing.scope, current_user)

    await service.delete_provider(provider_id)
    return None


@providers_router.get("/providers/{provider_id}/fetch-external-models")
async def fetch_external_models(
    provider_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Fetch available models from the provider's external API.

    Scope-checked against the provider row; ``api_base`` is SSRF-guarded
    (scheme + DNS-aware private/loopback blocking) inside the service via
    ``guard_api_base`` — audit 2026-09-11 S-2.

    Decision-only providers (ADR-0032 D13) validate via the decision probe
    instead of a catalog fetch: success returns the persisted decision
    models, a failed probe maps to the same error surface (never an oracle).
    """
    service = AIProviderService(db, actor=current_user)
    provider = await service.get_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")

    verify_provider_access(provider, current_user)

    async def _log_probe(action: str, outcome: str, detail: str | None = None) -> None:
        await log_audit_action(
            required=True,
            tenant_id=provider.tenant_id,
            user_id=current_user.user_id,
            action=action,
            resource_type="ai_provider",
            resource_id=provider.id,
            outcome=outcome,
            new_value={"detail": detail} if detail else None,
        )

    if provider.provider_type == ProviderType.DECISION.value:
        try:
            result = await _probe_decision_provider_models(db, provider)
        except Exception:
            logger = __import__("logging").getLogger(__name__)
            logger.exception("decision probe failed for provider %s", provider_id)
            await _log_probe("ai.provider.probe", OUTCOME_ERROR)
            raise HTTPException(status_code=502, detail="Decision provider probe failed")
        await _log_probe("ai.provider.probe", OUTCOME_OK)
        return result

    try:
        models = await service.fetch_external_models(provider_id)
    except ValueError as e:
        # guard_api_base's client-facing SSRF/config violation message.
        await _log_probe("ai.provider.test", OUTCOME_ERROR, "invalid_api_base")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception:
        logger = __import__("logging").getLogger(__name__)
        logger.exception("fetch_external_models failed for provider %s", provider_id)
        await _log_probe("ai.provider.test", OUTCOME_ERROR)
        raise HTTPException(status_code=502, detail="Upstream provider request failed")
    await _log_probe("ai.provider.test", OUTCOME_OK)
    return models


def _preset_derived_probe_model(provider: AIProviderModel) -> AIModel | None:
    """A throwaway probe model derived from the provider's preset stamp.

    §15 single-source: the probe id comes from the synced canonical data
    (the preset's ``decision_models[0].id`` / ``decision_default``) —
    never a code literal. Returns None when nothing can be derived
    (no preset stamp, or the preset declares no decision models): the
    caller fails honestly instead of inventing an id.
    """
    from app.ai.providers.presets import ALL_PRESETS, decision_probe_model_id

    if not provider.preset_key:
        return None
    preset = ALL_PRESETS.get(provider.preset_key)
    if preset is None:
        return None
    try:
        model_name = decision_probe_model_id(preset)
    except ValueError:
        return None
    return AIModel(
        provider_id=provider.id,
        name=model_name,
        model_name=model_name,
        capabilities=[AIModelCapability.DECISION.value],
        decision_transport="systemone",
    )


async def _probe_decision_provider_models(
    db: AsyncSession, provider: AIProviderModel
) -> list[dict[str, Any]]:
    """Probe a decision provider and return its persisted decision models."""
    from sqlalchemy import select as sa_select

    from app.ai.decide import DecisionProbeInput, probe_decision_provider

    decision_models = (
        (
            await db.execute(
                sa_select(AIModel).where(
                    AIModel.provider_id == provider.id,
                    AIModel.is_active.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    probe_model = decision_models[0] if decision_models else _preset_derived_probe_model(provider)
    if probe_model is None:
        raise RuntimeError(
            "no decision model to probe: add a decision model to this provider, then revalidate"
        )
    result = await asyncio.to_thread(
        probe_decision_provider,
        DecisionProbeInput(
            provider=provider,
            model=probe_model,
            api_key=provider.get_api_key_plaintext() or "",
        ),
    )
    if not result.ok:
        raise RuntimeError(result.error or "decision probe failed")
    return [
        {"id": model.model_name, "name": model.name, "owned_by": provider.name}
        for model in decision_models
    ]


# Model endpoints
@providers_router.post(
    "/providers/{provider_id}/models",
    response_model=AIModelResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_model(
    provider_id: UUID,
    model_data: AIModelCreate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Create a new AI model for a provider (scope-checked)."""
    service = AIProviderService(db, actor=current_user)

    provider = await service.get_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")

    verify_provider_access(provider, current_user)

    # The row is created under the body's provider; resolve and check that
    # target too, so a mismatched path cannot launder an admin-scope write
    # past the gate.
    target = await service.get_provider(model_data.provider_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    verify_provider_access(target, current_user)
    await _enforce_admin_scope(target.scope, current_user)

    model = await service.create_model(model_data)
    return AIModelResponse.model_validate(model)


@providers_router.get("/providers/{provider_id}/models", response_model=list[AIModelResponse])
async def get_models_for_provider(
    provider_id: UUID,
    is_active: bool | None = True,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get all models for a specific provider (scope-checked)."""
    service = AIProviderService(db, actor=current_user)
    provider = await service.get_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")
    verify_provider_access(provider, current_user)

    models = await service.get_models(provider_id=provider_id, is_active=is_active)
    return [AIModelResponse.model_validate(m) for m in models]


@providers_router.get("/models/{model_id}", response_model=AIModelResponse)
async def get_model(
    model_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get a specific AI model (scope-checked via owning provider)."""
    service = AIProviderService(db, actor=current_user)
    model = await service.get_model(model_id)

    if not model:
        raise HTTPException(status_code=404, detail="Model not found")

    provider = await service.get_provider(model.provider_id)
    verify_model_access(model, provider, current_user)

    return AIModelResponse.model_validate(model)


@providers_router.put("/models/{model_id}", response_model=AIModelResponse)
async def update_model(
    model_id: UUID,
    model_data: AIModelUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Update an AI model (scope-checked via owning provider)."""
    service = AIProviderService(db, actor=current_user)

    model = await service.get_model(model_id)
    if not model:
        raise HTTPException(status_code=404, detail="Model not found")

    provider = await service.get_provider(model.provider_id)
    verify_model_access(model, provider, current_user)
    assert provider is not None  # verify_model_access refused a missing owner

    await _enforce_admin_scope(provider.scope, current_user)

    updated = await service.update_model(model_id, model_data)
    return AIModelResponse.model_validate(updated)


@providers_router.delete("/models/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model(
    model_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Delete an AI model (scope-checked via owning provider)."""
    service = AIProviderService(db, actor=current_user)

    model = await service.get_model(model_id)
    if not model:
        return None

    provider = await service.get_provider(model.provider_id)
    verify_model_access(model, provider, current_user)
    assert provider is not None  # verify_model_access refused a missing owner

    await _enforce_admin_scope(provider.scope, current_user)

    await service.delete_model(model_id)
    return None


def _guard_phi_allowed(task_type: str, phi_allowed: bool) -> None:
    """D17 PHI scope guard: the explicit opt-in exists only on PHI-class tasks.

    Decision_* slots and the PHI-class chat/extraction tasks may carry it;
    a task whose registry ``phi_class`` is ``none`` has no clinical prompt to
    gate, so setting the flag there is a 422.
    """
    if not phi_allowed:
        return
    definition = get_task_def(task_type)
    if definition is None or definition.phi_class != TaskPhiClass.PHI:
        raise HTTPException(
            status_code=422,
            detail="phi_allowed applies to PHI-class task assignments only",
        )


def _guard_fallback(task_type: str, fallback_model_id: UUID | None) -> None:
    """ADR-0037: a capability default IS the fallback — it cannot declare one.

    Fallbacks live only on specialist assignments; the capability default slot's
    own fallback hop is the resolution chain itself.
    """
    definition = get_task_def(task_type)
    if definition is not None and definition.capability_default and fallback_model_id is not None:
        raise HTTPException(
            status_code=422,
            detail="A capability default cannot declare a fallback (ADR-0037)",
        )


def _guard_task_scope(task_type: str, scope: AIScope) -> None:
    """Plan 260: refuse a task assignment outside its registry scope policy."""
    definition = get_task_def(task_type)
    if definition is None:
        return
    if not task_scope_allows(definition, scope):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "task_scope_not_allowed",
                "message": (
                    f"Task '{definition.id}' cannot be configured at {str(scope).lower()} "
                    f"scope (policy: {definition.scope_policy.value})."
                ),
            },
        )


def _assignment_scope_allowed(assignment: Any) -> bool:
    definition = get_task_def(assignment.task_type)
    return definition is not None and task_scope_allows(definition, assignment.scope)


# Task assignment endpoints
@assignments_router.post(
    "/tasks",
    response_model=AITaskAssignmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_task_assignment(
    assignment_data: AITaskAssignmentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Create a new task assignment (the DB enforces the single-slot law)."""
    service = AIProviderService(db, actor=current_user)

    _guard_phi_allowed(assignment_data.task_type, assignment_data.phi_allowed)
    _guard_fallback(assignment_data.task_type, assignment_data.fallback_model_id)
    _guard_task_scope(assignment_data.task_type, assignment_data.scope)
    check_scope_access(
        assignment_data.scope,
        current_user,
        tenant_id=assignment_data.tenant_id,
        user_id=assignment_data.user_id or current_user.user_id,
    )

    if assignment_data.scope == AIScope.TENANT and not assignment_data.tenant_id:
        assignment_data.tenant_id = current_user.tenant_id

    if assignment_data.scope == AIScope.USER and not assignment_data.user_id:
        assignment_data.user_id = current_user.user_id

    await _enforce_admin_scope(assignment_data.scope, current_user)

    try:
        assignment = await service.create_task_assignment(assignment_data)
    except IntegrityError:
        # uq_ai_task_assignments_scope_task: one ACTIVE row per scope key.
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "code": "assignment_conflict",
                "message": (
                    "An active assignment already exists for this scope and task — "
                    "update it instead of creating a second one."
                ),
            },
        )
    except AssignmentReferenceError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return AITaskAssignmentResponse.model_validate(assignment)


@assignments_router.get("/tasks", response_model=list[AITaskAssignmentResponse])
async def get_task_assignments(
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    scope: AIScope | None = None,
    task_type: str | None = None,
    include_revoked: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get task assignments with optional filtering (active by default)."""
    service = AIProviderService(db, actor=current_user)

    # Security: validate requested scope
    if scope:
        check_scope_access(scope, current_user, tenant_id=tenant_id, user_id=user_id)

    search_tenant_id = tenant_id
    search_user_id = user_id

    if not scope:
        if current_user.role == Role.USER.value:
            search_user_id = current_user.user_id
            search_tenant_id = None
        elif current_user.role == Role.ADMIN.value:
            search_tenant_id = current_user.tenant_id
            search_user_id = current_user.user_id

    assignments = await service.get_task_assignments(
        tenant_id=search_tenant_id,
        user_id=search_user_id,
        task_type=task_type,
        is_active=None if include_revoked else True,
        scope=scope,
    )
    return [AITaskAssignmentResponse.model_validate(a) for a in assignments]


@assignments_router.get("/tasks/{assignment_id}", response_model=AITaskAssignmentResponse)
async def get_task_assignment(
    assignment_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get a specific task assignment"""
    service = AIProviderService(db, actor=current_user)
    assignment = await service.get_task_assignment(assignment_id)

    if not assignment or not _assignment_scope_allowed(assignment):
        raise HTTPException(status_code=404, detail="Assignment not found")

    check_scope_access(
        assignment.scope,
        current_user,
        tenant_id=assignment.tenant_id,
        user_id=assignment.user_id,
    )

    return AITaskAssignmentResponse.model_validate(assignment)


@assignments_router.put("/tasks/{assignment_id}", response_model=AITaskAssignmentResponse)
async def update_task_assignment(
    assignment_id: UUID,
    assignment_data: AITaskAssignmentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Update a task assignment's binding (task identity is immutable)."""
    service = AIProviderService(db, actor=current_user)

    assignment = await service.get_task_assignment(assignment_id)
    if not assignment or not _assignment_scope_allowed(assignment):
        raise HTTPException(status_code=404, detail="Assignment not found")

    if assignment_data.phi_allowed is not None:
        _guard_phi_allowed(assignment.task_type or "", assignment_data.phi_allowed)
    if "fallback_model_id" in assignment_data.model_fields_set:
        _guard_fallback(assignment.task_type or "", assignment_data.fallback_model_id)

    check_scope_access(
        assignment.scope,
        current_user,
        tenant_id=assignment.tenant_id,
        user_id=assignment.user_id,
    )

    await _enforce_admin_scope(assignment.scope, current_user)

    try:
        updated = await service.update_task_assignment(assignment_id, assignment_data)
    except AssignmentReferenceError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "task_scope_not_allowed", "message": str(exc)},
        ) from exc

    if not updated:
        raise HTTPException(status_code=404, detail="Assignment not found")

    return AITaskAssignmentResponse.model_validate(updated)


@assignments_router.delete("/tasks/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_task_assignment(
    assignment_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Revoke a task assignment (rows are revoked, never deleted)."""
    service = AIProviderService(db, actor=current_user)

    assignment = await service.get_task_assignment(assignment_id)
    if not assignment or not _assignment_scope_allowed(assignment):
        return None

    check_scope_access(
        assignment.scope,
        current_user,
        tenant_id=assignment.tenant_id,
        user_id=assignment.user_id,
    )

    await _enforce_admin_scope(assignment.scope, current_user)

    await service.revoke_task_assignment(assignment_id)
    return None


@assignments_router.get("/tasks/active/{task_type}", response_model=AITaskAssignmentResponse)
async def get_active_task_assignment(
    task_type: str,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get the active assignment for a specific task type.

    Tenant/user scoped (``check_requested_scope``): the query parameters
    select which configuration layer resolves — never a layer the caller
    cannot read.
    """
    service = AIProviderService(db, actor=current_user)

    check_requested_scope(current_user, tenant_id=tenant_id, user_id=user_id)

    # Use explicitly requested user_id or fall back to current user
    search_user_id = user_id or current_user.user_id
    search_tenant_id = tenant_id or current_user.tenant_id

    assignment = await service.get_active_assignment_for_task(
        task_type, search_tenant_id, search_user_id
    )

    if not assignment:
        raise HTTPException(status_code=404, detail="No active assignment found for task type")

    return AITaskAssignmentResponse.model_validate(assignment)


# Old-path aliases for the task-assignment noun rename (route kind): each alias
# registers the same handler function, so its dependency graph is identical.
assignments_alias_router.add_api_route(
    "/task-assignments",
    create_task_assignment,
    methods=["POST"],
    response_model=AITaskAssignmentResponse,
    status_code=status.HTTP_201_CREATED,
)
assignments_alias_router.add_api_route(
    "/task-assignments",
    get_task_assignments,
    methods=["GET"],
    response_model=list[AITaskAssignmentResponse],
)
assignments_alias_router.add_api_route(
    "/task-assignments/active/{task_type}",
    get_active_task_assignment,
    methods=["GET"],
    response_model=AITaskAssignmentResponse,
)
assignments_alias_router.add_api_route(
    "/task-assignments/{assignment_id}",
    get_task_assignment,
    methods=["GET"],
    response_model=AITaskAssignmentResponse,
)
assignments_alias_router.add_api_route(
    "/task-assignments/{assignment_id}",
    update_task_assignment,
    methods=["PUT"],
    response_model=AITaskAssignmentResponse,
)
assignments_alias_router.add_api_route(
    "/task-assignments/{assignment_id}",
    revoke_task_assignment,
    methods=["DELETE"],
    status_code=status.HTTP_204_NO_CONTENT,
)


# Summary endpoint
@router.get("/summary", response_model=AIConfigSummary)
async def get_config_summary(
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    scope: AIScope | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get a summary of AI configuration"""
    service = AIProviderService(db, actor=current_user)

    # Security check if scope is specified
    if scope:
        check_scope_access(scope, current_user, tenant_id=tenant_id, user_id=user_id)

    search_tenant_id = tenant_id
    search_user_id = user_id

    if not scope:
        if current_user.role == Role.USER.value:
            search_user_id = current_user.user_id
            search_tenant_id = current_user.tenant_id
        elif current_user.role == Role.ADMIN.value:
            search_tenant_id = current_user.tenant_id
            search_user_id = current_user.user_id
    elif str(scope).lower() == "user" and search_tenant_id is None:
        # Tenant context is needed to resolve inherited defaults, never to
        # widen the returned USER-scope rows (the service filters by scope).
        search_tenant_id = current_user.tenant_id

    return await service.get_config_summary(
        tenant_id=search_tenant_id, user_id=search_user_id, scope=scope
    )


@router.put("/settings", status_code=status.HTTP_204_NO_CONTENT)
async def update_ai_settings(
    config_data: AIConfigUpdate,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    scope: AIScope = AIScope.TENANT,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Update AI-specific settings"""
    service = AIProviderService(db, actor=current_user)

    # Security check
    check_scope_access(scope, current_user, tenant_id=tenant_id, user_id=user_id)

    await _enforce_admin_scope(scope, current_user)

    target_tenant_id = tenant_id
    if scope == AIScope.TENANT and not target_tenant_id:
        target_tenant_id = current_user.tenant_id

    success = await service.update_ai_settings(
        config_data=config_data,
        tenant_id=target_tenant_id,
        user_id=user_id,
        current_user_id=current_user.user_id,
    )

    if not success:
        raise HTTPException(status_code=400, detail="Failed to update settings")

    return None


@router.get("/default-for-task/{task_type}", response_model=dict[str, Any])
async def get_default_for_task(
    task_type: str,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Get the default provider and model for a specific task type.

    Tenant/user scoped (``check_requested_scope``): a caller can only resolve
    the layers it may read, so another tenant's resolved provider/model
    configuration is unreachable.
    """
    service = AIProviderService(db, actor=current_user)

    check_requested_scope(current_user, tenant_id=tenant_id, user_id=user_id)

    search_user_id = user_id or current_user.user_id
    search_tenant_id = tenant_id or current_user.tenant_id

    assignment = await service.get_active_assignment_for_task(
        task_type, search_tenant_id, search_user_id
    )

    if not assignment:
        raise HTTPException(status_code=404, detail="No active assignment found for task type")

    provider = await service.get_provider(assignment.provider_id)
    model = await service.get_model(assignment.model_id) if assignment.model_id else None

    return {
        "provider": AIProviderResponse.model_validate(provider),
        "model": AIModelResponse.model_validate(model) if model else None,
    }


@router.get("/usage", response_model=AIUsageResponse)
async def get_ai_usage(
    window_days: int = 30,
    tenant_id: UUID | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Tenant-scoped AI usage: per-task calls, tokens, cost and errors.

    Admin-only (tenant admins for their tenant, system admins for any). The
    window is bounded to the audit table's declared retention class
    (``operational``) — this endpoint proves ``ai_call_logs`` earns its keep.
    """
    if current_user.role not in (Role.ADMIN.value, Role.SYSTEM_ADMIN.value):
        raise HTTPException(status_code=403, detail="Admin role required")
    window_days = max(1, min(window_days, 365))
    target_tenant = tenant_id or current_user.tenant_id
    if target_tenant is None:
        raise HTTPException(status_code=422, detail="tenant_id is required")
    if current_user.role != Role.SYSTEM_ADMIN.value and str(target_tenant) != str(
        current_user.tenant_id
    ):
        raise HTTPException(status_code=403, detail="Cannot read another tenant's usage")

    since = datetime.now(UTC) - timedelta(days=window_days)
    calls = func.count(AICallLog.id)
    errors = func.count(AICallLog.id).filter(AICallLog.status != AICallStatus.OK)
    prompt_tokens = func.coalesce(func.sum(AICallLog.prompt_tokens), 0)
    completion_tokens = func.coalesce(func.sum(AICallLog.completion_tokens), 0)
    cost = func.sum(AICallLog.cost_micros)
    priced_calls = func.count(AICallLog.id).filter(AICallLog.cost_micros.is_not(None))
    avg_latency = func.avg(AICallLog.latency_ms)
    last_call = func.max(AICallLog.started_at)

    rows = (
        await db.execute(
            select(
                AITaskDef.code,
                calls,
                errors,
                prompt_tokens,
                completion_tokens,
                cost,
                priced_calls,
                avg_latency,
                last_call,
            )
            .join(AITaskDef, AITaskDef.id == AICallLog.task_type_id)
            .where(AICallLog.tenant_id == target_tenant, AICallLog.started_at >= since)
            .group_by(AITaskDef.code)
            .order_by(calls.desc())
        )
    ).all()

    task_rows = [
        AIUsageTaskRow(
            task_type=code,
            calls=int(count or 0),
            errors=int(error_count or 0),
            prompt_tokens=int(prompt or 0),
            completion_tokens=int(completion or 0),
            cost_micros=int(cost_micros) if cost_micros is not None else None,
            priced_calls=int(priced or 0),
            unpriced_calls=int(count or 0) - int(priced or 0),
            avg_latency_ms=float(avg) if avg is not None else None,
            last_call_at=last,
        )
        for code, count, error_count, prompt, completion, cost_micros, priced, avg, last in rows
    ]
    return AIUsageResponse(
        window_days=window_days,
        since=since,
        total_calls=sum(row.calls for row in task_rows),
        total_errors=sum(row.errors for row in task_rows),
        total_cost_micros=(
            sum(row.cost_micros or 0 for row in task_rows)
            if any(row.cost_micros is not None for row in task_rows)
            else None
        ),
        priced_calls=sum(row.priced_calls for row in task_rows),
        unpriced_calls=sum(row.unpriced_calls for row in task_rows),
        tasks=task_rows,
    )


# BYOK one-click setup (§15) — scope-aware (SYSTEM / TENANT / USER)


@router.get("/provider-presets", response_model=ProviderPresetsResponse)
async def list_provider_presets():
    """The preset surface (§15 canonical data + health overlay).

    ``presets`` covers every mappable preset (``ALL_PRESETS`` — including
    decision-only entries such as ``typesafe``). ``order`` is the TILE
    surface (family order minus health-disabled presets; the docs-verified
    ``typesafe`` preset rides the order like every preset — the §13.3
    exposure switch flipped 2026-10-13). Public metadata only — no keys,
    no secrets. Disabled registry-native presets are reported with their
    recorded reasons so the UI stays explainable.
    """
    from app.ai.providers.presets import (
        ALL_PRESETS,
        DISABLED_PRESET_REASONS,
        PRESET_ORDER,
    )

    presets = {
        key: ProviderPresetResponse(
            key=key,
            name=row["name"],
            provider_type=row["type"],
            wire_type=row["wire_type"],
            base_url=row["base_url"],
            fixed_base=row["fixed_base"],
            local=row["local"],
            key_url=row["key_url"],
            preferred_model=row["preferred_model"],
            curated_models=row["curated_models"],
            stt_model=row["stt_model"],
            embeddings_model=row["embeddings_model"],
            decision_models=row["decision_models"],
            decision_default=row["decision_default"],
            provisional=row["provisional"],
            steps=row["steps"],
            free_tier_note=row["free_tier_note"],
        )
        for key, row in ALL_PRESETS.items()
    }
    return ProviderPresetsResponse(
        order=[key for key in PRESET_ORDER if key in presets],
        presets=presets,
        disabled=dict(DISABLED_PRESET_REASONS),
    )


def _scope_context(scope: AIScope, current_user: TokenData) -> dict[str, Any]:
    """The (tenant_id, user_id) pair the requested scope binds to.

    Mirrors ``create_provider``: SYSTEM rows carry neither id, TENANT rows
    the caller's tenant, USER rows the caller's own ids.
    """
    if scope == AIScope.SYSTEM:
        return {"tenant_id": None, "user_id": None}
    if scope == AIScope.TENANT:
        return {"tenant_id": current_user.tenant_id, "user_id": None}
    return {"tenant_id": current_user.tenant_id, "user_id": current_user.user_id}


@providers_router.post(
    "/providers/{preset_key}/setup",
    response_model=ProviderSetupResponse,
)
async def setup_provider(
    preset_key: str,
    body: ProviderSetupRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """One-click provider setup from a curated preset (ai-features §15).

    Scope-aware: SYSTEM (system admins), TENANT (tenant admins) or USER
    (personal). Fetch-first validation: the key is verified against the
    vendor's real catalog before anything persists. Failures return the
    §15 error enum (``code`` + optional ``suspected_vendor``) — never a raw
    vendor dump.
    """
    check_scope_access(
        body.scope,
        current_user,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
    )

    await _enforce_admin_scope(body.scope, current_user)

    try:
        outcome = await byok_setup.setup_provider_from_preset(
            db,
            preset_key,
            body.api_key,
            scope=body.scope,
            name=body.name,
            options=byok_setup.SetupOptions(
                curated_ids=body.options.curated_ids,
                bind_chat=body.options.bind_chat,
                bind_vision=body.options.bind_vision,
                bind_stt=body.options.bind_stt,
                bind_embeddings=body.options.bind_embeddings,
                bind_decision=body.options.bind_decision,
            ),
            **_scope_context(body.scope, current_user),
            actor=current_user,
        )
    except byok_setup.UnknownPresetError:
        raise HTTPException(status_code=404, detail="Unknown provider preset")
    except byok_setup.SetupError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": exc.classified.code.value,
                "suspected_vendor": exc.classified.suspected_vendor,
                "message": exc.vendor_message,
            },
        )
    except AssignmentReferenceError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    provider = await AIProviderService(db).get_provider(outcome.provider_id)
    return ProviderSetupResponse(
        provider=AIProviderResponse.model_validate(provider),
        catalog_count=outcome.catalog_count,
        curated_missed=outcome.curated_missed,
        assigned_chat_model=outcome.assigned_chat_model,
        assigned_vision_model=outcome.assigned_vision_model,
        assigned_stt_model=outcome.assigned_stt_model,
        assigned_embeddings_model=outcome.assigned_embeddings_model,
        assigned_decision_slots=outcome.assigned_decision_slots,
    )


@providers_router.put(
    "/providers/{provider_id}/set-default",
    response_model=ProviderSetDefaultResponse,
)
async def set_provider_default(
    provider_id: UUID,
    body: ProviderSetDefaultRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Bind one of the provider's models to a task slot at the provider's
    own scope (SYSTEM/TENANT/USER, guarded by ``verify_provider_access``).

    Capability-guarded (the model must advertise the task's required
    capability) and cross-provider-safe (another provider's model id → 409).
    """
    service = AIProviderService(db, actor=current_user)
    provider = await service.get_provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")

    verify_provider_access(provider, current_user)

    await _enforce_admin_scope(provider.scope, current_user)

    try:
        model = await byok_setup.set_default_model(
            db, provider, body.model_name, body.task, actor=current_user
        )
    except byok_setup.CrossProviderModelError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except AssignmentReferenceError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": exc.code, "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return ProviderSetDefaultResponse(task=body.task, model=AIModelResponse.model_validate(model))
