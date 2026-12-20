"""Plan 260 T4 — Health AI task-scope policy, embeddings system-only, tenant layer.

Pins the registry classification, the resolver/task-policy matrix (including
capability-default fallback and decision resolution), the ``/assist`` task
boundary, personal/tenant listing/summary gating and system-only embeddings.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.ai.assistance.service import AIAssistanceService
from app.ai.decide import (
    DecisionCapability,
    DecisionEngineDeps,
    SystemOneResolution,
    clear_decision_resolution_cache,
    resolve_decision,
)
from app.ai.personas.localize import _resolve_localize_assignment
from app.ai.providers import setup as byok_setup
from app.ai.providers.resolution import ResolutionHop, assignment_candidates, resolve_task
from app.ai.providers.service import AIProviderService
from app.ai.providers.task_defs import task_def_id
from app.ai.providers.task_registry import (
    TASK_DEFS,
    TASK_IDS,
    TASKS,
    TaskScopePolicy,
    get_task_def,
    registry_payload,
    task_scope_allows,
)
from app.core.database import AsyncSessionLocal
from app.core.encryption import encrypt_secret
from app.models.ai_provider_model import AIModel, AIProviderModel, AIScope, AITaskAssignment
from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_tenant, create_user

EXPECTED_SCOPE_POLICIES = {
    "default": TaskScopePolicy.USER_OVERRIDABLE,
    "ocr": TaskScopePolicy.USER_OVERRIDABLE,
    "nlp": TaskScopePolicy.USER_OVERRIDABLE,
    "fill_biomarker_form": TaskScopePolicy.USER_OVERRIDABLE,
    "fill_medication_form": TaskScopePolicy.USER_OVERRIDABLE,
    "magic_fill_examination": TaskScopePolicy.USER_OVERRIDABLE,
    "define_biomarker": TaskScopePolicy.USER_OVERRIDABLE,
    "define_medication": TaskScopePolicy.USER_OVERRIDABLE,
    "define_anatomy_graph": TaskScopePolicy.TENANT_OVERRIDABLE,
    "suggest_category_icon": TaskScopePolicy.SYSTEM_ONLY,
    "generate_category_icon": TaskScopePolicy.SYSTEM_ONLY,
    "persona_localize": TaskScopePolicy.USER_OVERRIDABLE,
    "chat": TaskScopePolicy.USER_OVERRIDABLE,
    "transcription": TaskScopePolicy.USER_OVERRIDABLE,
    "embed": TaskScopePolicy.SYSTEM_ONLY,
    "decision_tool_dispatch": TaskScopePolicy.USER_OVERRIDABLE,
    "decision_boolean_gate": TaskScopePolicy.USER_OVERRIDABLE,
    "decision_choice": TaskScopePolicy.USER_OVERRIDABLE,
    "decision_score": TaskScopePolicy.USER_OVERRIDABLE,
    "decision": TaskScopePolicy.USER_OVERRIDABLE,
}


class _ScopeFakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    async def set(self, key, value, ex=None):
        self.store[key] = str(value)
        return True

    async def get(self, key):
        return self.store.get(key)

    async def getdel(self, key):
        return self.store.pop(key, None)

    async def delete(self, *keys):
        return sum(1 for key in keys if self.store.pop(key, None) is not None)

    async def exists(self, *keys):
        return sum(1 for key in keys if key in self.store)

    async def incr(self, key):
        value = int(self.store.get(key, 0)) + 1
        self.store[key] = str(value)
        return value

    async def expire(self, key, ttl):
        return True

    async def scan_iter(self, pattern):
        import fnmatch

        for key in list(self.store):
            if fnmatch.fnmatch(key, pattern):
                yield key


@pytest.fixture(autouse=True)
def scope_fake_redis(monkeypatch):
    fake = _ScopeFakeRedis()
    monkeypatch.setattr("app.core.token_store.redis_client", fake)
    monkeypatch.setattr("app.core.rate_limit.redis_client", fake)
    return fake


@pytest_asyncio.fixture
async def app_ctx():
    async with AsyncSessionLocal() as session:
        await session.execute(delete(AITaskAssignment))
        await session.commit()
    tenant_id = await create_tenant("AI Task Scope Tenant")
    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    admin = await create_user(role=Role.ADMIN, tenant_id=tenant_id)
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_id)
    ctx: dict[str, Any] = {
        "tenant_id": tenant_id,
        "user": user,
        "admin": admin,
        "sysadmin": sysadmin,
        "user_id": user.id,
        "provider_ids": [],
        "assignment_ids": [],
        "user_headers": await auth_headers(user),
        "admin_headers": await auth_headers(admin, step_up=True),
        "system_headers": await auth_headers(sysadmin, step_up=True),
    }
    yield ctx
    async with AsyncSessionLocal() as session:
        if ctx["provider_ids"]:
            await session.execute(
                delete(AITaskAssignment).where(
                    AITaskAssignment.provider_id.in_(ctx["provider_ids"])
                )
            )
            await session.execute(
                delete(AIProviderModel).where(AIProviderModel.id.in_(ctx["provider_ids"]))
            )
        if ctx["assignment_ids"]:
            await session.execute(
                delete(AITaskAssignment).where(AITaskAssignment.id.in_(ctx["assignment_ids"]))
            )
        await session.commit()


async def _seed_pair(
    ctx: dict[str, Any],
    tag: str,
    *,
    scope: AIScope,
    provider_type: str = "openai",
    capabilities: tuple[str, ...] = ("text",),
    decision: bool = False,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    api_key: str | None = None,
    provider_active: bool = True,
    model_active: bool = True,
) -> tuple[AIProviderModel, AIModel]:
    owner_tenant = ctx["tenant_id"] if tenant_id is None else tenant_id
    owner_user = ctx["user_id"] if user_id is None else user_id
    async with AsyncSessionLocal() as session:
        provider = AIProviderModel(
            name=f"scope-{tag}-{uuid4().hex[:6]}",
            scope=scope,
            tenant_id=owner_tenant if scope != AIScope.SYSTEM else None,
            user_id=owner_user if scope == AIScope.USER else None,
            provider_type=provider_type,
            api_base="https://api.typesafe.ai" if decision else "https://api.openai.com/v1",
            api_key=(
                api_key
                if api_key is not None
                else (encrypt_secret("scope-key") if decision else None)
            ),
            is_active=provider_active,
            settings={},
        )
        session.add(provider)
        await session.flush()
        model = AIModel(
            provider_id=provider.id,
            name=f"scope-{tag}-model",
            model_name=f"scope-{tag}-{uuid4().hex[:6]}",
            capabilities=list(capabilities),
            decision_transport="systemone" if decision else None,
            is_active=model_active,
            settings={},
        )
        session.add(model)
        await session.commit()
        await session.refresh(provider)
        await session.refresh(model)
        ctx["provider_ids"].append(provider.id)
        return provider, model


async def _bind(
    ctx: dict[str, Any],
    provider: AIProviderModel,
    model: AIModel,
    task_id: str,
    *,
    scope: AIScope = AIScope.USER,
    phi_allowed: bool = False,
    fallback_provider_id: UUID | None = None,
    fallback_model_id: UUID | None = None,
) -> AITaskAssignment:
    async with AsyncSessionLocal() as session:
        row = AITaskAssignment(
            task_type_id=task_def_id(task_id),
            scope=scope,
            tenant_id=ctx["tenant_id"] if scope != AIScope.SYSTEM else None,
            user_id=ctx["user_id"] if scope == AIScope.USER else None,
            provider_id=provider.id if provider is not None else None,
            model_id=model.id if model is not None else None,
            fallback_provider_id=fallback_provider_id,
            fallback_model_id=fallback_model_id,
            phi_allowed=phi_allowed,
            revoked_at=None,
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
        ctx["assignment_ids"].append(row.id)
        return row


async def _seed_slot(
    ctx: dict[str, Any],
    task_id: str,
    scope: AIScope,
    tag: str,
    *,
    phi_allowed: bool = False,
) -> tuple[AIProviderModel, AIModel, AITaskAssignment]:
    definition = get_task_def(task_id)
    assert definition is not None
    provider, model = await _seed_pair(
        ctx,
        tag,
        scope=scope,
        capabilities=(definition.capability,),
        provider_type="decision" if definition.capability == "decision" else "openai",
        decision=definition.capability == "decision",
    )
    row = await _bind(ctx, provider, model, task_id, scope=scope, phi_allowed=phi_allowed)
    return provider, model, row


# ---------------------------------------------------------------------------
# registry policy
# ---------------------------------------------------------------------------


def test_every_registry_task_declares_the_expected_scope_policy() -> None:
    assert {task.id: task.scope_policy for task in TASKS} == EXPECTED_SCOPE_POLICIES
    assert set(EXPECTED_SCOPE_POLICIES) == set(TASK_IDS)
    payload = registry_payload()
    assert {row["id"]: row["scopePolicy"] for row in payload["tasks"]} == {
        task_id: policy.value for task_id, policy in EXPECTED_SCOPE_POLICIES.items()
    }


def test_scope_policy_matrix_is_closed_for_system_tenant_user() -> None:
    embed = TASK_DEFS["embed"]
    anatomy = TASK_DEFS["define_anatomy_graph"]
    chat = TASK_DEFS["chat"]
    assert [task_scope_allows(embed, scope) for scope in ("SYSTEM", "TENANT", "USER")] == [
        True,
        False,
        False,
    ]
    assert [task_scope_allows(anatomy, scope) for scope in ("SYSTEM", "TENANT", "USER")] == [
        True,
        True,
        False,
    ]
    assert [task_scope_allows(chat, scope) for scope in ("SYSTEM", "TENANT", "USER")] == [
        True,
        True,
        True,
    ]


# ---------------------------------------------------------------------------
# resolver policy matrix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_system_only_ignores_tenant_and_user_overrides(app_ctx) -> None:
    system_provider, system_model = await _seed_pair(
        app_ctx, "sys-embed", scope=AIScope.SYSTEM, capabilities=("embeddings",)
    )
    tenant_provider, tenant_model = await _seed_pair(
        app_ctx, "ten-embed", scope=AIScope.TENANT, capabilities=("embeddings",)
    )
    user_provider, user_model = await _seed_pair(
        app_ctx, "usr-embed", scope=AIScope.USER, capabilities=("embeddings",)
    )
    await _bind(app_ctx, system_provider, system_model, "embed", scope=AIScope.SYSTEM)
    await _bind(app_ctx, tenant_provider, tenant_model, "embed", scope=AIScope.TENANT)
    await _bind(app_ctx, user_provider, user_model, "embed", scope=AIScope.USER)

    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(db, "embed", app_ctx["tenant_id"], app_ctx["user_id"])
        rows = await assignment_candidates(db, "embed", app_ctx["tenant_id"], app_ctx["user_id"])
    assert resolved is not None
    assert resolved.model is not None and resolved.model.id == system_model.id
    assert [row.scope for row in rows] == [AIScope.SYSTEM]


@pytest.mark.asyncio
async def test_system_only_stray_tenant_and_user_rows_are_ignored(app_ctx) -> None:
    tenant_provider, tenant_model = await _seed_pair(
        app_ctx, "stray-ten-embed", scope=AIScope.TENANT, capabilities=("embeddings",)
    )
    user_provider, user_model = await _seed_pair(
        app_ctx, "stray-usr-embed", scope=AIScope.USER, capabilities=("embeddings",)
    )
    await _bind(app_ctx, tenant_provider, tenant_model, "embed", scope=AIScope.TENANT)
    await _bind(app_ctx, user_provider, user_model, "embed", scope=AIScope.USER)

    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(db, "embed", app_ctx["tenant_id"], app_ctx["user_id"])
        rows = await assignment_candidates(db, "embed", app_ctx["tenant_id"], app_ctx["user_id"])
    assert resolved is None
    assert rows == []


@pytest.mark.asyncio
async def test_system_only_capability_default_fallback_ignores_user_and_tenant(
    app_ctx,
) -> None:
    user_provider, user_model = await _seed_pair(app_ctx, "default-user", scope=AIScope.USER)
    await _bind(app_ctx, user_provider, user_model, "default", scope=AIScope.USER)

    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "suggest_category_icon", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is None

    tenant_provider, tenant_model = await _seed_pair(
        app_ctx, "default-tenant", scope=AIScope.TENANT
    )
    await _bind(app_ctx, tenant_provider, tenant_model, "default", scope=AIScope.TENANT)
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "suggest_category_icon", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is None

    system_provider, system_model = await _seed_pair(
        app_ctx, "default-system", scope=AIScope.SYSTEM
    )
    await _bind(app_ctx, system_provider, system_model, "default", scope=AIScope.SYSTEM)
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "suggest_category_icon", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is not None
    assert resolved.hop is ResolutionHop.DEFAULT
    assert resolved.task_id == "default"
    assert resolved.requested_task_id == "suggest_category_icon"
    assert resolved.model is not None and resolved.model.id == system_model.id


@pytest.mark.asyncio
async def test_tenant_overridable_prefers_tenant_and_ignores_user(app_ctx) -> None:
    system_provider, system_model = await _seed_pair(app_ctx, "anat-sys", scope=AIScope.SYSTEM)
    tenant_provider, tenant_model = await _seed_pair(app_ctx, "anat-ten", scope=AIScope.TENANT)
    user_provider, user_model = await _seed_pair(app_ctx, "anat-usr", scope=AIScope.USER)
    await _bind(
        app_ctx, system_provider, system_model, "define_anatomy_graph", scope=AIScope.SYSTEM
    )
    await _bind(
        app_ctx, tenant_provider, tenant_model, "define_anatomy_graph", scope=AIScope.TENANT
    )
    await _bind(app_ctx, user_provider, user_model, "define_anatomy_graph", scope=AIScope.USER)

    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "define_anatomy_graph", app_ctx["tenant_id"], app_ctx["user_id"]
        )
        rows = await assignment_candidates(
            db, "define_anatomy_graph", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is not None
    assert resolved.model is not None and resolved.model.id == tenant_model.id
    assert [row.scope for row in rows] == [AIScope.TENANT, AIScope.SYSTEM]


@pytest.mark.asyncio
async def test_tenant_overridable_ignores_a_stray_user_row(app_ctx) -> None:
    user_provider, user_model = await _seed_pair(app_ctx, "only-user-anat", scope=AIScope.USER)
    await _bind(app_ctx, user_provider, user_model, "define_anatomy_graph", scope=AIScope.USER)

    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "define_anatomy_graph", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is None


@pytest.mark.asyncio
async def test_tenant_overridable_capability_default_ignores_user_fallback(app_ctx) -> None:
    user_provider, user_model = await _seed_pair(app_ctx, "anat-default-user", scope=AIScope.USER)
    await _bind(app_ctx, user_provider, user_model, "default", scope=AIScope.USER)
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "define_anatomy_graph", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is None

    tenant_provider, tenant_model = await _seed_pair(
        app_ctx, "anat-default-tenant", scope=AIScope.TENANT
    )
    await _bind(app_ctx, tenant_provider, tenant_model, "default", scope=AIScope.TENANT)
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db, "define_anatomy_graph", app_ctx["tenant_id"], app_ctx["user_id"]
        )
    assert resolved is not None
    assert resolved.hop is ResolutionHop.DEFAULT
    assert resolved.task_id == "default"
    assert resolved.model is not None and resolved.model.id == tenant_model.id


@pytest.mark.asyncio
async def test_user_overridable_keeps_user_then_tenant_then_system(app_ctx) -> None:
    system_provider, system_model = await _seed_pair(app_ctx, "chat-sys", scope=AIScope.SYSTEM)
    tenant_provider, tenant_model = await _seed_pair(app_ctx, "chat-ten", scope=AIScope.TENANT)
    user_provider, user_model = await _seed_pair(app_ctx, "chat-usr", scope=AIScope.USER)
    await _bind(app_ctx, system_provider, system_model, "chat", scope=AIScope.SYSTEM)
    await _bind(app_ctx, tenant_provider, tenant_model, "chat", scope=AIScope.TENANT)

    async with AsyncSessionLocal() as db:
        tenant_resolved = await resolve_task(db, "chat", app_ctx["tenant_id"], app_ctx["user_id"])
        rows = await assignment_candidates(db, "chat", app_ctx["tenant_id"], app_ctx["user_id"])
    assert tenant_resolved is not None
    assert tenant_resolved.model is not None
    assert tenant_resolved.model.id == tenant_model.id
    assert [row.scope for row in rows] == [AIScope.TENANT, AIScope.SYSTEM]

    await _bind(app_ctx, user_provider, user_model, "chat", scope=AIScope.USER)
    async with AsyncSessionLocal() as db:
        user_resolved = await resolve_task(db, "chat", app_ctx["tenant_id"], app_ctx["user_id"])
    assert user_resolved is not None
    assert user_resolved.model is not None
    assert user_resolved.model.id == user_model.id


@pytest.mark.asyncio
async def test_background_nlp_caller_without_user_preserves_tenant_layer(app_ctx) -> None:
    system_provider, system_model = await _seed_pair(app_ctx, "nlp-sys", scope=AIScope.SYSTEM)
    tenant_provider, tenant_model = await _seed_pair(app_ctx, "nlp-ten", scope=AIScope.TENANT)
    user_provider, user_model = await _seed_pair(app_ctx, "nlp-usr", scope=AIScope.USER)
    await _bind(app_ctx, system_provider, system_model, "nlp", scope=AIScope.SYSTEM)
    await _bind(app_ctx, tenant_provider, tenant_model, "nlp", scope=AIScope.TENANT)
    await _bind(app_ctx, user_provider, user_model, "nlp", scope=AIScope.USER)

    async with AsyncSessionLocal() as db:
        background = await resolve_task(db, "nlp", app_ctx["tenant_id"], None)
        interactive = await resolve_task(db, "nlp", app_ctx["tenant_id"], app_ctx["user_id"])
    assert background is not None
    assert background.model is not None and background.model.id == tenant_model.id
    assert interactive is not None
    assert interactive.model is not None and interactive.model.id == user_model.id


@pytest.mark.asyncio
async def test_decision_resolution_applies_task_scope_policy(
    app_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    system_provider, system_model = await _seed_pair(
        app_ctx,
        "dec-sys",
        scope=AIScope.SYSTEM,
        capabilities=("decision",),
        provider_type="decision",
        decision=True,
    )
    user_provider, user_model = await _seed_pair(
        app_ctx,
        "dec-usr",
        scope=AIScope.USER,
        capabilities=("decision",),
        provider_type="decision",
        decision=True,
    )
    await _bind(
        app_ctx, system_provider, system_model, "decision_tool_dispatch", scope=AIScope.SYSTEM
    )
    await _bind(app_ctx, user_provider, user_model, "decision_tool_dispatch", scope=AIScope.USER)

    clear_decision_resolution_cache()
    original = TASK_DEFS["decision_tool_dispatch"]
    monkeypatch.setitem(
        TASK_DEFS,
        "decision_tool_dispatch",
        replace(original, scope_policy=TaskScopePolicy.SYSTEM_ONLY),
    )
    try:
        async with AsyncSessionLocal() as db:
            resolution = await resolve_decision(
                DecisionCapability.TOOL_DISPATCH,
                db,
                DecisionEngineDeps(
                    db=db, tenant_id=app_ctx["tenant_id"], user_id=app_ctx["user_id"]
                ),
            )
    finally:
        clear_decision_resolution_cache()
    assert isinstance(resolution, SystemOneResolution)
    assert resolution.model.id == system_model.id


# ---------------------------------------------------------------------------
# /assist task boundary
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_assist_rejects_unknown_and_non_dispatchable_task_types(
    async_client: AsyncClient, app_ctx
) -> None:
    for task_type in ("not_a_task", "embed", "nlp"):
        response = await async_client.post(
            "/api/v1/chat/assist",
            headers=app_ctx["user_headers"],
            json={"task_type": task_type, "user_input": "hi"},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "unsupported_task_type"


@pytest.mark.asyncio
async def test_assist_runs_system_only_task_with_no_account_override(
    async_client: AsyncClient, app_ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, Any, Any]] = []

    async def fake_get_llm(self, task_type, tenant_id=None, user_id=None, **kwargs):
        calls.append((task_type, tenant_id, user_id))
        return object()

    async def fake_suggest(llm, user_input, context):
        return {"suggested_icons": ["Activity"], "success": True}

    monkeypatch.setattr(AIProviderService, "get_llm", fake_get_llm)
    monkeypatch.setattr("app.ai.assistance.service.suggest_category_icon", fake_suggest)

    response = await async_client.post(
        "/api/v1/chat/assist",
        headers=app_ctx["user_headers"],
        json={"task_type": "suggest_category_icon", "user_input": "Hematology"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["suggested_icons"] == ["Activity"]
    assert calls == [("suggest_category_icon", None, None)]


@pytest.mark.asyncio
async def test_service_assist_rejects_unknown_task_without_llm_call(monkeypatch) -> None:
    called = False

    async def fake_get_llm(*args, **kwargs):  # pragma: no cover - must not run
        nonlocal called
        called = True
        raise AssertionError("gateway must not run for an unsupported task")

    monkeypatch.setattr(AIProviderService, "get_llm", fake_get_llm)
    async with AsyncSessionLocal() as db:
        with pytest.raises(ValueError, match="Unknown task type"):
            await AIAssistanceService(db).assist(
                task_type="embed", user_input="sensitive", tenant_id=uuid4(), user_id=uuid4()
            )
    assert called is False


# ---------------------------------------------------------------------------
# listing / assignment / summary surface gating
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_assignment_api_enforces_scope_policy_by_layer(
    async_client: AsyncClient, app_ctx
) -> None:
    user_provider, user_model = await _seed_pair(app_ctx, "api-user", scope=AIScope.USER)
    tenant_provider, tenant_model = await _seed_pair(app_ctx, "api-tenant", scope=AIScope.TENANT)
    system_provider, system_model = await _seed_pair(app_ctx, "api-system", scope=AIScope.SYSTEM)

    async def post_assignment(task_type: str, scope: str, provider, model, headers):
        body = {
            "task_type": task_type,
            "scope": scope,
            "provider_id": str(provider.id),
            "model_id": str(model.id),
        }
        if scope == "TENANT":
            body["tenant_id"] = str(app_ctx["tenant_id"])
        response = await async_client.post(
            "/api/v1/ai/tasks",
            headers=headers,
            json=body,
        )
        if response.status_code == 201:
            app_ctx["assignment_ids"].append(UUID(response.json()["id"]))
        return response

    for task_type in ("embed", "suggest_category_icon", "define_anatomy_graph"):
        denied = await post_assignment(
            task_type, "USER", user_provider, user_model, app_ctx["user_headers"]
        )
        assert denied.status_code == 422, denied.text
        assert denied.json()["detail"]["code"] == "task_scope_not_allowed"

    for task_type in ("chat", "define_biomarker"):
        allowed = await post_assignment(
            task_type, "USER", user_provider, user_model, app_ctx["user_headers"]
        )
        assert allowed.status_code == 201, allowed.text

    for task_type in ("embed", "suggest_category_icon"):
        denied = await post_assignment(
            task_type, "TENANT", tenant_provider, tenant_model, app_ctx["admin_headers"]
        )
        assert denied.status_code == 422, denied.text

    for task_type in ("chat", "define_anatomy_graph"):
        allowed = await post_assignment(
            task_type, "TENANT", tenant_provider, tenant_model, app_ctx["admin_headers"]
        )
        assert allowed.status_code == 201, allowed.text

    for task_type in ("embed", "suggest_category_icon", "define_anatomy_graph"):
        allowed = await post_assignment(
            task_type, "SYSTEM", system_provider, system_model, app_ctx["system_headers"]
        )
        assert allowed.status_code == 201, allowed.text


@pytest.mark.asyncio
async def test_task_assignment_rejects_cross_tenant_provider_model_and_fallback(
    async_client: AsyncClient, app_ctx
) -> None:
    foreign_tenant = await create_tenant("Foreign AI Task Scope Tenant")
    await create_user(role=Role.USER, tenant_id=foreign_tenant)
    own_provider, own_model = await _seed_pair(app_ctx, "own-tenant", scope=AIScope.TENANT)
    other_own_provider, other_own_model = await _seed_pair(
        app_ctx, "own-tenant-2", scope=AIScope.TENANT
    )
    foreign_provider, foreign_model = await _seed_pair(
        app_ctx,
        "foreign-tenant",
        scope=AIScope.TENANT,
        tenant_id=foreign_tenant,
        api_key="foreign-secret-key",
    )
    assert other_own_provider.id != own_provider.id and other_own_model.id != own_model.id

    base = {
        "task_type": "chat",
        "scope": "TENANT",
        "tenant_id": str(app_ctx["tenant_id"]),
    }
    cases = [
        {"provider_id": str(foreign_provider.id), "model_id": str(foreign_model.id)},
        {"provider_id": str(own_provider.id), "model_id": str(foreign_model.id)},
        {"provider_id": str(own_provider.id), "model_id": str(other_own_model.id)},
        {
            "provider_id": str(own_provider.id),
            "model_id": str(own_model.id),
            "fallback_provider_id": str(foreign_provider.id),
            "fallback_model_id": str(foreign_model.id),
        },
    ]
    for extra in cases:
        response = await async_client.post(
            "/api/v1/ai/tasks",
            headers=app_ctx["admin_headers"],
            json={**base, **extra},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "assignment_reference_invalid"
        assert "foreign-secret-key" not in response.text


@pytest.mark.asyncio
async def test_task_assignment_rejects_cross_user_provider_model_and_fallback(
    async_client: AsyncClient, app_ctx
) -> None:
    other_user = await create_user(role=Role.USER, tenant_id=app_ctx["tenant_id"])
    own_provider, own_model = await _seed_pair(app_ctx, "own-user", scope=AIScope.USER)
    foreign_provider, foreign_model = await _seed_pair(
        app_ctx,
        "foreign-user",
        scope=AIScope.USER,
        user_id=other_user.id,
        api_key="other-user-secret",
    )
    base = {"task_type": "chat", "scope": "USER"}
    cases = [
        {"provider_id": str(foreign_provider.id), "model_id": str(foreign_model.id)},
        {
            "provider_id": str(own_provider.id),
            "model_id": str(own_model.id),
            "fallback_provider_id": str(foreign_provider.id),
            "fallback_model_id": str(foreign_model.id),
        },
    ]
    for extra in cases:
        response = await async_client.post(
            "/api/v1/ai/tasks",
            headers=app_ctx["user_headers"],
            json={**base, **extra},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "assignment_reference_invalid"
        assert "other-user-secret" not in response.text


@pytest.mark.asyncio
async def test_task_assignment_rejects_cross_scope_and_inactive_references(
    async_client: AsyncClient, app_ctx
) -> None:
    tenant_provider, tenant_model = await _seed_pair(app_ctx, "xp-tenant", scope=AIScope.TENANT)
    user_provider, user_model = await _seed_pair(app_ctx, "xp-user", scope=AIScope.USER)
    system_provider, system_model = await _seed_pair(app_ctx, "xp-system", scope=AIScope.SYSTEM)
    inactive_provider, inactive_provider_model = await _seed_pair(
        app_ctx, "xp-inactive-provider", scope=AIScope.TENANT, provider_active=False
    )
    active_provider, inactive_model = await _seed_pair(
        app_ctx, "xp-inactive-model", scope=AIScope.TENANT, model_active=False
    )

    negative = [
        (
            app_ctx["admin_headers"],
            {
                "task_type": "chat",
                "scope": "TENANT",
                "tenant_id": str(app_ctx["tenant_id"]),
                "provider_id": str(user_provider.id),
                "model_id": str(user_model.id),
            },
        ),
        (
            app_ctx["system_headers"],
            {
                "task_type": "chat",
                "scope": "SYSTEM",
                "provider_id": str(tenant_provider.id),
                "model_id": str(tenant_model.id),
            },
        ),
        (
            app_ctx["user_headers"],
            {
                "task_type": "ocr",
                "scope": "USER",
                "provider_id": str(tenant_provider.id),
                "model_id": str(tenant_model.id),
            },
        ),
        (
            app_ctx["admin_headers"],
            {
                "task_type": "nlp",
                "scope": "TENANT",
                "tenant_id": str(app_ctx["tenant_id"]),
                "provider_id": str(inactive_provider.id),
                "model_id": str(inactive_provider_model.id),
            },
        ),
        (
            app_ctx["admin_headers"],
            {
                "task_type": "nlp",
                "scope": "TENANT",
                "tenant_id": str(app_ctx["tenant_id"]),
                "provider_id": str(active_provider.id),
                "model_id": str(inactive_model.id),
            },
        ),
    ]
    for headers, payload in negative:
        response = await async_client.post("/api/v1/ai/tasks", headers=headers, json=payload)
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "assignment_reference_invalid"

    # Inherited SYSTEM providers stay assignable at tenant and personal layers.
    tenant_inherited = await async_client.post(
        "/api/v1/ai/tasks",
        headers=app_ctx["admin_headers"],
        json={
            "task_type": "define_anatomy_graph",
            "scope": "TENANT",
            "tenant_id": str(app_ctx["tenant_id"]),
            "provider_id": str(system_provider.id),
            "model_id": str(system_model.id),
        },
    )
    assert tenant_inherited.status_code == 201, tenant_inherited.text
    app_ctx["assignment_ids"].append(UUID(tenant_inherited.json()["id"]))

    user_inherited = await async_client.post(
        "/api/v1/ai/tasks",
        headers=app_ctx["user_headers"],
        json={
            "task_type": "ocr",
            "scope": "USER",
            "provider_id": str(system_provider.id),
            "model_id": str(system_model.id),
        },
    )
    assert user_inherited.status_code == 201, user_inherited.text
    app_ctx["assignment_ids"].append(UUID(user_inherited.json()["id"]))

    valid_fallback = await async_client.post(
        "/api/v1/ai/tasks",
        headers=app_ctx["admin_headers"],
        json={
            "task_type": "chat",
            "scope": "TENANT",
            "tenant_id": str(app_ctx["tenant_id"]),
            "provider_id": str(tenant_provider.id),
            "model_id": str(tenant_model.id),
            "fallback_provider_id": str(system_provider.id),
            "fallback_model_id": str(system_model.id),
        },
    )
    assert valid_fallback.status_code == 201, valid_fallback.text
    app_ctx["assignment_ids"].append(UUID(valid_fallback.json()["id"]))


@pytest.mark.asyncio
async def test_task_assignment_update_rejects_foreign_and_cross_scope_refs(
    async_client: AsyncClient, app_ctx
) -> None:
    foreign_tenant = await create_tenant("Foreign Update Tenant")
    own_provider, own_model = await _seed_pair(app_ctx, "upd-own", scope=AIScope.TENANT)
    foreign_provider, foreign_model = await _seed_pair(
        app_ctx, "upd-foreign", scope=AIScope.TENANT, tenant_id=foreign_tenant
    )
    user_provider, user_model = await _seed_pair(app_ctx, "upd-user", scope=AIScope.USER)

    created = await async_client.post(
        "/api/v1/ai/tasks",
        headers=app_ctx["admin_headers"],
        json={
            "task_type": "chat",
            "scope": "TENANT",
            "tenant_id": str(app_ctx["tenant_id"]),
            "provider_id": str(own_provider.id),
            "model_id": str(own_model.id),
        },
    )
    assert created.status_code == 201, created.text
    assignment_id = created.json()["id"]
    app_ctx["assignment_ids"].append(UUID(assignment_id))

    updates = [
        {"provider_id": str(foreign_provider.id), "model_id": str(foreign_model.id)},
        {
            "fallback_provider_id": str(foreign_provider.id),
            "fallback_model_id": str(foreign_model.id),
        },
        {"fallback_provider_id": str(user_provider.id), "fallback_model_id": str(user_model.id)},
        {"provider_id": str(own_provider.id), "model_id": str(foreign_model.id)},
    ]
    for payload in updates:
        response = await async_client.put(
            f"/api/v1/ai/tasks/{assignment_id}",
            headers=app_ctx["admin_headers"],
            json=payload,
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "assignment_reference_invalid"

    unchanged = await async_client.get(
        f"/api/v1/ai/tasks/{assignment_id}", headers=app_ctx["admin_headers"]
    )
    assert unchanged.status_code == 200, unchanged.text
    body = unchanged.json()
    assert body["provider_id"] == str(own_provider.id)
    assert body["model_id"] == str(own_model.id)
    assert body["fallback_provider_id"] is None
    assert body["fallback_model_id"] is None


@pytest.mark.asyncio
async def test_resolution_ignores_foreign_tenant_reference_and_uses_system_fallback(
    app_ctx,
) -> None:
    foreign_tenant = await create_tenant("Foreign Resolution Tenant")
    await create_user(role=Role.USER, tenant_id=foreign_tenant)
    foreign_provider, foreign_model = await _seed_pair(
        app_ctx,
        "res-foreign-tenant",
        scope=AIScope.TENANT,
        tenant_id=foreign_tenant,
        api_key="foreign-res-key",
    )
    await _bind(
        app_ctx,
        foreign_provider,
        foreign_model,
        "chat",
        scope=AIScope.TENANT,
    )
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(db, "chat", app_ctx["tenant_id"], app_ctx["user_id"])
    assert resolved is None

    system_provider, system_model = await _seed_pair(app_ctx, "res-system", scope=AIScope.SYSTEM)
    await _bind(app_ctx, system_provider, system_model, "chat", scope=AIScope.SYSTEM)
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(db, "chat", app_ctx["tenant_id"], app_ctx["user_id"])
    assert resolved is not None
    assert resolved.provider is not None and resolved.provider.id == system_provider.id
    assert resolved.model is not None and resolved.model.id == system_model.id


@pytest.mark.asyncio
async def test_resolution_ignores_other_users_provider_and_foreign_fallback(app_ctx) -> None:
    other_user = await create_user(role=Role.USER, tenant_id=app_ctx["tenant_id"])
    foreign_provider, foreign_model = await _seed_pair(
        app_ctx,
        "res-foreign-user",
        scope=AIScope.USER,
        user_id=other_user.id,
        api_key="other-user-res-key",
    )
    await _bind(app_ctx, foreign_provider, foreign_model, "ocr", scope=AIScope.USER)
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(db, "ocr", app_ctx["tenant_id"], app_ctx["user_id"])
    assert resolved is None

    own_provider, own_model = await _seed_pair(app_ctx, "res-own-user", scope=AIScope.USER)
    await _bind(
        app_ctx,
        own_provider,
        own_model,
        "transcription",
        scope=AIScope.USER,
        fallback_provider_id=foreign_provider.id,
        fallback_model_id=foreign_model.id,
    )
    async with AsyncSessionLocal() as db:
        resolved = await resolve_task(
            db,
            "transcription",
            app_ctx["tenant_id"],
            app_ctx["user_id"],
            accept=lambda candidate: (
                "primary rejected" if candidate.hop is ResolutionHop.PRIMARY else None
            ),
        )
    assert resolved is None


@pytest.mark.asyncio
async def test_personal_and_tenant_listing_omits_disallowed_stray_rows(
    async_client: AsyncClient, app_ctx
) -> None:
    user_provider, user_model = await _seed_pair(app_ctx, "stray-user", scope=AIScope.USER)
    tenant_provider, tenant_model = await _seed_pair(app_ctx, "stray-tenant", scope=AIScope.TENANT)
    await _seed_slot(app_ctx, "chat", AIScope.USER, "chat-user")
    stray_embed = await _bind(app_ctx, user_provider, user_model, "embed", scope=AIScope.USER)
    await _seed_slot(app_ctx, "define_anatomy_graph", AIScope.TENANT, "anat-tenant")
    stray_icon = await _bind(
        app_ctx, tenant_provider, tenant_model, "suggest_category_icon", scope=AIScope.TENANT
    )

    user_list = await async_client.get(
        f"/api/v1/ai/tasks?scope=USER&user_id={app_ctx['user_id']}",
        headers=app_ctx["user_headers"],
    )
    assert user_list.status_code == 200, user_list.text
    user_task_ids = {row["task_type"] for row in user_list.json()}
    assert "chat" in user_task_ids
    assert "embed" not in user_task_ids
    assert "suggest_category_icon" not in user_task_ids
    assert "define_anatomy_graph" not in user_task_ids

    tenant_list = await async_client.get(
        f"/api/v1/ai/tasks?scope=TENANT&tenant_id={app_ctx['tenant_id']}",
        headers=app_ctx["admin_headers"],
    )
    assert tenant_list.status_code == 200, tenant_list.text
    tenant_task_ids = {row["task_type"] for row in tenant_list.json()}
    assert "define_anatomy_graph" in tenant_task_ids
    assert "suggest_category_icon" not in tenant_task_ids
    assert "embed" not in tenant_task_ids

    hidden_embed = await async_client.get(
        f"/api/v1/ai/tasks/{stray_embed.id}", headers=app_ctx["user_headers"]
    )
    assert hidden_embed.status_code == 404
    hidden_icon = await async_client.get(
        f"/api/v1/ai/tasks/{stray_icon.id}", headers=app_ctx["admin_headers"]
    )
    assert hidden_icon.status_code == 404


@pytest.mark.asyncio
async def test_summary_exposes_scope_policy_and_filters_surface_tasks(
    async_client: AsyncClient, app_ctx
) -> None:
    await _seed_slot(app_ctx, "embed", AIScope.SYSTEM, "summary-embed")
    await _seed_slot(app_ctx, "suggest_category_icon", AIScope.SYSTEM, "summary-icon")
    await _seed_slot(app_ctx, "define_anatomy_graph", AIScope.SYSTEM, "summary-anat-sys")
    await _seed_slot(app_ctx, "define_anatomy_graph", AIScope.TENANT, "summary-anat-ten")
    await _seed_slot(app_ctx, "chat", AIScope.SYSTEM, "summary-chat-sys")
    await _seed_slot(app_ctx, "chat", AIScope.USER, "summary-chat-user")
    stray_provider, stray_model = await _seed_pair(app_ctx, "summary-stray", scope=AIScope.USER)
    await _bind(app_ctx, stray_provider, stray_model, "embed", scope=AIScope.USER)
    await _bind(app_ctx, stray_provider, stray_model, "define_anatomy_graph", scope=AIScope.USER)

    system = await async_client.get(
        "/api/v1/ai-config/summary?scope=SYSTEM", headers=app_ctx["system_headers"]
    )
    assert system.status_code == 200, system.text
    system_tasks = system.json()["tasks"]
    assert system_tasks["embed"]["scope_policy"] == "system_only"
    assert system_tasks["suggest_category_icon"]["scope_policy"] == "system_only"
    assert system_tasks["define_anatomy_graph"]["scope_policy"] == "tenant_overridable"
    assert system_tasks["chat"]["scope_policy"] == "user_overridable"

    tenant = await async_client.get(
        f"/api/v1/ai-config/summary?scope=TENANT&tenant_id={app_ctx['tenant_id']}",
        headers=app_ctx["admin_headers"],
    )
    assert tenant.status_code == 200, tenant.text
    tenant_tasks = tenant.json()["tasks"]
    assert "embed" not in tenant_tasks
    assert "suggest_category_icon" not in tenant_tasks
    assert tenant_tasks["define_anatomy_graph"]["scope_policy"] == "tenant_overridable"

    user = await async_client.get(
        f"/api/v1/ai-config/summary?scope=USER&user_id={app_ctx['user_id']}",
        headers=app_ctx["user_headers"],
    )
    assert user.status_code == 200, user.text
    user_body = user.json()
    user_tasks = user_body["tasks"]
    assert "embed" not in user_tasks
    assert "suggest_category_icon" not in user_tasks
    assert "define_anatomy_graph" not in user_tasks
    assert user_tasks["chat"]["scope_policy"] == "user_overridable"
    assert all(row["task_type"] == "chat" for row in user_body["task_assignments"])


# ---------------------------------------------------------------------------
# embeddings system-only
# ---------------------------------------------------------------------------


def _install_catalog(monkeypatch: pytest.MonkeyPatch, model_ids: list[str]) -> None:
    async def fake_fetch(wire_type, base_url, api_key, transport=None):
        return [
            byok_setup.RemoteModel(
                external_id=model_id, caps=tuple(byok_setup.infer_caps(model_id))
            )
            for model_id in model_ids
        ]

    monkeypatch.setattr(byok_setup, "fetch_remote_models", fake_fetch)


async def _slot_row(tenant_id, user_id, task_type) -> AITaskAssignment | None:
    async with AsyncSessionLocal() as session:
        return (
            (
                await session.execute(
                    select(AITaskAssignment).where(
                        AITaskAssignment.tenant_id == tenant_id,
                        AITaskAssignment.user_id == user_id,
                        AITaskAssignment.task_type_id == task_def_id(task_type),
                        AITaskAssignment.revoked_at.is_(None),
                    )
                )
            )
            .scalars()
            .first()
        )


@pytest.mark.asyncio
async def test_setup_binds_embeddings_only_at_system_scope(app_ctx, monkeypatch) -> None:
    _install_catalog(monkeypatch, ["mistral-large-latest", "mistral-embed"])

    async with AsyncSessionLocal() as db:
        user_outcome = await byok_setup.setup_provider_from_preset(
            db,
            "mistral",
            "sk-key",
            scope=AIScope.USER,
            tenant_id=app_ctx["tenant_id"],
            user_id=app_ctx["user_id"],
        )
    app_ctx["provider_ids"].append(user_outcome.provider_id)
    assert user_outcome.assigned_embeddings_model is None
    assert await _slot_row(app_ctx["tenant_id"], app_ctx["user_id"], "embed") is None

    async with AsyncSessionLocal() as db:
        tenant_outcome = await byok_setup.setup_provider_from_preset(
            db,
            "mistral",
            "sk-key",
            scope=AIScope.TENANT,
            tenant_id=app_ctx["tenant_id"],
            user_id=None,
        )
    app_ctx["provider_ids"].append(tenant_outcome.provider_id)
    assert tenant_outcome.assigned_embeddings_model is None
    assert await _slot_row(app_ctx["tenant_id"], None, "embed") is None

    async with AsyncSessionLocal() as db:
        system_outcome = await byok_setup.setup_provider_from_preset(
            db,
            "mistral",
            "sk-key",
            scope=AIScope.SYSTEM,
            tenant_id=None,
            user_id=None,
        )
    app_ctx["provider_ids"].append(system_outcome.provider_id)
    assert system_outcome.assigned_embeddings_model == "mistral-embed"
    system_slot = await _slot_row(None, None, "embed")
    assert system_slot is not None and system_slot.scope == AIScope.SYSTEM


@pytest.mark.asyncio
async def test_set_default_model_rejects_embeddings_for_non_system_providers(app_ctx) -> None:
    user_provider, user_model = await _seed_pair(
        app_ctx, "setdef-user", scope=AIScope.USER, capabilities=("embeddings",)
    )
    tenant_provider, tenant_model = await _seed_pair(
        app_ctx, "setdef-tenant", scope=AIScope.TENANT, capabilities=("embeddings",)
    )
    async with AsyncSessionLocal() as db:
        with pytest.raises(ValueError, match="not configurable at user scope"):
            await byok_setup.set_default_model(
                db, user_provider, user_model.model_name, task="embed"
            )
        with pytest.raises(ValueError, match="not configurable at tenant scope"):
            await byok_setup.set_default_model(
                db, tenant_provider, tenant_model.model_name, task="embed"
            )


# ---------------------------------------------------------------------------
# dual-context persona_localize
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_persona_localize_resolver_ignores_user_for_system_path(app_ctx) -> None:
    definition = get_task_def("persona_localize")
    assert definition is not None and definition.scope_policy is TaskScopePolicy.USER_OVERRIDABLE
    await _seed_slot(app_ctx, "persona_localize", AIScope.SYSTEM, "loc-sys", phi_allowed=True)
    await _seed_slot(app_ctx, "persona_localize", AIScope.TENANT, "loc-ten", phi_allowed=True)
    await _seed_slot(app_ctx, "persona_localize", AIScope.USER, "loc-usr", phi_allowed=True)

    async with AsyncSessionLocal() as db:
        personal = await _resolve_localize_assignment(db, app_ctx["tenant_id"], app_ctx["user_id"])
        tenant = await _resolve_localize_assignment(db, app_ctx["tenant_id"], None)
        system = await _resolve_localize_assignment(db, None, None)
    assert personal is not None and personal.assignment.scope == AIScope.USER
    assert tenant is not None and tenant.assignment.scope == AIScope.TENANT
    assert system is not None and system.assignment.scope == AIScope.SYSTEM


# ---------------------------------------------------------------------------
# generated task registry scope field
# ---------------------------------------------------------------------------


def test_generated_ts_and_python_registry_carry_scope_policy() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    generated_ts = root / "frontend" / "src" / "generated" / "taskRegistry.ts"
    source = generated_ts.read_text(encoding="utf-8")
    assert "export type AiTaskScopePolicy" in source
    assert "readonly scopePolicy: AiTaskScopePolicy;" in source
    for task_def in TASKS:
        assert f'id: "{task_def.id}"' in source
        assert f'scopePolicy: "{task_def.scope_policy.value}"' in source
