"""Plan 89-4a (ADR-0084): canonical ``/chat`` + deprecated ``/ai-assistance``.

The same chat router is mounted twice inside ``session_gated_router`` — the
canonical ``/chat`` prefix and the deprecated ``/ai-assistance`` alias. The AI
tool catalog is canonical ``/tools/catalog`` with the old ``/ai-assistance/tools``
thin route alias. This suite asserts the parity contract the family gate relies
on: same status/body, same guard/policy, same hidden-404, unique operation ids,
and the exact deprecation headers on the alias only.
"""

from __future__ import annotations

import uuid

from app.api.v1.deprecations import DEPRECATION_HEADER, SUNSET_HEADER
from app.core.authz.policy import RouteClass
from app.core.authz.route_gate import enumerate_routes, load_inventory
from app.core.authz.route_policy import resolve_route_policy
from app.core.database import AsyncSessionLocal
from app.core.security import get_current_user
from app.main import app
from app.models.enums import Role
from app.models.fhir.patient import Patient
from app.schemas.user import TokenData
from app.services.chat.chat_session_service import ChatSessionService
from tests._auth_helpers import auth_headers, create_tenant, create_user

CANONICAL = "/api/v1/chat"
ALIAS = "/api/v1/ai-assistance"

#: Every canonical chat path with its deprecated alias counterpart.
CHAT_PAIRS = (
    ("POST", f"{CANONICAL}/assist", f"{ALIAS}/assist"),
    ("POST", f"{CANONICAL}/stream", f"{ALIAS}/stream"),
    ("GET", f"{CANONICAL}/sessions", f"{ALIAS}/sessions"),
    (
        "GET",
        f"{CANONICAL}/sessions/{{session_id}}/messages",
        f"{ALIAS}/sessions/{{session_id}}/messages",
    ),
    ("DELETE", f"{CANONICAL}/sessions/{{session_id}}", f"{ALIAS}/sessions/{{session_id}}"),
    ("PATCH", f"{CANONICAL}/sessions/{{session_id}}", f"{ALIAS}/sessions/{{session_id}}"),
    (
        "POST",
        f"{CANONICAL}/sessions/{{session_id}}/persona",
        f"{ALIAS}/sessions/{{session_id}}/persona",
    ),
    (
        "POST",
        f"{CANONICAL}/messages/{{message_id}}/edit",
        f"{ALIAS}/messages/{{message_id}}/edit",
    ),
    (
        "POST",
        f"{CANONICAL}/messages/{{message_id}}/regenerate",
        f"{ALIAS}/messages/{{message_id}}/regenerate",
    ),
    (
        "POST",
        f"{CANONICAL}/messages/{{message_id}}/select",
        f"{ALIAS}/messages/{{message_id}}/select",
    ),
    ("GET", f"{CANONICAL}/sessions/{{session_id}}/tree", f"{ALIAS}/sessions/{{session_id}}/tree"),
    (
        "POST",
        f"{CANONICAL}/sessions/{{session_id}}/tasks/{{proposal_id}}/resolve",
        f"{ALIAS}/sessions/{{session_id}}/tasks/{{proposal_id}}/resolve",
    ),
    (
        "POST",
        f"{CANONICAL}/sessions/{{session_id}}/resume",
        f"{ALIAS}/sessions/{{session_id}}/resume",
    ),
    ("POST", f"{CANONICAL}/transcribe", f"{ALIAS}/transcribe"),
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


async def _create_session(user, tenant_id, title: str = "Route parity"):
    async with AsyncSessionLocal() as db:
        return await ChatSessionService(db).create_session(user.id, tenant_id, title=title)


async def test_sessions_and_messages_match_on_both_prefixes(async_client):
    user, tenant_id, headers = await _user_headers()
    session = await _create_session(user, tenant_id)

    canonical = await async_client.get(f"{CANONICAL}/sessions", headers=headers)
    alias = await async_client.get(f"{ALIAS}/sessions", headers=headers)
    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)

    canonical_messages = await async_client.get(
        f"{CANONICAL}/sessions/{session.id}/messages", headers=headers
    )
    alias_messages = await async_client.get(
        f"{ALIAS}/sessions/{session.id}/messages", headers=headers
    )
    assert canonical_messages.status_code == alias_messages.status_code == 200
    assert canonical_messages.json() == alias_messages.json() == []

    canonical_rename = await async_client.patch(
        f"{CANONICAL}/sessions/{session.id}", headers=headers, json={"title": "Parity"}
    )
    alias_rename = await async_client.patch(
        f"{ALIAS}/sessions/{session.id}", headers=headers, json={"title": "Parity"}
    )
    assert canonical_rename.status_code == alias_rename.status_code == 200
    assert canonical_rename.json() == alias_rename.json()
    _assert_no_alias_headers(canonical_rename)
    _assert_alias_headers(alias_rename)


