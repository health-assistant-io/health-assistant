"""Plan 89-4c: canonical ``/ai`` AI configuration and old ``/ai-config`` paths.

Providers, models and task assignments are canonical under ``/ai``; the old
``/ai-config`` locations remain mounted as aliases for one compatibility
window. This suite pins the parity contract the family gate relies on: the same
handler/dependency graph, identical ``RoutePolicy``, exact deprecation headers
on the alias only, anonymous refusal, unchanged scope guards, the public preset
surface, unique operation ids and the OpenAPI ``deprecated`` flag.
"""

from __future__ import annotations

import pytest

from app.api.v1.deprecations import DEPRECATION_HEADER, SUNSET_HEADER
from app.core.authz.policy import RouteClass
from app.core.authz.route_gate import enumerate_routes, load_inventory
from app.core.authz.route_policy import resolve_route_policy
from app.main import app
from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_tenant, create_user

CANONICAL = "/api/v1/ai"
ALIAS = "/api/v1/ai-config"

#: Every canonical path with its old-path counterpart.
PAIRS = (
    ("POST", f"{CANONICAL}/providers", f"{ALIAS}/providers"),
    ("GET", f"{CANONICAL}/providers", f"{ALIAS}/providers"),
    ("GET", f"{CANONICAL}/providers/{{provider_id}}", f"{ALIAS}/providers/{{provider_id}}"),
    (
        "GET",
        f"{CANONICAL}/providers/{{provider_id}}/with-models",
        f"{ALIAS}/providers/{{provider_id}}/with-models",
    ),
    ("PUT", f"{CANONICAL}/providers/{{provider_id}}", f"{ALIAS}/providers/{{provider_id}}"),
    (
        "DELETE",
        f"{CANONICAL}/providers/{{provider_id}}",
        f"{ALIAS}/providers/{{provider_id}}",
    ),
    (
        "GET",
        f"{CANONICAL}/providers/{{provider_id}}/fetch-external-models",
        f"{ALIAS}/providers/{{provider_id}}/fetch-external-models",
    ),
    (
        "POST",
        f"{CANONICAL}/providers/{{preset_key}}/setup",
        f"{ALIAS}/providers/{{preset_key}}/setup",
    ),
    (
        "PUT",
        f"{CANONICAL}/providers/{{provider_id}}/set-default",
        f"{ALIAS}/providers/{{provider_id}}/set-default",
    ),
    (
        "POST",
        f"{CANONICAL}/providers/{{provider_id}}/models",
        f"{ALIAS}/providers/{{provider_id}}/models",
    ),
    (
        "GET",
        f"{CANONICAL}/providers/{{provider_id}}/models",
        f"{ALIAS}/providers/{{provider_id}}/models",
    ),
    ("GET", f"{CANONICAL}/models/{{model_id}}", f"{ALIAS}/models/{{model_id}}"),
    ("PUT", f"{CANONICAL}/models/{{model_id}}", f"{ALIAS}/models/{{model_id}}"),
    ("DELETE", f"{CANONICAL}/models/{{model_id}}", f"{ALIAS}/models/{{model_id}}"),
    ("POST", f"{CANONICAL}/tasks", f"{ALIAS}/task-assignments"),
    ("GET", f"{CANONICAL}/tasks", f"{ALIAS}/task-assignments"),
    (
        "GET",
        f"{CANONICAL}/tasks/active/{{task_type}}",
        f"{ALIAS}/task-assignments/active/{{task_type}}",
    ),
    (
        "GET",
        f"{CANONICAL}/tasks/{{assignment_id}}",
        f"{ALIAS}/task-assignments/{{assignment_id}}",
    ),
    (
        "PUT",
        f"{CANONICAL}/tasks/{{assignment_id}}",
        f"{ALIAS}/task-assignments/{{assignment_id}}",
    ),
    (
        "DELETE",
        f"{CANONICAL}/tasks/{{assignment_id}}",
        f"{ALIAS}/task-assignments/{{assignment_id}}",
    ),
)


def _assert_alias_headers(response) -> None:
    assert response.headers["Deprecation"] == DEPRECATION_HEADER
    assert response.headers["Sunset"] == SUNSET_HEADER


def _assert_no_alias_headers(response) -> None:
    assert "Deprecation" not in response.headers
    assert "Sunset" not in response.headers


async def _user_headers():
    tenant_id = await create_tenant()
    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    return user, tenant_id, await auth_headers(user)


