# ruff: noqa: B904,E501 -- long immutable strings; reflow when touched
import logging
from typing import Any
from uuid import UUID

from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.ai import chat_models
from app.ai.call_audit import attach_call_audit, context_for_task
from app.ai.providers.enums import ProviderType, TaskType
from app.ai.providers.registry import ensure_wired_provider_type, get_llm_builder
from app.ai.providers.resolution import provider_visible_at_scope, resolve_task
from app.ai.providers.task_defs import ensure_task_def, task_def_id
from app.ai.providers.task_registry import (
    TaskPhiClass,
    get_task_def,
    task_scope_allows,
    validate_task_scope_allowed,
)
from app.ai.providers.workflows import build_workflows
from app.ai.schemas.config import (
    AIConfigSummary,
    AIModelCreate,
    AIModelResponse,
    AIModelUpdate,
    AIProviderCreate,
    AIProviderResponse,
    AIProviderUpdate,
    AITaskAssignmentCreate,
    AITaskAssignmentResponse,
    AITaskAssignmentUpdate,
    TaskTypeAssignment,
)
from app.core.config import settings
from app.core.errors import ConflictError, ValidationError
from app.models.ai_provider_model import (
    AIModel,
    AIProviderModel,
    AIScope,
    AITaskAssignment,
)
from app.models.system_setting import SystemSetting
from app.models.tenant_model import TenantModel
from app.services.audit.audit_service import OUTCOME_OK, log_audit_action

logger = logging.getLogger(__name__)


class PHIProviderNotAllowedError(ValueError):
    """D17 provider gate: a PHI-class task has no PHI-approved assignment.

    Raised by :meth:`AIProviderService.get_llm` (chat and every extraction
    task whose registry ``phi_class`` is ``PHI``) when the resolved
    assignment — or the environment fallback — was not explicitly opted in
    with ``phi_allowed``. It is a ``ValueError`` so the streaming guard path
    already surfaces it as a typed ``guard`` failure.
    """

    code = "phi-excluded"


class AssignmentReferenceError(ValueError):
    """A task assignment references a provider/model unusable at its scope.

    Typed client-facing rejection (HTTP 422) for a missing/inactive provider or
    model, a model that belongs to another provider, or a provider/model owned
    by another tenant, another user, or a more narrow scope than the assignment.
    The message never includes key material or upstream details.
    """

    code = "assignment_reference_invalid"


async def validate_assignment_references(
    db: AsyncSession,
    *,
    scope: Any,
    tenant_id: Any,
    user_id: Any,
    provider_id: Any,
    model_id: Any,
    fallback_provider_id: Any,
    fallback_model_id: Any,
) -> None:
    """Reject task-assignment provider/model references outside their scope.

    Both the primary and fallback pairs are checked. A model must exist, be
    active and belong to the referenced (or owning) provider; the provider must
    exist, be active and be visible at the assignment's configuration layer
    (SYSTEM assignment -> SYSTEM provider; TENANT -> SYSTEM or own-tenant;
    USER -> SYSTEM or the same user's personal row).
    """

    async def check_pair(
        *,
        label: str,
        pair_provider_id: Any,
        pair_model_id: Any,
    ) -> None:
        provider: AIProviderModel | None = None
        model: AIModel | None = None
        if pair_model_id is not None:
            model = (
                (await db.execute(select(AIModel).where(AIModel.id == pair_model_id)))
                .scalars()
                .first()
            )
            if model is None or model.is_active is False:
                raise AssignmentReferenceError(
                    f"The {label} model reference is not available at this assignment's scope."
                )
            if pair_provider_id is not None and str(model.provider_id) != str(pair_provider_id):
                raise AssignmentReferenceError(
                    f"The {label} model does not belong to the referenced provider."
                )
            provider = (
                (
                    await db.execute(
                        select(AIProviderModel).where(AIProviderModel.id == model.provider_id)
                    )
                )
                .scalars()
                .first()
            )
            if provider is None or provider.is_active is False:
                raise AssignmentReferenceError(
                    f"The {label} provider reference is not available at this assignment's scope."
                )
        elif pair_provider_id is not None:
            provider = (
                (
                    await db.execute(
                        select(AIProviderModel).where(AIProviderModel.id == pair_provider_id)
                    )
                )
                .scalars()
                .first()
            )
            if provider is None or provider.is_active is False:
                raise AssignmentReferenceError(
                    f"The {label} provider reference is not available at this assignment's scope."
                )
        if provider is not None and not provider_visible_at_scope(
            provider, scope=scope, tenant_id=tenant_id, user_id=user_id
        ):
            raise AssignmentReferenceError(
                f"The {label} provider reference is not available at this assignment's scope."
            )

    await check_pair(
        label="primary",
        pair_provider_id=provider_id,
        pair_model_id=model_id,
    )
    await check_pair(
        label="fallback",
        pair_provider_id=fallback_provider_id,
        pair_model_id=fallback_model_id,
    )


_SECRET_QUERY_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "key",
        "token",
        "access_token",
        "refresh_token",
        "password",
        "secret",
        "client_secret",
        "authorization",
        "sig",
        "signature",
    }
)