async def test_anonymous_is_401_on_both(async_client):
    canonical = await async_client.get(f"{CANONICAL}/sessions")
    alias = await async_client.get(f"{ALIAS}/sessions")
    assert canonical.status_code == alias.status_code == 401
    assert canonical.headers.get("WWW-Authenticate") == "Bearer"
    assert alias.headers.get("WWW-Authenticate") == "Bearer"


async def test_missing_ai_permission_is_403_on_both(async_client):
    """A verified principal without ``ai:use`` is refused identically.

    A scoped personal-access-token principal carries its own permission list;
    an empty list is the "authenticated but not granted" case the route policy
    must deny on both paths.
    """
    tenant_id = await create_tenant()
    user = await create_user(role=Role.USER, tenant_id=tenant_id)
    principal = TokenData(
        user_id=user.id,
        tenant_id=tenant_id,
        role=Role.USER.value,
        pat_id="pat-plan-89-4a",
        pat_permissions=[],
    )
    app.dependency_overrides[get_current_user] = lambda: principal
    try:
        canonical = await async_client.get(f"{CANONICAL}/sessions")
        alias = await async_client.get(f"{ALIAS}/sessions")
        assert canonical.status_code == alias.status_code == 403
        assert canonical.headers.get("X-Authz-Denied") == "1"
        assert alias.headers.get("X-Authz-Denied") == "1"
    finally:
        app.dependency_overrides = {}


