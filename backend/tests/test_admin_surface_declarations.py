"""Conformance for the aligned health admin-surface declarations (plan 88/89).

The family gate (``scripts/check-admin-surface.py``) proves the shared contract
and the generated route manifest agree. This product test proves the
health-specific half the JSON gate cannot: each declaration maps to the
route/handler that actually enforces it. It is deliberately pure (no DB and no
HTTP) so it pins the authority boundary the handler owns without re-testing the
framework.

Covered here (both referenced by ``handler_test`` in the declaration):

* ``app.data`` — ``_target_tenant`` is the tenant/system authority behind the
  Data & Cost page's AI usage/pricing API.
* ``ai.tasks`` / ``tools.agent`` — ``check_scope_access`` is the tenant/system/
  user authority behind the AI-config mutations.
* ``app.anatomy_atlas`` — the route gate resolves ``catalog:read`` at ``GRANT``;
  the catalog access policy owns the row-level write authority.
* Step-up honesty: ``tools.personas`` is ``mechanism`` (it calls
  ``step_up.enforce``); ``ai.tasks`` is a dated ``delta`` until ai-config
  mutations get an existing ``StepUpAction``.
* The API-surface ``app.data`` row is ``n/a`` (no separate app.data API path).
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints.ai_pricing import _target_tenant
from app.core.authz import route_policy
from app.core.authz.permissions import Permission
from app.core.authz.scope_checks import (
    check_requested_scope,
    check_scope_access,
)
from app.core.authz.scopes import AccessScope
from app.models.ai_provider_model import AIScope
from app.models.enums import Role
from app.schemas.user import TokenData

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "admin-surface.json"
API_CONTRACT = REPO_ROOT / "contracts" / "api-surface.json"
PRODUCT = "health-assistant/core"


def _contract() -> dict:
    return json.loads(CONTRACT.read_text(encoding="utf-8"))


def _resource_config(resource_id: str) -> tuple[dict, dict]:
    payload = _contract()
    resource = next(r for r in payload["resources"] if r["id"] == resource_id)
    return resource, resource["product_configs"][PRODUCT]


def _effective_read_permission(resource: dict, config: dict) -> str:
    baseline = (
        (resource.get("baseline") or {}).get("permission") or {}
    ).get("permission_catalog") or {}
    override = (
        (config.get("permission") or {}).get("permission_catalog") or {}
    )
    return override.get("read", baseline.get("read"))


def _token(role: str, tenant_id: uuid.UUID | None = None,
           user_id: uuid.UUID | None = None) -> TokenData:
    owner = user_id or uuid.uuid4()
    return TokenData(
        user_id=owner,
        tenant_id=tenant_id or uuid.uuid4(),
        role=role,
        sub=str(owner),
    )


# ---------------------------------------------------------------------------
# Contract declarations
# ---------------------------------------------------------------------------

ALIGNED = {
    "app.data": ("ai:config_read", ["system", "tenant"]),
    "app.storage": ("settings:read", ["system"]),
    "ai.tasks": ("ai:config_read", ["system", "tenant", "user"]),
    "tools.agent": ("ai:config_read", ["system", "tenant"]),
    "app.anatomy_atlas": ("catalog:read", ["system"]),
}


def test_the_five_rows_are_aligned_with_the_real_permission_and_scopes():
    for resource_id, (permission, scopes) in ALIGNED.items():
        resource, config = _resource_config(resource_id)
        assert config["adoption"]["status"] == "aligned", resource_id
        assert config["scopes"] == scopes, resource_id
        assert _effective_read_permission(resource, config) == permission, resource_id


def test_handler_authoritative_rows_name_this_test_file():
    for resource_id in ("app.data", "ai.tasks", "tools.agent", "app.anatomy_atlas"):
        _, config = _resource_config(resource_id)
        assert config.get("handler_authoritative") is True, resource_id
        assert config.get("handler_test", "").startswith(
            "backend/tests/test_admin_surface_declarations.py::"
        ), resource_id


def test_data_cost_ui_routes_match_the_shipped_pages():
    _, config = _resource_config("app.data")
    assert config["ui_routes"] == {
        "system": "/admin/system/data-cost",
        "tenant": "/admin/tenant/data-cost",
    }
    assert config["route_floor"] == {"system": "own", "tenant": "own"}


def test_tools_agent_declares_the_tenant_tools_page():
    _, config = _resource_config("tools.agent")
    assert config["ui_routes"] == {
        "system": "/admin/system/tools",
        "tenant": "/admin/tenant/tools",
    }
    assert config["route_floor"] == {"system": "own", "tenant": "own"}


# ---------------------------------------------------------------------------
# Handler authority (the behaviour the declaration points at)
# ---------------------------------------------------------------------------


def test_data_cost_handler_authority():
    tenant = uuid.uuid4()
    other = uuid.uuid4()
    admin = _token(Role.ADMIN.value, tenant_id=tenant)
    assert _target_tenant(admin, None) == tenant
    assert _target_tenant(admin, tenant) == tenant

    with pytest.raises(HTTPException) as cross:
        _target_tenant(admin, other)
    assert cross.value.status_code == 403

    with pytest.raises(HTTPException):
        _target_tenant(_token(Role.USER.value, tenant_id=tenant), None)

    sysadmin = _token(Role.SYSTEM_ADMIN.value)
    assert _target_tenant(sysadmin, other) == other


def test_ai_task_handler_scope():
    tenant = uuid.uuid4()
    other = uuid.uuid4()
    user_id = uuid.uuid4()
    admin = _token(Role.ADMIN.value, tenant_id=tenant, user_id=user_id)

    check_scope_access(AIScope.TENANT, admin, tenant_id=tenant)
    with pytest.raises(HTTPException):
        check_scope_access(AIScope.TENANT, admin, tenant_id=other)
    with pytest.raises(HTTPException):
        check_scope_access(AIScope.SYSTEM, admin)

    sysadmin = _token(Role.SYSTEM_ADMIN.value)
    check_scope_access(AIScope.SYSTEM, sysadmin)
    check_requested_scope(sysadmin, tenant_id=other)

    with pytest.raises(HTTPException):
        check_requested_scope(admin, tenant_id=other)

    user = _token(Role.USER.value, tenant_id=tenant, user_id=user_id)
    check_scope_access(AIScope.USER, user, user_id=user_id)
    with pytest.raises(HTTPException):
        check_scope_access(AIScope.USER, user, user_id=uuid.uuid4())


def test_agent_settings_handler_scope():
    tenant = uuid.uuid4()
    other = uuid.uuid4()
    admin = _token(Role.ADMIN.value, tenant_id=tenant)
    check_scope_access(AIScope.TENANT, admin, tenant_id=tenant)
    with pytest.raises(HTTPException):
        check_scope_access(AIScope.TENANT, admin, tenant_id=other)
    with pytest.raises(HTTPException):
        check_scope_access(AIScope.SYSTEM, admin)
    check_scope_access(AIScope.SYSTEM, _token(Role.SYSTEM_ADMIN.value))


def test_anatomy_catalog_authority():
    read = route_policy.resolve_route_policy("GET", "/api/v1/anatomy", "session")
    assert read is not None
    assert read.permission is Permission.CATALOG_READ
    assert read.scope is AccessScope.GRANT

    write = route_policy.resolve_route_policy("POST", "/api/v1/anatomy", "session")
    assert write is not None
    assert write.permission is Permission.CATALOG_CREATE
    assert write.scope is AccessScope.GRANT


# ---------------------------------------------------------------------------
# Step-up honesty
# ---------------------------------------------------------------------------


def test_step_up_modes_match_wired_enforcement():
    _, tasks = _resource_config("ai.tasks")
    step_up = tasks["safety"]["step_up"]
    assert step_up["mode"] == "delta"
    assert step_up["owner"] == "health"
    assert step_up["reason"].strip()
    assert date.fromisoformat(step_up["expiry"]) >= date.today()

    _, personas = _resource_config("tools.personas")
    persona_step_up = personas["safety"]["step_up"]
    assert persona_step_up["mode"] == "mechanism"
    assert persona_step_up["test"] == (
        "backend/tests/test_step_up.py::test_persona_admin_is_its_own_step_up_action"
    )

    for resource_id in ("app.users", "app.audit"):
        _, config = _resource_config(resource_id)
        assert config["safety"]["step_up"]["mode"] == "mechanism"


# ---------------------------------------------------------------------------
# API-surface companion decision
# ---------------------------------------------------------------------------


def test_api_surface_app_data_is_n_a():
    payload = json.loads(API_CONTRACT.read_text(encoding="utf-8"))
    row = payload["products"][PRODUCT]["resources"]["app.data"]
    assert row["status"] == "n/a"
    assert "/admin/system/data-cost" in row["reason"]
    assert "/api/v1/ai/usage/costs" in row["reason"]