def guard_api_base(api_base: str, *, allow_private: bool = False) -> None:
    """Audit 2026-09-11 S-2: validate a provider ``api_base`` for SSRF safety.

    Blocks non-http(s) schemes, unresolvable URLs, and hosts resolving to
    loopback/private/link-local/metadata ranges — including hostnames whose
    DNS resolves internally (the gap the endpoint-level literal-IP check
    couldn't close). Explicitly local providers (``is_local=True`` or a
    local preset) pass ``allow_private=True`` so a self-hosted Ollama/vLLM
    on localhost works in production; the env knobs
    (``INTEGRATION_ALLOWED_HOSTS`` / ``INTEGRATION_BLOCK_PRIVATE_RANGES``)
    and ``DEBUG`` keep working too.

    Plan 88b §4.5: a base URL is also a secret path. ``user:pass@`` userinfo
    and credential-bearing query parameters (``?api_key=…``, ``?token=…``,
    ``?sig=…`` &c.) are refused — ``display_fields`` must never be able to
    make a credential-bearing URL look safe.

    Raises ``ValueError`` with a client-facing message on violation.
    """
    from urllib.parse import parse_qsl, urlsplit

    from app.extensions import polite_http
    from app.extensions.runtime.http import net_guard_config

    if not api_base:
        return

    try:
        parsed = urlsplit(api_base)
    except ValueError as exc:
        raise ValueError("api_base must be a valid URL.") from exc
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("api_base must not embed userinfo (user:password@host).")
    for key, _value in parse_qsl(parsed.query, keep_blank_values=True):
        normalized = key.strip().lower().replace("-", "_")
        if (
            normalized in _SECRET_QUERY_KEYS
            or "secret" in normalized
            or "token" in normalized
            or "api_key" in normalized
        ):
            raise ValueError("api_base must not carry credentials or secrets in its query string.")
    try:
        polite_http.check_url(
            api_base,
            config=net_guard_config(allow_private=settings.DEBUG or allow_private),
        )
    except polite_http.PoliteHttpError as exc:
        raise ValueError(
            "api_base must be an http(s) URL that does not resolve to an "
            "internal, private, or loopback address."
        ) from exc


def _model_reasoning_effort(model: AIModel | None) -> str | None:
    """Reasoning-effort model setting (``settings.reasoning_effort``), if any.

    Stored on the model row's ``settings`` JSONB (e.g. ``"none"`` for a
    reasoning model that must serve tool-calling chat). ``None`` = provider
    default.
    """
    settings_dict = getattr(model, "settings", None) or {}
    value = settings_dict.get("reasoning_effort") if isinstance(settings_dict, dict) else None
    return str(value) if value else None


def _provider_snapshot(provider: AIProviderModel | None) -> dict[str, Any] | None:
    """Audit-safe provider view: presence, never key material (plan 88b §4.5)."""
    if provider is None:
        return None
    scope = provider.scope.value if isinstance(provider.scope, AIScope) else provider.scope
    return {
        "name": provider.name,
        "scope": scope,
        "provider_type": provider.provider_type,
        "api_base": provider.api_base,
        "preset_key": provider.preset_key,
        "is_active": provider.is_active,
        "is_local": provider.is_local,
        "has_api_key": bool(provider.api_key),
        "tenant_id": str(provider.tenant_id) if provider.tenant_id else None,
        "user_id": str(provider.user_id) if provider.user_id else None,
    }


def _model_snapshot(model: AIModel | None) -> dict[str, Any] | None:
    if model is None:
        return None
    return {
        "provider_id": str(model.provider_id),
        "name": model.name,
        "model_name": model.model_name,
        "capabilities": model.get_capabilities(),
        "is_active": model.is_active,
        "max_tokens": model.max_tokens,
        "temperature": model.temperature,
    }


def _assignment_allowed(assignment: AITaskAssignment) -> bool:
    """True when the row's task policy permits its configuration scope."""
    definition = get_task_def(assignment.task_type)
    return definition is not None and task_scope_allows(definition, assignment.scope)


def _assignment_snapshot(assignment: AITaskAssignment | None) -> dict[str, Any] | None:
    if assignment is None:
        return None
    scope = assignment.scope.value if isinstance(assignment.scope, AIScope) else assignment.scope
    task_def = assignment.__dict__.get("task_def")
    return {
        "task_type": task_def.code if task_def is not None else str(assignment.task_type_id),
        "scope": scope,
        "provider_id": str(assignment.provider_id) if assignment.provider_id else None,
        "model_id": str(assignment.model_id) if assignment.model_id else None,
        "fallback_provider_id": (
            str(assignment.fallback_provider_id) if assignment.fallback_provider_id else None
        ),
        "fallback_model_id": (
            str(assignment.fallback_model_id) if assignment.fallback_model_id else None
        ),
        "phi_allowed": assignment.phi_allowed,
        "revoked_at": assignment.revoked_at.isoformat() if assignment.revoked_at else None,
    }


async def _provider_name_conflict(
    db: AsyncSession,
    *,
    scope: Any,
    tenant_id: Any,
    user_id: Any,
    name: str,
    exclude_id: UUID | None = None,
) -> bool:
    """True when another provider in the same scope already carries ``name``."""
    stmt = select(AIProviderModel.id).where(
        AIProviderModel.scope == scope,
        func.lower(func.trim(AIProviderModel.name)) == name.strip().lower(),
    )
    if tenant_id is None:
        stmt = stmt.where(AIProviderModel.tenant_id.is_(None))
    else:
        stmt = stmt.where(AIProviderModel.tenant_id == tenant_id)
    if user_id is None:
        stmt = stmt.where(AIProviderModel.user_id.is_(None))
    else:
        stmt = stmt.where(AIProviderModel.user_id == user_id)
    if exclude_id is not None:
        stmt = stmt.where(AIProviderModel.id != exclude_id)
    return (await db.execute(stmt.limit(1))).scalars().first() is not None


async def _model_name_conflict(
    db: AsyncSession,
    *,
    provider_id: UUID,
    name: str | None = None,
    model_name: str | None = None,
    exclude_id: UUID | None = None,
) -> ConflictError | None:
    """Return the conflict error when the provider already holds the model."""
    checks = []
    if model_name is not None:
        checks.append(func.lower(func.trim(AIModel.model_name)) == model_name.strip().lower())
    if name is not None:
        checks.append(func.lower(func.trim(AIModel.name)) == name.strip().lower())
    if not checks:
        return None
    stmt = select(AIModel).where(AIModel.provider_id == provider_id, or_(*checks))
    if exclude_id is not None:
        stmt = stmt.where(AIModel.id != exclude_id)
    existing = (await db.execute(stmt.limit(1))).scalars().first()
    if existing is None:
        return None
    if model_name is not None and existing.model_name.strip().lower() == model_name.strip().lower():
        return ConflictError(
            f"A model with id '{model_name.strip()}' already exists on this provider."
        )
    return ConflictError(f"A model named '{(name or '').strip()}' already exists on this provider.")