async def test_missing_patient_grant_is_403_on_both(async_client):
    """A valid session with no care-team grant for the bound patient is 403."""
    tenant_id = await create_tenant()
    owner = await create_user(role=Role.USER, tenant_id=tenant_id)
    stranger = await create_user(role=Role.USER, tenant_id=tenant_id)
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner.id,
                name={"family": "Grant", "given": ["Missing"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()
    headers = await auth_headers(stranger)
    body = {
        "task_type": "chat",
        "user_input": "hi",
        "context": {"patient_id": str(patient_id)},
    }

    canonical = await async_client.post(f"{CANONICAL}/assist", headers=headers, json=body)
    alias = await async_client.post(f"{ALIAS}/assist", headers=headers, json=body)
    assert canonical.status_code == alias.status_code == 403
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


async def test_foreign_session_is_hidden_404_on_both(async_client):
    tenant_id = await create_tenant()
    owner = await create_user(role=Role.USER, tenant_id=tenant_id)
    stranger = await create_user(role=Role.USER, tenant_id=tenant_id)
    session = await _create_session(owner, tenant_id)
    headers = await auth_headers(stranger)

    canonical = await async_client.patch(
        f"{CANONICAL}/sessions/{session.id}", headers=headers, json={"title": "Nope"}
    )
    alias = await async_client.patch(
        f"{ALIAS}/sessions/{session.id}", headers=headers, json={"title": "Nope"}
    )
    assert canonical.status_code == alias.status_code == 404
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


async def test_tools_catalog_matches_the_alias_and_carries_headers(async_client):
    user, tenant_id, headers = await _user_headers()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=user.id,
                name={"family": "Parity", "given": ["Tool"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()

    canonical = await async_client.get(
        f"/api/v1/tools/catalog?patient_id={patient_id}", headers=headers
    )
    alias = await async_client.get(
        f"{ALIAS}/tools?patient_id={patient_id}", headers=headers
    )
    assert canonical.status_code == alias.status_code == 200
    assert canonical.json() == alias.json()
    _assert_no_alias_headers(canonical)
    _assert_alias_headers(alias)


def test_canonical_and_alias_resolve_to_the_same_route_policy():
    inventory = load_inventory()
    classes = {entry["route"]: entry["route_class"] for entry in inventory["entries"]}
    for method, canonical, alias in CHAT_PAIRS:
        canonical_key = f"{method} {canonical}"
        alias_key = f"{method} {alias}"
        assert classes.get(canonical_key) == RouteClass.SESSION.value, canonical_key
        assert classes.get(alias_key) == RouteClass.SESSION.value, alias_key
        canonical_policy = resolve_route_policy(method, canonical, RouteClass.SESSION)
        alias_policy = resolve_route_policy(method, alias, RouteClass.SESSION)
        assert canonical_policy is not None, canonical_key
        assert alias_policy is not None, alias_key
        assert canonical_policy.permission == alias_policy.permission, canonical_key
        assert canonical_policy.scope == alias_policy.scope, canonical_key

    # The tool catalog is user-scope and resolves exactly like the alias.
    assert classes["GET /api/v1/tools/catalog"] == RouteClass.SESSION.value
    canonical_tools = resolve_route_policy(
        "GET", "/api/v1/tools/catalog", RouteClass.SESSION
    )
    alias_tools = resolve_route_policy(
        "GET", f"{ALIAS}/tools", RouteClass.SESSION
    )
    assert canonical_tools is not None and alias_tools is not None
    assert canonical_tools.permission == alias_tools.permission
    assert canonical_tools.scope == alias_tools.scope


def test_canonical_and_alias_routes_are_live():
    keys = {route.key for route in enumerate_routes(app)}
    for method, canonical, alias in CHAT_PAIRS:
        assert f"{method} {canonical}" in keys, canonical
        assert f"{method} {alias}" in keys, alias
    assert "GET /api/v1/tools/catalog" in keys
    assert f"GET {ALIAS}/tools" in keys


def test_operation_ids_are_unique_and_the_alias_is_deprecated():
    schema = app.openapi()
    paths = schema["paths"]
    operation_ids: list[str] = []
    for method, canonical, alias in CHAT_PAIRS:
        for path in (canonical, alias):
            operation_ids.append(paths[path][method.lower()]["operationId"])
    operation_ids.append(paths["/api/v1/tools/catalog"]["get"]["operationId"])
    operation_ids.append(paths[f"{ALIAS}/tools"]["get"]["operationId"])
    assert len(operation_ids) == len(set(operation_ids))

    canonical = paths[f"{CANONICAL}/sessions"]["get"]
    alias = paths[f"{ALIAS}/sessions"]["get"]
    assert canonical.get("deprecated") is not True
    assert alias.get("deprecated") is True
    assert canonical["operationId"] != alias["operationId"]

    tools = paths["/api/v1/tools/catalog"]["get"]
    tools_alias = paths[f"{ALIAS}/tools"]["get"]
    assert tools.get("deprecated") is not True
    assert tools_alias.get("deprecated") is True
    assert tools["operationId"] != tools_alias["operationId"]


def test_this_slice_does_not_move_ai_config_or_users():
    paths = app.openapi()["paths"]
    assert "/api/v1/ai-config/providers" in paths
    assert "/api/v1/users" in paths
    assert "/api/v1/chat/providers" not in paths
