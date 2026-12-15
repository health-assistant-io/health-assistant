"""AI configuration demands a fresh ``ai_config`` step-up proof.

SYSTEM- and TENANT-scope providers, models, task assignments and settings are
shared infrastructure: a live admin session is not proof of presence, so every
mutation answers ``403 step_up_required`` until the account re-authenticates
for the product-local ``ai_config`` action. ``USER``-scope rows are the
caller's own personal configuration and stay un-gated.

The proof fixtures/helpers are shared with ``tests/test_step_up.py`` (the
family/action/window store is exercised there); this suite proves the AI-config
handlers call the same seam in the right order:

* authorization/scope checks and hidden-404s run **first** — a non-admin sees
  the ordinary scope refusal, never a step-up challenge;
* the proof is checked **before** any mutation, so a refusal leaves no state;
* a proof for another action never authorizes ``ai_config``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select, update

from app.ai.providers.task_defs import task_def_id
from app.core.database import AsyncSessionLocal
from app.models.ai_provider_model import AIProviderModel, AITaskAssignment
from app.models.enums import AIScope, Role
from app.models.system_setting import SystemSetting
from app.models.tenant_model import TenantModel
from tests._auth_helpers import create_tenant, create_user
from tests.test_step_up import FakeRedis, _session_headers, _step_up

ACTION_PASSWORD = "correct-password-123"
AI_CONFIG = "ai_config"


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.core.token_store.redis_client", fake)
    monkeypatch.setattr("app.core.rate_limit.redis_client", fake)
    return fake


@pytest_asyncio.fixture
async def system_admin():
    return await create_user(role=Role.SYSTEM_ADMIN, password=ACTION_PASSWORD)


@pytest_asyncio.fixture
async def tenant_admin():
    tenant_id = await create_tenant("AI Step-Up Tenant")
    return await create_user(role=Role.ADMIN, tenant_id=tenant_id, password=ACTION_PASSWORD)


def _assert_step_up_required(response) -> None:
    assert response.status_code == 403, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "step_up_required", detail
    assert detail["action"] == AI_CONFIG, detail


async def _mint(client: AsyncClient, headers: dict) -> None:
    response = await _step_up(client, headers, AI_CONFIG, password=ACTION_PASSWORD)
    assert response.status_code == 200, response.text


def _layer_user(layer: str, system_admin, tenant_admin):
    return (system_admin, "SYSTEM") if layer == "system" else (tenant_admin, "TENANT")


def _layer_tenant(layer: str, user):
    """The explicit tenant id a TENANT-layer write must carry (SYSTEM: none)."""
    return user.tenant_id if layer == "tenant" else None


def _provider_body(scope: str, *, name: str, tenant_id=None) -> dict:
    body = {
        "name": name,
        "provider_type": "openai",
        "api_base": "https://api.example.com/v1",
        "api_key": "sk-test-key",
        "scope": scope,
        "is_active": True,
    }
    if tenant_id is not None:
        body["tenant_id"] = str(tenant_id)
    return body


async def _seed_provider(client, headers, scope: str, *, tenant_id=None) -> dict:
    response = await client.post(
        "/api/v1/ai/providers",
        json=_provider_body(scope, name=f"seed-{uuid.uuid4().hex[:8]}", tenant_id=tenant_id),
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _provider_by_name(name: str) -> AIProviderModel | None:
    async with AsyncSessionLocal() as session:
        return (
            await session.execute(select(AIProviderModel).where(AIProviderModel.name == name))
        ).scalars().first()


async def _revoke_active_assignment(task_type: str, scope: str, tenant_id=None) -> None:
    """Drop a stale active slot so this test owns its task deterministically.

    The test database can outlive one invocation; a previous run's active
    SYSTEM assignment for the chosen task would make the create answer 409
    before the gate under test is reached. Revoking (never deleting) matches
    the product's row lifecycle.
    """
    stmt = (
        update(AITaskAssignment)
        .where(
            AITaskAssignment.task_type_id == task_def_id(task_type),
            AITaskAssignment.scope == AIScope(scope),
            AITaskAssignment.user_id.is_(None),
            AITaskAssignment.revoked_at.is_(None),
        )
        .values(revoked_at=datetime.now(UTC))
    )
    if tenant_id is None:
        stmt = stmt.where(AITaskAssignment.tenant_id.is_(None))
    else:
        stmt = stmt.where(AITaskAssignment.tenant_id == tenant_id)
    async with AsyncSessionLocal() as session:
        await session.execute(stmt)
        await session.commit()


async def _set_system_max_iterations(value: int) -> None:
    async with AsyncSessionLocal() as session:
        await SystemSetting.set_value(session, "ai_agent_max_iterations", value)


async def _system_max_iterations() -> int:
    async with AsyncSessionLocal() as session:
        return int(await SystemSetting.get_value(session, "ai_agent_max_iterations"))


async def _set_tenant_max_iterations(tenant_id, value: int) -> None:
    async with AsyncSessionLocal() as session:
        tenant = await session.get(TenantModel, tenant_id)
        tenant.settings = {"ai_agent_max_iterations": value}
        await session.commit()


async def _tenant_max_iterations(tenant_id) -> int:
    async with AsyncSessionLocal() as session:
        tenant = await session.get(TenantModel, tenant_id)
        return int((tenant.settings or {}).get("ai_agent_max_iterations", 0))


# --- provider ---------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["system", "tenant"])
async def test_provider_create_requires_a_fresh_proof_and_leaves_no_row(
    async_client: AsyncClient, layer, system_admin, tenant_admin
):
    user, scope = _layer_user(layer, system_admin, tenant_admin)
    seed_headers = await _session_headers(user)
    denied_headers = await _session_headers(user)
    name = f"denied-{uuid.uuid4().hex[:8]}"
    body = _provider_body(scope, name=name, tenant_id=_layer_tenant(layer, user))

    denied = await async_client.post("/api/v1/ai/providers", json=body, headers=denied_headers)
    _assert_step_up_required(denied)
    assert await _provider_by_name(name) is None, "a refused create must not persist"

    await _mint(async_client, seed_headers)
    created = await async_client.post("/api/v1/ai/providers", json=body, headers=seed_headers)
    assert created.status_code == 201, created.text
    assert created.json()["name"] == name


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["system", "tenant"])
async def test_provider_update_and_delete_require_the_proof(
    async_client: AsyncClient, layer, system_admin, tenant_admin
):
    user, scope = _layer_user(layer, system_admin, tenant_admin)
    seed_headers = await _session_headers(user)
    denied_headers = await _session_headers(user)
    await _mint(async_client, seed_headers)
    provider = await _seed_provider(
        async_client, seed_headers, scope, tenant_id=_layer_tenant(layer, user)
    )

    rename = {"name": f"renamed-{uuid.uuid4().hex[:8]}"}
    refused_update = await async_client.put(
        f"/api/v1/ai/providers/{provider['id']}", json=rename, headers=denied_headers
    )
    _assert_step_up_required(refused_update)
    unchanged = await async_client.get(
        f"/api/v1/ai/providers/{provider['id']}", headers=seed_headers
    )
    assert unchanged.json()["name"] == provider["name"]

    refused_delete = await async_client.delete(
        f"/api/v1/ai/providers/{provider['id']}", headers=denied_headers
    )
    _assert_step_up_required(refused_delete)
    still_there = await async_client.get(
        f"/api/v1/ai/providers/{provider['id']}", headers=seed_headers
    )
    assert still_there.status_code == 200

    updated = await async_client.put(
        f"/api/v1/ai/providers/{provider['id']}", json=rename, headers=seed_headers
    )
    assert updated.status_code == 200, updated.text
    deleted = await async_client.delete(
        f"/api/v1/ai/providers/{provider['id']}", headers=seed_headers
    )
    assert deleted.status_code == 204, deleted.text


# --- model ------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["system", "tenant"])
async def test_model_mutations_require_the_proof(
    async_client: AsyncClient, layer, system_admin, tenant_admin
):
    user, scope = _layer_user(layer, system_admin, tenant_admin)
    seed_headers = await _session_headers(user)
    denied_headers = await _session_headers(user)
    await _mint(async_client, seed_headers)
    provider = await _seed_provider(
        async_client, seed_headers, scope, tenant_id=_layer_tenant(layer, user)
    )

    model_body = {
        "provider_id": provider["id"],
        "name": f"model-{uuid.uuid4().hex[:8]}",
        "model_name": "gpt-4-test",
    }
    denied_create = await async_client.post(
        f"/api/v1/ai/providers/{provider['id']}/models",
        json=model_body,
        headers=denied_headers,
    )
    _assert_step_up_required(denied_create)
    models = await async_client.get(
        f"/api/v1/ai/providers/{provider['id']}/models", headers=seed_headers
    )
    assert models.json() == []

    created = await async_client.post(
        f"/api/v1/ai/providers/{provider['id']}/models",
        json=model_body,
        headers=seed_headers,
    )
    assert created.status_code == 201, created.text
    model = created.json()

    denied_update = await async_client.put(
        f"/api/v1/ai/models/{model['id']}",
        json={"max_tokens": 1234},
        headers=denied_headers,
    )
    _assert_step_up_required(denied_update)
    unchanged = await async_client.get(f"/api/v1/ai/models/{model['id']}", headers=seed_headers)
    assert unchanged.json()["max_tokens"] != 1234

    denied_delete = await async_client.delete(
        f"/api/v1/ai/models/{model['id']}", headers=denied_headers
    )
    _assert_step_up_required(denied_delete)
    still_there = await async_client.get(f"/api/v1/ai/models/{model['id']}", headers=seed_headers)
    assert still_there.status_code == 200

    deleted = await async_client.delete(f"/api/v1/ai/models/{model['id']}", headers=seed_headers)
    assert deleted.status_code == 204, deleted.text


@pytest.mark.asyncio
async def test_model_create_cannot_launder_an_admin_target_through_a_user_path(
    async_client: AsyncClient,
):
    """A mismatched path provider must not hide the body's admin target."""
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, password=ACTION_PASSWORD)
    sys_headers = await _session_headers(sysadmin)
    await _mint(async_client, sys_headers)
    system_provider = await _seed_provider(async_client, sys_headers, "SYSTEM")

    user = await create_user(role=Role.USER, password=ACTION_PASSWORD)
    user_headers = await _session_headers(user)
    personal = await async_client.post(
        "/api/v1/ai/providers",
        json=_provider_body("USER", name=f"personal-{uuid.uuid4().hex[:8]}"),
        headers=user_headers,
    )
    assert personal.status_code == 201, personal.text

    model_name = f"laundered-{uuid.uuid4().hex[:8]}"
    denied = await async_client.post(
        f"/api/v1/ai/providers/{personal.json()['id']}/models",
        json={
            "provider_id": system_provider["id"],
            "name": "Laundered model",
            "model_name": model_name,
        },
        headers=user_headers,
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"]["code"] == "forbidden_scope"

    listed = await async_client.get(
        f"/api/v1/ai/providers/{system_provider['id']}/models", headers=sys_headers
    )
    assert all(row["model_name"] != model_name for row in listed.json())


# --- task assignment --------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["system", "tenant"])
async def test_task_assignment_mutations_require_the_proof(
    async_client: AsyncClient, layer, system_admin, tenant_admin
):
    user, scope = _layer_user(layer, system_admin, tenant_admin)
    seed_headers = await _session_headers(user)
    denied_headers = await _session_headers(user)
    await _mint(async_client, seed_headers)
    provider = await _seed_provider(
        async_client, seed_headers, scope, tenant_id=_layer_tenant(layer, user)
    )
    other = await _seed_provider(
        async_client, seed_headers, scope, tenant_id=_layer_tenant(layer, user)
    )

    task_type = "transcription"
    await _revoke_active_assignment(
        task_type, scope, tenant_id=_layer_tenant(layer, user)
    )
    assignment_body = {
        "task_type": task_type,
        "scope": scope,
        "provider_id": provider["id"],
    }
    if layer == "tenant":
        assignment_body["tenant_id"] = str(user.tenant_id)
    denied_create = await async_client.post(
        "/api/v1/ai/tasks", json=assignment_body, headers=denied_headers
    )
    _assert_step_up_required(denied_create)
    listed = await async_client.get(
        "/api/v1/ai/tasks", params={"task_type": task_type}, headers=seed_headers
    )
    assert all(row["provider_id"] != provider["id"] for row in listed.json())

    created = await async_client.post(
        "/api/v1/ai/tasks", json=assignment_body, headers=seed_headers
    )
    assert created.status_code == 201, created.text
    assignment = created.json()

    denied_update = await async_client.put(
        f"/api/v1/ai/tasks/{assignment['id']}",
        json={"provider_id": other["id"]},
        headers=denied_headers,
    )
    _assert_step_up_required(denied_update)
    unchanged = await async_client.get(
        f"/api/v1/ai/tasks/{assignment['id']}", headers=seed_headers
    )
    assert unchanged.json()["provider_id"] == provider["id"]

    denied_revoke = await async_client.delete(
        f"/api/v1/ai/tasks/{assignment['id']}", headers=denied_headers
    )
    _assert_step_up_required(denied_revoke)
    still_active = await async_client.get(
        f"/api/v1/ai/tasks/{assignment['id']}", headers=seed_headers
    )
    assert still_active.status_code == 200

    revoked = await async_client.delete(
        f"/api/v1/ai/tasks/{assignment['id']}", headers=seed_headers
    )
    assert revoked.status_code == 204, revoked.text


# --- settings ---------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["system", "tenant"])
async def test_settings_update_requires_the_proof_and_leaves_the_value(
    async_client: AsyncClient, layer, system_admin, tenant_admin
):
    user, _scope = _layer_user(layer, system_admin, tenant_admin)
    denied_headers = await _session_headers(user)
    seed_headers = await _session_headers(user)
    baseline = 11
    target = 42

    if layer == "system":
        await _set_system_max_iterations(baseline)
        read_current = _system_max_iterations
        params = {"scope": "SYSTEM"}
    else:
        tenant_id = user.tenant_id
        await _set_tenant_max_iterations(tenant_id, baseline)

        async def _read_tenant() -> int:
            return await _tenant_max_iterations(tenant_id)

        read_current = _read_tenant
        params = {"scope": "TENANT", "tenant_id": str(tenant_id)}

    denied = await async_client.put(
        "/api/v1/ai-config/settings",
        params=params,
        json={"ai_agent_max_iterations": target},
        headers=denied_headers,
    )
    _assert_step_up_required(denied)
    assert await read_current() == baseline

    await _mint(async_client, seed_headers)
    updated = await async_client.put(
        "/api/v1/ai-config/settings",
        params=params,
        json={"ai_agent_max_iterations": target},
        headers=seed_headers,
    )
    assert updated.status_code == 204, updated.text
    assert await read_current() == target


# --- proof isolation --------------------------------------------------------


@pytest.mark.asyncio
async def test_another_actions_proof_does_not_authorize_ai_config(
    async_client: AsyncClient, system_admin
):
    headers = await _session_headers(system_admin)
    other_action = await _step_up(
        async_client, headers, "role_change", password=ACTION_PASSWORD
    )
    assert other_action.status_code == 200, other_action.text

    denied = await async_client.post(
        "/api/v1/ai/providers",
        json=_provider_body("SYSTEM", name=f"wrong-proof-{uuid.uuid4().hex[:8]}"),
        headers=headers,
    )
    _assert_step_up_required(denied)

    await _mint(async_client, headers)
    allowed = await async_client.post(
        "/api/v1/ai/providers",
        json=_provider_body("SYSTEM", name=f"right-proof-{uuid.uuid4().hex[:8]}"),
        headers=headers,
    )
    assert allowed.status_code == 201, allowed.text


# --- USER scope and non-admin order ----------------------------------------


@pytest.mark.asyncio
async def test_user_scope_personal_config_does_not_need_a_proof(async_client: AsyncClient):
    user = await create_user(role=Role.USER, password=ACTION_PASSWORD)
    headers = await _session_headers(user)

    provider = await async_client.post(
        "/api/v1/ai/providers",
        json=_provider_body("USER", name=f"personal-{uuid.uuid4().hex[:8]}"),
        headers=headers,
    )
    assert provider.status_code == 201, provider.text

    model = await async_client.post(
        f"/api/v1/ai/providers/{provider.json()['id']}/models",
        json={
            "provider_id": provider.json()["id"],
            "name": f"personal-model-{uuid.uuid4().hex[:8]}",
            "model_name": "gpt-4-test",
        },
        headers=headers,
    )
    assert model.status_code == 201, model.text

    assignment = await async_client.post(
        "/api/v1/ai/tasks",
        json={
            "task_type": "ocr",
            "scope": "USER",
            "provider_id": provider.json()["id"],
        },
        headers=headers,
    )
    assert assignment.status_code == 201, assignment.text


@pytest.mark.asyncio
async def test_non_admin_is_refused_by_scope_before_the_step_up_challenge(
    async_client: AsyncClient,
):
    user = await create_user(role=Role.USER, password=ACTION_PASSWORD)
    headers = await _session_headers(user)

    system = await async_client.post(
        "/api/v1/ai/providers",
        json=_provider_body("SYSTEM", name=f"forbidden-{uuid.uuid4().hex[:8]}"),
        headers=headers,
    )
    assert system.status_code == 403, system.text
    assert system.json()["detail"]["code"] == "forbidden_scope"

    tenant = await async_client.post(
        "/api/v1/ai/providers",
        json=_provider_body("TENANT", name=f"forbidden-{uuid.uuid4().hex[:8]}"),
        headers=headers,
    )
    assert tenant.status_code == 403, tenant.text
    assert tenant.json()["detail"]["code"] == "forbidden_scope"
    assert tenant.json()["detail"]["code"] != "step_up_required"