class AIProviderService:
    """Service for managing AI providers, models and task assignments.

    ``actor`` (the requesting :class:`TokenData`) turns the mutation methods
    into required, same-transaction admin audit writers: the audit row is
    appended on ``self.db`` before the commit, so a failed write rolls the
    configuration change back (plan 88b task 5). Read paths and internal
    (worker) callers construct the service without an actor.
    """

    def __init__(self, db: AsyncSession, *, actor: Any = None):
        self.db = db
        self.actor = actor

    async def _audit(
        self,
        action: str,
        resource_type: str,
        resource_id: Any = None,
        *,
        tenant_id: Any = None,
        old_value: dict[str, Any] | None = None,  # gate-allow: *, audit diff
        new_value: dict[str, Any] | None = None,
        outcome: str = OUTCOME_OK,
    ) -> None:
        """Append the required admin row on the caller's transaction."""
        if self.actor is None:
            return
        await log_audit_action(
            required=True,
            session=self.db,
            tenant_id=tenant_id,
            user_id=getattr(self.actor, "user_id", None),
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            old_value=old_value,  # gate-allow: *, audit diff
            new_value=new_value,
        )

    # Providers
    async def get_provider(self, provider_id: UUID) -> AIProviderModel | None:
        """Get a specific provider by ID"""
        result = await self.db.execute(
            select(AIProviderModel).where(AIProviderModel.id == provider_id)
        )
        return result.scalars().first()

    async def get_providers(
        self,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
        is_active: bool | None = None,
        include_models: bool = False,
        scope: AIScope | None = None,
    ) -> list[AIProviderModel]:
        """Get providers with optional filtering"""
        query = select(AIProviderModel)

        if scope:
            query = query.where(AIProviderModel.scope == scope)
            if scope == AIScope.TENANT and tenant_id:
                query = query.where(AIProviderModel.tenant_id == tenant_id)
            elif scope == AIScope.USER and user_id:
                query = query.where(AIProviderModel.user_id == user_id)
        else:
            # Default: show what the user has access to (Personal + Org + System)
            conditions = [AIProviderModel.scope == AIScope.SYSTEM]
            if tenant_id:
                conditions.append(
                    (AIProviderModel.scope == AIScope.TENANT)
                    & (AIProviderModel.tenant_id == tenant_id)
                )
            if user_id:
                conditions.append(
                    (AIProviderModel.scope == AIScope.USER) & (AIProviderModel.user_id == user_id)
                )
            query = query.where(or_(*conditions))

        if is_active is not None:
            query = query.where(AIProviderModel.is_active == is_active)

        if include_models:
            query = query.options(selectinload(AIProviderModel.models))

        query = query.order_by(AIProviderModel.name)
        result = await self.db.execute(query)
        return result.scalars().unique().all()

    async def create_provider(self, provider_data: AIProviderCreate) -> AIProviderModel:
        """Create a new provider. The api_key is encrypted at rest before persistence."""
        ensure_wired_provider_type(provider_data.provider_type)
        guard_api_base(provider_data.api_base or "", allow_private=provider_data.is_local)
        from app.core.encryption import encrypt_secret

        name = provider_data.name.strip()
        if not name:
            raise ValidationError("Provider name is required")
        payload = provider_data.model_dump()
        payload["name"] = name
        if await _provider_name_conflict(
            self.db,
            scope=provider_data.scope,
            tenant_id=provider_data.tenant_id,
            user_id=provider_data.user_id,
            name=name,
        ):
            raise ConflictError(f"A provider named '{name}' already exists.")
        if payload.get("api_key"):
            payload["api_key"] = encrypt_secret(payload["api_key"])
        provider = AIProviderModel(**payload)
        self.db.add(provider)
        try:
            await self.db.flush()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ConflictError(f"A provider named '{name}' already exists.") from exc
        await self._audit(
            "ai.provider.create",
            "ai_provider",
            provider.id,
            tenant_id=provider.tenant_id,
            new_value=_provider_snapshot(provider),
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ConflictError(f"A provider named '{name}' already exists.") from exc
        await self.db.refresh(provider)
        return provider

    async def update_provider(
        self, provider_id: UUID, provider_data: AIProviderUpdate
    ) -> AIProviderModel | None:
        """Update a provider.

        Encrypts any newly-provided api_key before persistence.
        ``api_key`` semantics on update:

          - absent from the patch (``exclude_unset``) → preserve existing key
          - ``None`` or ``""`` → explicitly clear (set to NULL)
          - ``"***xxxx"`` (masked form returned by the response schema) →
            preserve existing key (the UI re-sent the masked value rather
            than the real key)
          - any other string → encrypt and store
        """
        from app.core.encryption import encrypt_secret, looks_masked

        update_dict = provider_data.model_dump(exclude_unset=True)

        if "name" in update_dict and update_dict["name"] is not None:
            name = str(update_dict["name"]).strip()
            if not name:
                raise ValidationError("Provider name is required")
            update_dict["name"] = name
            existing = await self.get_provider(provider_id)
            if existing is not None and await _provider_name_conflict(
                self.db,
                scope=existing.scope,
                tenant_id=existing.tenant_id,
                user_id=existing.user_id,
                name=name,
                exclude_id=existing.id,
            ):
                raise ConflictError(f"A provider named '{name}' already exists.")

        if "provider_type" in update_dict:
            ensure_wired_provider_type(update_dict["provider_type"])

        if "api_base" in update_dict:
            allow_local = update_dict.get("is_local")
            if allow_local is None:
                allow_local = await self.db.scalar(
                    select(AIProviderModel.is_local).where(AIProviderModel.id == provider_id)
                )
            guard_api_base(update_dict["api_base"] or "", allow_private=bool(allow_local))

        if "api_key" in update_dict:
            incoming = update_dict["api_key"]
            if looks_masked(incoming):
                # UI re-sent the masked form — preserve the existing key.
                update_dict.pop("api_key")
            elif incoming is None or incoming == "":
                # Explicit clear — pass through to the UPDATE as NULL.
                update_dict["api_key"] = None
            else:
                update_dict["api_key"] = encrypt_secret(incoming)

        if not update_dict:
            return await self.get_provider(provider_id)

        before = await self.get_provider(provider_id)
        before_snapshot = _provider_snapshot(before)
        before_tenant = before.tenant_id if before else None
        await self.db.execute(
            update(AIProviderModel).where(AIProviderModel.id == provider_id).values(**update_dict)
        )
        after = await self.get_provider(provider_id)
        await self._audit(
            "ai.provider.update",
            "ai_provider",
            provider_id,
            tenant_id=after.tenant_id if after else before_tenant,
            old_value=before_snapshot,  # gate-allow: *, audit diff
            new_value=_provider_snapshot(after),
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ConflictError("A provider with that name already exists.") from exc
        return await self.get_provider(provider_id)

    async def delete_provider(self, provider_id: UUID) -> bool:
        """Delete a provider"""
        before = await self.get_provider(provider_id)
        before_snapshot = _provider_snapshot(before)
        before_tenant = before.tenant_id if before else None
        await self.db.execute(delete(AIProviderModel).where(AIProviderModel.id == provider_id))
        await self._audit(
            "ai.provider.delete",
            "ai_provider",
            provider_id,
            tenant_id=before_tenant,
            old_value=before_snapshot,  # gate-allow: *, audit diff
        )
        await self.db.commit()
        return True

    async def fetch_external_models(self, provider_id: UUID) -> list[dict[str, Any]]:
        """Fetch available models from the provider's external API"""
        provider = await self.get_provider(provider_id)
        if not provider:
            raise ValueError("Provider not found")

        if provider.provider_type == "openai":
            import httpx

            url = f"{provider.api_base.rstrip('/')}/models"
            guard_api_base(url, allow_private=provider.is_local)
            headers = {"Authorization": f"Bearer {provider.get_api_key_plaintext()}"}

            async with httpx.AsyncClient() as client:
                try:
                    response = await client.get(url, headers=headers, timeout=10.0)
                    response.raise_for_status()
                    data = response.json()

                    # OpenAI returns a list of model objects in the 'data' field
                    models = []
                    for model in data.get("data", []):
                        models.append(
                            {
                                "id": model.get("id"),
                                "name": model.get("id"),
                                "created": model.get("created"),
                                "owned_by": model.get("owned_by"),
                            }
                        )

                    # Sort models by name
                    models.sort(key=lambda x: x["name"])
                    return models
                except Exception as e:
                    logger.error(f"Failed to fetch models from {url}: {e}")
                    raise RuntimeError(f"Failed to fetch external models: {e!s}")

        return []

    # Models
    async def get_model(self, model_id: UUID) -> AIModel | None:
        """Get a specific model by ID"""
        result = await self.db.execute(select(AIModel).where(AIModel.id == model_id))
        return result.scalars().first()

    async def get_models(
        self, provider_id: UUID | None = None, is_active: bool | None = None
    ) -> list[AIModel]:
        """Get models for a provider"""
        query = select(AIModel)
        if provider_id:
            query = query.where(AIModel.provider_id == provider_id)
        if is_active is not None:
            query = query.where(AIModel.is_active == is_active)

        query = query.order_by(AIModel.name)
        result = await self.db.execute(query)
        return result.scalars().all()

    async def create_model(self, model_data: AIModelCreate) -> AIModel:
        """Create a new model under a wired provider."""
        from app.core.errors import NotFoundError

        provider = await self.get_provider(model_data.provider_id)
        if provider is None:
            raise NotFoundError("Provider not found")
        ensure_wired_provider_type(provider.provider_type)

        payload = model_data.model_dump()
        name = str(payload.get("name") or "").strip()
        model_name = str(payload.get("model_name") or "").strip()
        if not name or not model_name:
            raise ValidationError("Model name and model id are required")
        payload["name"] = name
        payload["model_name"] = model_name
        conflict = await _model_name_conflict(
            self.db,
            provider_id=provider.id,
            name=name,
            model_name=model_name,
        )
        if conflict is not None:
            raise conflict

        model = AIModel(**payload)
        self.db.add(model)
        try:
            await self.db.flush()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ConflictError(
                f"A model with id '{model_name}' already exists on this provider."
            ) from exc
        await self._audit(
            "ai.model.create",
            "ai_model",
            model.id,
            tenant_id=provider.tenant_id,
            new_value=_model_snapshot(model),
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ConflictError(
                f"A model with id '{model_name}' already exists on this provider."
            ) from exc
        await self.db.refresh(model)
        return model

    async def update_model(self, model_id: UUID, model_data: AIModelUpdate) -> AIModel | None:
        """Update a model (refused when its provider type is unwired)."""
        update_dict = model_data.model_dump(exclude_unset=True)
        if not update_dict:
            return await self.get_model(model_id)

        before = await self.get_model(model_id)
        provider = None
        if before is not None:
            provider = await self.get_provider(before.provider_id)
            if provider is not None:
                ensure_wired_provider_type(provider.provider_type)
            for key in ("name", "model_name"):
                if key in update_dict and update_dict[key] is not None:
                    value = str(update_dict[key]).strip()
                    if not value:
                        raise ValidationError("Model name and model id are required")
                    update_dict[key] = value
            candidate_name = update_dict.get("name")
            candidate_model_name = update_dict.get("model_name")
            if candidate_name is not None or candidate_model_name is not None:
                conflict = await _model_name_conflict(
                    self.db,
                    provider_id=before.provider_id,
                    name=candidate_name,
                    model_name=candidate_model_name,
                    exclude_id=before.id,
                )
                if conflict is not None:
                    raise conflict

        before_snapshot = _model_snapshot(before)
        await self.db.execute(update(AIModel).where(AIModel.id == model_id).values(**update_dict))
        after = await self.get_model(model_id)
        await self._audit(
            "ai.model.update",
            "ai_model",
            model_id,
            tenant_id=provider.tenant_id if provider else None,
            old_value=before_snapshot,  # gate-allow: *, audit diff
            new_value=_model_snapshot(after),
        )
        try:
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ConflictError("A model with that name already exists on this provider.") from exc
        return await self.get_model(model_id)

    async def delete_model(self, model_id: UUID) -> bool:
        """Delete a model"""
        before = await self.get_model(model_id)
        provider = await self.get_provider(before.provider_id) if before else None
        before_snapshot = _model_snapshot(before)
        await self.db.execute(delete(AIModel).where(AIModel.id == model_id))
        await self._audit(
            "ai.model.delete",
            "ai_model",
            model_id,
            tenant_id=provider.tenant_id if provider else None,
            old_value=before_snapshot,  # gate-allow: *, audit diff
        )
        await self.db.commit()
        return True

    # Task Assignments
    async def get_task_assignment(self, assignment_id: UUID) -> AITaskAssignment | None:
        """Get a specific task assignment"""
        result = await self.db.execute(
            select(AITaskAssignment)
            .where(AITaskAssignment.id == assignment_id)
            .options(selectinload(AITaskAssignment.task_def))
        )
        return result.scalars().first()

    async def get_task_assignments(
        self,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
        task_type: str | None = None,
        is_active: bool | None = True,
        scope: AIScope | None = None,
    ) -> list[AITaskAssignment]:
        """Get task assignments with optional filtering.

        ``is_active`` is a *derived* filter ("active" = ``revoked_at IS NULL``,
        the same definition the DB unique index uses); it is never a stored
        column.
        """
        query = select(AITaskAssignment).options(selectinload(AITaskAssignment.task_def))

        if scope:
            query = query.where(AITaskAssignment.scope == scope)
            if scope == AIScope.TENANT and tenant_id:
                query = query.where(AITaskAssignment.tenant_id == tenant_id)
            elif scope == AIScope.USER and user_id:
                query = query.where(AITaskAssignment.user_id == user_id)
        else:
            conditions = [AITaskAssignment.scope == AIScope.SYSTEM]
            if tenant_id:
                conditions.append(
                    (AITaskAssignment.scope == AIScope.TENANT)
                    & (AITaskAssignment.tenant_id == tenant_id)
                )
            if user_id:
                conditions.append(
                    (AITaskAssignment.scope == AIScope.USER) & (AITaskAssignment.user_id == user_id)
                )
            query = query.where(or_(*conditions))

        if task_type:
            definition = get_task_def(task_type)
            if definition is None:
                return []
            query = query.where(AITaskAssignment.task_type_id == task_def_id(definition.id))
        if is_active is not None:
            query = query.where(
                AITaskAssignment.revoked_at.is_(None)
                if is_active
                else AITaskAssignment.revoked_at.is_not(None)
            )

        query = query.order_by(AITaskAssignment.created_at, AITaskAssignment.id)
        result = await self.db.execute(query)
        return [row for row in result.scalars().unique().all() if _assignment_allowed(row)]

    async def create_task_assignment(
        self, assignment_data: AITaskAssignmentCreate
    ) -> AITaskAssignment:
        """Create a new active task assignment (the DB enforces single-slot)."""
        definition = get_task_def(assignment_data.task_type)
        if definition is None:
            raise ValueError(f"unknown task type '{assignment_data.task_type}'")
        validate_task_scope_allowed(definition.id, assignment_data.scope)
        await validate_assignment_references(
            self.db,
            scope=assignment_data.scope,
            tenant_id=assignment_data.tenant_id,
            user_id=assignment_data.user_id,
            provider_id=assignment_data.provider_id,
            model_id=assignment_data.model_id,
            fallback_provider_id=assignment_data.fallback_provider_id,
            fallback_model_id=assignment_data.fallback_model_id,
        )
        await ensure_task_def(self.db, definition.id)
        payload = assignment_data.model_dump()
        payload.pop("task_type", None)
        assignment = AITaskAssignment(
            **payload,
            task_type_id=task_def_id(definition.id),
            revoked_at=None,
        )
        self.db.add(assignment)
        await self.db.flush()
        await self._audit(
            "ai.task.update",
            "ai_task_assignment",
            assignment.id,
            tenant_id=assignment.tenant_id,
            new_value=_assignment_snapshot(assignment),
        )
        await self.db.commit()
        await self.db.refresh(assignment)
        return assignment

    async def update_task_assignment(
        self, assignment_id: UUID, assignment_data: AITaskAssignmentUpdate
    ) -> AITaskAssignment | None:
        """Update a task assignment's binding (task identity is immutable)."""
        update_dict = assignment_data.model_dump(exclude_unset=True)
        if not update_dict:
            return await self.get_task_assignment(assignment_id)

        before = await self.get_task_assignment(assignment_id)
        if before is not None and before.task_type:
            validate_task_scope_allowed(before.task_type, before.scope)
        reference_fields = {"provider_id", "model_id", "fallback_provider_id", "fallback_model_id"}
        if before is not None and reference_fields.intersection(update_dict):
            effective = {
                field: (update_dict[field] if field in update_dict else getattr(before, field))
                for field in reference_fields
            }
            await validate_assignment_references(
                self.db,
                scope=before.scope,
                tenant_id=before.tenant_id,
                user_id=before.user_id,
                provider_id=effective["provider_id"],
                model_id=effective["model_id"],
                fallback_provider_id=effective["fallback_provider_id"],
                fallback_model_id=effective["fallback_model_id"],
            )
        before_snapshot = _assignment_snapshot(before)
        await self.db.execute(
            update(AITaskAssignment)
            .where(AITaskAssignment.id == assignment_id)
            .values(**update_dict)
        )
        after = await self.get_task_assignment(assignment_id)
        await self._audit(
            "ai.task.update",
            "ai_task_assignment",
            assignment_id,
            tenant_id=after.tenant_id if after else None,
            old_value=before_snapshot,  # gate-allow: *, audit diff
            new_value=_assignment_snapshot(after),
        )
        await self.db.commit()
        return await self.get_task_assignment(assignment_id)

    async def revoke_task_assignment(self, assignment_id: UUID) -> bool:
        """Revoke an assignment — rows are revoked, never deleted."""
        before = await self.get_task_assignment(assignment_id)
        before_snapshot = _assignment_snapshot(before)
        before_tenant = before.tenant_id if before else None
        await self.db.execute(
            update(AITaskAssignment)
            .where(AITaskAssignment.id == assignment_id, AITaskAssignment.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        await self._audit(
            "ai.task.revoke",
            "ai_task_assignment",
            assignment_id,
            tenant_id=before_tenant,
            old_value=before_snapshot,  # gate-allow: *, audit diff
        )
        await self.db.commit()
        return True

    async def get_active_assignment_for_task(
        self,
        task_type: str,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> AITaskAssignment | None:
        """The winning assignment row for a task (see providers.resolution).

        Precedence (specialist primary → specialist fallback → capability
        default) exists once, in ``app.ai.providers.resolution.resolve_task``;
        this accessor only returns the row for API/read consumers.
        """
        resolved = await resolve_task(self.db, str(task_type), tenant_id, user_id)
        return resolved.assignment if resolved is not None else None

    async def get_config_summary(
        self,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
        scope: AIScope | None = None,
    ) -> AIConfigSummary:
        """Get a complete summary of AI configuration for the UI"""
        providers = await self.get_providers(tenant_id=tenant_id, user_id=user_id, scope=scope)

        # Load models for all visible providers
        provider_ids = {p.id for p in providers}
        models_res = await self.db.execute(
            select(AIModel).where(
                AIModel.provider_id.in_(list(provider_ids)) if provider_ids else text("FALSE")
            )
        )
        visible_models = models_res.scalars().all()

        # At USER scope surface inherited (tenant/system) providers read-only so
        # the UI can show what is effectively configured instead of claiming
        # none exist (UX-SET-06).
        inherited_providers: list[AIProviderModel] = []
        inherited_models: list[AIModel] = []
        if scope == AIScope.USER:
            inherited_providers = [
                p
                for p in await self.get_providers(tenant_id=tenant_id, user_id=user_id, scope=None)
                if p.scope != AIScope.USER
            ]
            inherited_ids = {p.id for p in inherited_providers}
            if inherited_ids:
                inherited_res = await self.db.execute(
                    select(AIModel).where(AIModel.provider_id.in_(list(inherited_ids)))
                )
                inherited_models = list(inherited_res.scalars().all())

        assignments = await self.get_task_assignments(
            tenant_id=tenant_id, user_id=user_id, scope=scope
        )

        # Resolve every registry task. The task list is the one registry —
        # there is no per-task field list to drift (plan 4 W1; this is the
        # structure that used to hide define_anatomy_graph).
        task_assignments: dict[str, TaskTypeAssignment] = {}

        for task_type in TaskType.all_values():
            definition = get_task_def(task_type)
            if definition is None:
                continue
            if scope is not None and not task_scope_allows(definition, scope):
                continue
            assignment = await self.get_active_assignment_for_task(task_type, tenant_id, user_id)
            if assignment:
                provider = (
                    await self.get_provider(assignment.provider_id)
                    if assignment.provider_id
                    else None
                )
                model = await self.get_model(assignment.model_id) if assignment.model_id else None
                task_assignments[task_type] = TaskTypeAssignment(
                    task_type=task_type,
                    scope_policy=definition.scope_policy,
                    provider=AIProviderResponse.model_validate(provider) if provider else None,
                    model=AIModelResponse.model_validate(model) if model else None,
                    assignment_id=assignment.id,
                )

        # Define abstract workflows for the frontend (composition table lives
        # in app.ai.providers.workflows so it can be unit-tested standalone).
        workflows = build_workflows(task_assignments)

        # Get max iterations
        max_iterations = settings.AI_AGENT_MAX_ITERATIONS

        # Check system DB setting first if looking at system scope or if no tenant specified
        system_db_max = await SystemSetting.get_value(self.db, "ai_agent_max_iterations")
        if system_db_max is not None:
            max_iterations = int(system_db_max)

        if tenant_id:
            tenant_res = await self.db.execute(
                select(TenantModel.settings).where(TenantModel.id == tenant_id)
            )
            tenant_settings = tenant_res.scalar_one_or_none()
            if tenant_settings and "ai_agent_max_iterations" in tenant_settings:
                max_iterations = int(tenant_settings["ai_agent_max_iterations"])

        return AIConfigSummary(
            providers=[AIProviderResponse.model_validate(p) for p in providers],
            models=[AIModelResponse.model_validate(m) for m in visible_models],
            inherited_providers=[AIProviderResponse.model_validate(p) for p in inherited_providers],
            inherited_models=[AIModelResponse.model_validate(m) for m in inherited_models],
            task_assignments=[AITaskAssignmentResponse.model_validate(a) for a in assignments],
            tasks=task_assignments,
            workflows=workflows,
            ai_agent_max_iterations=max_iterations,
        )

    async def update_ai_settings(
        self,
        config_data: Any,  # AIConfigUpdate
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
        current_user_id: UUID | None = None,
    ) -> bool:
        """Update AI-specific settings for a tenant or user"""
        if not tenant_id and not user_id:
            # Update System-wide settings
            if config_data.ai_agent_max_iterations is not None:
                await self._audit(
                    "ai.budget.update",
                    "ai_settings",
                    tenant_id=None,
                    new_value={
                        "ai_agent_max_iterations": config_data.ai_agent_max_iterations,
                        "scope": "system",
                    },
                )
                # ``set_value`` commits this session, so the required audit row
                # lands in the same transaction as the setting (plan 88b task 5).
                await SystemSetting.set_value(
                    self.db,
                    "ai_agent_max_iterations",
                    config_data.ai_agent_max_iterations,
                    user_id=current_user_id,
                )
            return True

        if tenant_id:
            result = await self.db.execute(select(TenantModel).where(TenantModel.id == tenant_id))
            tenant = result.scalars().first()
            if not tenant:
                return False

            if tenant.settings is None:
                tenant.settings = {}

            # Merge settings
            if config_data.ai_agent_max_iterations is not None:
                tenant.settings["ai_agent_max_iterations"] = config_data.ai_agent_max_iterations

            # Flag for SQLAlchemy to detect change in JSONB
            from sqlalchemy.orm.attributes import flag_modified

            flag_modified(tenant, "settings")

            await self._audit(
                "ai.budget.update",
                "ai_settings",
                tenant_id=tenant_id,
                new_value={
                    "ai_agent_max_iterations": config_data.ai_agent_max_iterations,
                    "scope": "tenant",
                },
            )
            await self.db.commit()
            return True

        return False

    async def _resolve_config(
        self,
        task_type: str,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> tuple[AIProviderModel | None, AIModel | None]:
        """Resolve the active provider and model for a task type"""
        assignment = await self.get_active_assignment_for_task(task_type, tenant_id, user_id)

        provider = None
        model = None

        if assignment:
            if assignment.provider_id:
                provider = await self.get_provider(assignment.provider_id)
            if assignment.model_id:
                model = await self.get_model(assignment.model_id)

        return provider, model

    async def get_llm(
        self,
        task_type: str,
        tenant_id: UUID | None = None,
        user_id: UUID | None = None,
        *,
        patient_id: UUID | None = None,
        trace_id: str | None = None,
    ) -> BaseChatModel:
        """Get an initialized LangChain chat model for a specific task.

        Resolution goes through the ONE precedence implementation
        (``app.ai.providers.resolution.resolve_task``); the returned model
        carries the per-call audit handler (one ``ai_call_logs`` row per model
        call).
        """
        if TaskType.is_decision(task_type) or TaskType.is_decision_default(task_type):
            raise ValueError(
                f"task '{task_type}' is a decision slot — it resolves through "
                "the decide funnel, never an LLM builder (D4/D13)"
            )

        task_definition = get_task_def(str(task_type))
        phi_task = task_definition is not None and task_definition.phi_class == TaskPhiClass.PHI

        def accept_phi_provider(candidate) -> str | None:
            if not candidate.assignment.phi_allowed:
                return (
                    f"The '{candidate.task_id}' assignment is not opted in for "
                    "PHI-class prompts (phi_allowed)."
                )
            return None

        resolved = await resolve_task(
            self.db,
            str(task_type),
            tenant_id,
            user_id,
            accept=accept_phi_provider if phi_task else None,
        )

        if phi_task and resolved is None:
            raise PHIProviderNotAllowedError(
                f"AI task '{task_type}' may carry PHI and no assigned provider is "
                "approved for it. Opt in explicitly with phi_allowed on the task "
                "assignment (D17)."
            )

        provider = resolved.provider if resolved is not None else None
        model = resolved.model if resolved is not None else None

        if resolved is not None:
            logger.info(
                "AI Resolution [%s]: %s hop -> %s. Provider: %s, Model: %s",
                task_type,
                resolved.hop.value,
                resolved.task_id,
                provider.name if provider else "None",
                model.model_name if model else "Default",
            )

            if provider:
                if provider.provider_type == ProviderType.DECISION.value:
                    # D13: routing a decision-only provider at chat is a
                    # config error the resolver rejects — never fall through
                    # to the OpenAI-compatible builder.
                    raise ValueError(
                        f"provider '{provider.name}' is decision-only — assign a "
                        "chat-capable provider for this task"
                    )
                # Resolve the LLM builder for this provider_type via the registry.
                # Unknown/unwired provider types fall back to the OpenAI-compatible
                # builder (with a logged warning) instead of 500ing.
                builder = get_llm_builder(provider.provider_type)
                return attach_call_audit(
                    builder(
                        api_key=provider.get_api_key_plaintext(),
                        base_url=provider.api_base or "https://api.openai.com/v1",
                        model_name=model.model_name if model else "gpt-4o-mini",
                        temperature=model.temperature if model else None,
                        max_tokens=model.max_tokens if model else 65536,
                        reasoning_effort=_model_reasoning_effort(model),
                        chat_transport=model.chat_transport if model else None,
                    ),
                    context_for_task(
                        str(task_type),
                        provider=provider,
                        model=model,
                        tenant_id=tenant_id,
                        user_id=user_id,
                        patient_id=patient_id,
                        trace_id=trace_id,
                    ),
                )

        # Fallback to environment variables
        logger.warning(
            f"AI Resolution [{task_type}]: No DB assignment found. Falling back to ENV settings. "
            f"Model: {settings.OPENAI_MODEL or 'gpt-4o-mini'}"
        )
        return attach_call_audit(
            chat_models.build_openai(
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_API_BASE or "https://api.openai.com/v1",
                model_name=settings.OPENAI_MODEL or "gpt-4o-mini",
                # Unset: the provider default applies (ADR-0038 addendum).
                temperature=None,
                max_tokens=settings.OPENAI_MAX_TOKENS or 4096,
                chat_transport=None,
            ),
            context_for_task(
                str(task_type),
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                trace_id=trace_id,
            ),
        )

    async def get_ocr_processor(self, tenant_id: UUID | None = None, user_id: UUID | None = None):
        """Get a configured OCR processor for the tenant/user"""
        from app.ai.processors.ocr import get_ocr_processor

        resolved = await resolve_task(self.db, TaskType.OCR.value, tenant_id, user_id)
        provider = resolved.provider if resolved is not None else None
        model = resolved.model if resolved is not None else None

        if resolved is not None:
            logger.info(
                "AI Resolution [ocr]: %s hop -> %s. Provider: %s, Model: %s",
                resolved.hop.value,
                resolved.task_id,
                provider.name if provider else "None",
                model.model_name if model else "Default",
            )

            if provider:
                llm = None
                # OCR is LLM-backed only when the provider is OpenAI-compatible
                # today (vision models). Tesseract/etc. skip the LLM entirely.
                if provider.provider_type == ProviderType.OPENAI.value:
                    llm = attach_call_audit(
                        chat_models.build_openai(
                            api_key=provider.get_api_key_plaintext(),
                            base_url=provider.api_base or "https://api.openai.com/v1",
                            model_name=model.model_name if model else "gpt-4o",
                            temperature=model.temperature if model else None,
                            max_tokens=model.max_tokens if model else 65536,
                            reasoning_effort=_model_reasoning_effort(model),
                            chat_transport=model.chat_transport if model else None,
                        ),
                        context_for_task(
                            TaskType.OCR.value,
                            provider=provider,
                            model=model,
                            tenant_id=tenant_id,
                            user_id=user_id,
                        ),
                    )

                return get_ocr_processor(
                    provider=provider.provider_type,
                    api_key=provider.get_api_key_plaintext(),
                    api_base=provider.api_base,
                    model=model.model_name if model else "gpt-4o",
                    max_tokens=model.max_tokens if model else 65536,
                    temperature=model.temperature if model else None,
                    llm=llm,
                )

        # Fallback to settings
        logger.warning(
            f"AI Resolution [ocr]: No DB assignment found. Falling back to ENV settings. Provider: {settings.OCR_PROVIDER}"
        )
        return get_ocr_processor(
            provider=settings.OCR_PROVIDER,
            api_key=settings.OPENAI_API_KEY
            if ProviderType.OPENAI.value == settings.OCR_PROVIDER
            else None,
        )

    async def get_nlp_extractor(self, tenant_id: UUID | None = None, user_id: UUID | None = None):
        """Get a configured NLP extractor for the tenant/user"""
        from app.ai.processors.nlp import get_nlp_extractor

        resolved = await resolve_task(self.db, TaskType.NLP.value, tenant_id, user_id)
        provider = resolved.provider if resolved is not None else None
        model = resolved.model if resolved is not None else None

        if resolved is not None:
            logger.info(
                "AI Resolution [nlp]: %s hop -> %s. Provider: %s, Model: %s",
                resolved.hop.value,
                resolved.task_id,
                provider.name if provider else "None",
                model.model_name if model else "Default",
            )

            if provider:
                llm = None
                # NLP structured extraction is LLM-backed only for OpenAI-
                # compatible providers today; spaCy is the rule-based fallback.
                if provider.provider_type == ProviderType.OPENAI.value:
                    llm = attach_call_audit(
                        chat_models.build_openai(
                            api_key=provider.get_api_key_plaintext(),
                            base_url=provider.api_base or "https://api.openai.com/v1",
                            model_name=model.model_name if model else "gpt-4o-mini",
                            temperature=model.temperature if model else None,
                            max_tokens=model.max_tokens if model else 65536,
                            reasoning_effort=_model_reasoning_effort(model),
                            chat_transport=model.chat_transport if model else None,
                        ),
                        context_for_task(
                            TaskType.NLP.value,
                            provider=provider,
                            model=model,
                            tenant_id=tenant_id,
                            user_id=user_id,
                        ),
                    )

                return get_nlp_extractor(
                    provider=provider.provider_type,
                    api_key=provider.get_api_key_plaintext(),
                    api_base=provider.api_base,
                    model=model.model_name if model else "gpt-4o-mini",
                    temperature=model.temperature if model else None,
                    llm=llm,
                )

        # Fallback to defaults
        if settings.OPENAI_API_KEY:
            logger.warning(
                "AI Resolution [nlp]: No DB assignment found, but OPENAI_API_KEY is present in environment. Falling back to OpenAI extractor."
            )
            return get_nlp_extractor(
                provider=ProviderType.OPENAI.value,
                api_key=settings.OPENAI_API_KEY,
                api_base=settings.OPENAI_API_BASE or "https://api.openai.com/v1",
                model=settings.OPENAI_MODEL or "gpt-4o-mini",
                temperature=None,
            )

        logger.warning(
            "AI Resolution [nlp]: No DB assignment found and no API keys in environment. Falling back to standard SPACY extractor."
        )
        return get_nlp_extractor(provider=ProviderType.SPACY.value)

    async def get_stt_target(self, tenant_id: UUID | None = None, user_id: UUID | None = None):
        """Resolve the speech-to-text target (provider + model) for the
        ``transcription`` task.

        Returns an :class:`app.ai.assistance.stt.STTTarget` describing the
        api_key / api_base / model_name to call. Validates the resolved model
        advertises the ``stt`` capability (rejects a misconfigured
        chat-only assignment early). Falls back to the ``OPENAI_*`` env STT
        model when no DB assignment exists.
        """
        from app.ai.assistance.stt import STTTarget, _resolve_stt_target

        resolved = await resolve_task(self.db, TaskType.TRANSCRIPTION.value, tenant_id, user_id)
        provider = resolved.provider if resolved is not None else None
        model = resolved.model if resolved is not None else None
        if resolved is not None and provider is not None:
            logger.info(
                "AI Resolution [transcription]: %s hop -> %s. Provider: %s, Model: %s",
                resolved.hop.value,
                resolved.task_id,
                provider.name,
                model.model_name if model else "Default",
            )
            return _resolve_stt_target(provider, model)

        # Fallback to env (OPENAI_API_KEY + OPENAI_STT_MODEL).
        logger.warning(
            "AI Resolution [transcription]: No DB assignment found. Falling back to ENV settings."
        )
        return STTTarget(
            api_key=settings.OPENAI_API_KEY,
            api_base=(settings.OPENAI_API_BASE or "https://api.openai.com/v1"),
            model_name=settings.OPENAI_STT_MODEL,
        )