async def _create_provider(client, headers, name: str = "Parity Provider") -> dict:
    response = await client.post(
        "/api/v1/ai/providers",
        headers=headers,
        json={
            "name": name,
            "provider_type": "openai",
            "api_base": "https://api.example.com/v1",
            "scope": "USER",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _create_model(client, headers, provider_id: str) -> dict:
    response = await client.post(
        f"/api/v1/ai/providers/{provider_id}/models",
        headers=headers,
        json={
            "provider_id": provider_id,
            "name": "Parity Model",
            "model_name": "parity-model-v1",
            "capabilities": ["text"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.asyncio
async def test_provider_read_matches_on_both_paths(async_client):
    _user, _tenant, headers = await _user_headers()
    provider = await _create_provider(async_client, headers)

    canonical = await async_client.get(f"{CANONICAL}/providers/{provider['id']}", headers=headers)
    alias = await async_client.get(f"{ALIAS}/providers/{provider['id']}", headers=headers)

    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


@pytest.mark.asyncio
async def test_provider_list_and_with_models_match(async_client):
    _user, _tenant, headers = await _user_headers()
    provider = await _create_provider(async_client, headers)
    await _create_model(async_client, headers, provider["id"])

    canonical = await async_client.get(f"{CANONICAL}/providers", headers=headers)
    alias = await async_client.get(f"{ALIAS}/providers", headers=headers)
    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)

    canonical_models = await async_client.get(
        f"{CANONICAL}/providers/{provider['id']}/with-models", headers=headers
    )
    alias_models = await async_client.get(
        f"{ALIAS}/providers/{provider['id']}/with-models", headers=headers
    )
    assert canonical_models.status_code == alias_models.status_code == 200
    assert canonical_models.json() == alias_models.json()
    _assert_no_alias_headers(canonical_models)
    _assert_alias_headers(alias_models)


@pytest.mark.asyncio
async def test_model_read_and_list_match(async_client):
    _user, _tenant, headers = await _user_headers()
    provider = await _create_provider(async_client, headers)
    model = await _create_model(async_client, headers, provider["id"])

    canonical = await async_client.get(f"{CANONICAL}/models/{model['id']}", headers=headers)
    alias = await async_client.get(f"{ALIAS}/models/{model['id']}", headers=headers)
    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)

    canonical_list = await async_client.get(
        f"{CANONICAL}/providers/{provider['id']}/models", headers=headers
    )
    alias_list = await async_client.get(
        f"{ALIAS}/providers/{provider['id']}/models", headers=headers
    )
    assert canonical_list.status_code == alias_list.status_code == 200
    assert canonical_list.json() == alias_list.json()
    _assert_no_alias_headers(canonical_list)
    _assert_alias_headers(alias_list)


@pytest.mark.asyncio
async def test_task_assignment_create_and_read_match(async_client):
    _user, _tenant, headers = await _user_headers()
    provider = await _create_provider(async_client, headers)

    created = await async_client.post(
        f"{CANONICAL}/tasks",
        headers=headers,
        json={"task_type": "ocr", "scope": "USER", "provider_id": provider["id"]},
    )
    assert created.status_code == 201, created.text
    assignment = created.json()

    canonical = await async_client.get(f"{CANONICAL}/tasks/{assignment['id']}", headers=headers)
    alias = await async_client.get(
        f"{ALIAS}/task-assignments/{assignment['id']}", headers=headers
    )
    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)

    canonical_list = await async_client.get(f"{CANONICAL}/tasks", headers=headers)
    alias_list = await async_client.get(f"{ALIAS}/task-assignments", headers=headers)
    assert canonical_list.status_code == alias_list.status_code == 200
    assert canonical_list.json() == alias_list.json()
    _assert_no_alias_headers(canonical_list)
    _assert_alias_headers(alias_list)

    canonical_active = await async_client.get(f"{CANONICAL}/tasks/active/ocr", headers=headers)
    alias_active = await async_client.get(
        f"{ALIAS}/task-assignments/active/ocr", headers=headers
    )
    assert canonical_active.status_code == alias_active.status_code == 200
    assert canonical_active.json() == alias_active.json()
    _assert_no_alias_headers(canonical_active)
    _assert_alias_headers(alias_active)


@pytest.mark.asyncio
async def test_task_assignment_old_path_create_is_visible_canonically(async_client):
    _user, _tenant, headers = await _user_headers()
    provider = await _create_provider(async_client, headers)

    created = await async_client.post(
        f"{ALIAS}/task-assignments",
        headers=headers,
        json={"task_type": "nlp", "scope": "USER", "provider_id": provider["id"]},
    )
    assert created.status_code == 201, created.text
    _assert_alias_headers(created)

    canonical = await async_client.get(
        f"{CANONICAL}/tasks/{created.json()['id']}", headers=headers
    )
    assert canonical.status_code == 200, canonical.text
    assert canonical.json()["task_type"] == "nlp"
    _assert_no_alias_headers(canonical)


@pytest.mark.asyncio
async def test_anonymous_is_401_on_both(async_client):
    for path in (
        f"{CANONICAL}/providers",
        f"{ALIAS}/providers",
        f"{CANONICAL}/tasks",
        f"{ALIAS}/task-assignments",
    ):
        response = await async_client.get(path)
        assert response.status_code == 401, (path, response.text)
        assert response.headers.get("WWW-Authenticate") == "Bearer", path


@pytest.mark.asyncio
async def test_foreign_user_denial_is_identical_on_both_paths(async_client):
    _owner, _tenant, owner_headers = await _user_headers()
    provider = await _create_provider(async_client, owner_headers, name="Owner Provider")

    _stranger, _stranger_tenant, stranger_headers = await _user_headers()
    canonical = await async_client.get(
        f"{CANONICAL}/providers/{provider['id']}", headers=stranger_headers
    )
    alias = await async_client.get(
        f"{ALIAS}/providers/{provider['id']}", headers=stranger_headers
    )
    assert canonical.status_code == alias.status_code == 403
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


@pytest.mark.asyncio
async def test_foreign_tenant_denial_is_identical_and_system_admin_reads(
    async_client,
):
    tenant_a = await create_tenant("AI Parity A")
    tenant_b = await create_tenant("AI Parity B")
    admin_a = await create_user(role=Role.ADMIN, tenant_id=tenant_a)
    admin_b = await create_user(role=Role.ADMIN, tenant_id=tenant_b)
    sysadmin = await create_user(role=Role.SYSTEM_ADMIN, tenant_id=tenant_a)

    created = await async_client.post(
        f"{CANONICAL}/providers",
        headers=await auth_headers(admin_b, step_up=True),
        json={
            "name": "Tenant B Provider",
            "provider_type": "openai",
            "api_base": "https://api.example.com/v1",
            "scope": "TENANT",
            "tenant_id": str(tenant_b),
        },
    )
    assert created.status_code == 201, created.text
    provider_id = created.json()["id"]

    headers_a = await auth_headers(admin_a)
    canonical = await async_client.get(f"{CANONICAL}/providers/{provider_id}", headers=headers_a)
    alias = await async_client.get(f"{ALIAS}/providers/{provider_id}", headers=headers_a)
    assert canonical.status_code == alias.status_code == 403
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)

    sys_headers = await auth_headers(sysadmin)
    canonical_sys = await async_client.get(
        f"{CANONICAL}/providers/{provider_id}", headers=sys_headers
    )
    alias_sys = await async_client.get(f"{ALIAS}/providers/{provider_id}", headers=sys_headers)
    assert canonical_sys.status_code == alias_sys.status_code == 200
    assert canonical_sys.json() == alias_sys.json()


@pytest.mark.asyncio
async def test_public_preset_surface_stays_public_and_does_not_move(async_client):
    public = await async_client.get(f"{ALIAS}/provider-presets")
    assert public.status_code == 200, public.text
    assert "Deprecation" not in public.headers

    absent = await async_client.get(f"{CANONICAL}/provider-presets")
    assert absent.status_code == 404


def test_alias_and_canonical_share_policy_handler_and_inventory():
    inventory = load_inventory()
    entries = {entry["route"]: entry for entry in inventory["entries"]}
    endpoints = {route.key: route.endpoint for route in enumerate_routes(app)}

    for method, canonical, alias in PAIRS:
        canonical_key = f"{method} {canonical}"
        alias_key = f"{method} {alias}"
        assert entries[canonical_key]["route_class"] == RouteClass.SESSION.value, canonical_key
        assert entries[alias_key]["route_class"] == RouteClass.SESSION.value, alias_key
        assert endpoints[canonical_key] is endpoints[alias_key], (canonical_key, alias_key)

        canonical_policy = resolve_route_policy(method, canonical, RouteClass.SESSION)
        alias_policy = resolve_route_policy(method, alias, RouteClass.SESSION)
        assert canonical_policy is not None, canonical_key
        assert alias_policy is not None, alias_key
        assert canonical_policy.permission == alias_policy.permission, canonical_key
        assert canonical_policy.scope == alias_policy.scope, canonical_key

    preset_key = f"GET {ALIAS}/provider-presets"
    assert entries[preset_key]["route_class"] == RouteClass.PUBLIC.value


def test_openapi_marks_aliases_deprecated_with_unique_operation_ids():
    paths = app.openapi()["paths"]
    operation_ids: list[str] = []

    for method, canonical, alias in PAIRS:
        method_key = method.lower()
        assert canonical in paths, canonical
        assert alias in paths, alias
        canonical_operation = paths[canonical][method_key]
        alias_operation = paths[alias][method_key]
        assert "deprecated" not in canonical_operation, canonical
        assert alias_operation.get("deprecated") is True, alias
        operation_ids.append(canonical_operation["operationId"])
        operation_ids.append(alias_operation["operationId"])

    assert len(operation_ids) == len(set(operation_ids))
