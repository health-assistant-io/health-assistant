"""Narrow UX remediation authorization contracts (0021 W2 / HITL-UX-07/09)."""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints.ai_pricing import (
    _require_admin,
    _resolve_scope,
    _target_tenant,
)
from app.models.enums import Role
from app.schemas.user import TokenData


def _token(role: str, tenant_id: uuid.UUID, **extra) -> TokenData:
    return TokenData(user_id=uuid.uuid4(), role=role, tenant_id=tenant_id, **extra)


TENANT = uuid.uuid4()
OTHER = uuid.uuid4()


def test_tenant_admin_remains_tenant_scoped() -> None:
    user = _token(Role.ADMIN.value, TENANT)
    assert _target_tenant(user, None) == TENANT
    with pytest.raises(HTTPException) as exc:
        _target_tenant(user, OTHER)
    assert exc.value.status_code == 403


def test_scoped_system_admin_pat_cannot_reach_another_tenant() -> None:
    user = _token(Role.SYSTEM_ADMIN.value, TENANT, pat_id="pat-1")
    assert _target_tenant(user, None) == TENANT
    with pytest.raises(HTTPException) as exc:
        _target_tenant(user, OTHER)
    assert exc.value.status_code == 403


def test_unscoped_human_system_admin_can_target_another_tenant() -> None:
    user = _token(Role.SYSTEM_ADMIN.value, TENANT)
    assert _target_tenant(user, OTHER) == OTHER


def test_integration_principal_cannot_reach_another_tenant() -> None:
    user = _token(Role.SYSTEM_ADMIN.value, TENANT, integration_principal_id="ip-1")
    assert _target_tenant(user, None) == TENANT
    with pytest.raises(HTTPException) as exc:
        _target_tenant(user, OTHER)
    assert exc.value.status_code == 403


def test_switched_system_admin_is_confined_to_active_tenant() -> None:
    user = _token(Role.SYSTEM_ADMIN.value, TENANT, switched=True)
    assert _target_tenant(user, None) == TENANT
    with pytest.raises(HTTPException) as exc:
        _target_tenant(user, OTHER)
    assert exc.value.status_code == 403


def test_non_admin_is_refused() -> None:
    with pytest.raises(HTTPException) as exc:
        _require_admin(_token(Role.USER.value, TENANT))
    assert exc.value.status_code == 403


async def test_validation_error_never_echoes_submitted_input() -> None:
    import json

    from fastapi.exceptions import RequestValidationError

    from app.main import request_validation_exception_handler

    exc = RequestValidationError(
        [
            {
                "loc": ("body", "password"),
                "msg": "String should have at least 8 characters",
                "type": "string_too_short",
                "input": "super-secret-password",
                "ctx": {"min_length": 8},
            }
        ]
    )
    response = await request_validation_exception_handler(None, exc)  # type: ignore[arg-type]
    assert response.status_code == 422
    body = json.loads(response.body)
    assert body["detail"][0]["loc"] == ["body", "password"]
    assert "super-secret-password" not in json.dumps(body)
    assert "input" not in body["detail"][0]


async def test_validation_error_redacts_interpolated_input() -> None:
    import json

    from fastapi.exceptions import RequestValidationError

    from app.main import request_validation_exception_handler

    exc = RequestValidationError(
        [
            {
                "loc": ("body", "note"),
                "msg": "bad value 'secret-patient-note'",
                "type": "value_error",
                "input": "secret-patient-note",
            }
        ]
    )
    response = await request_validation_exception_handler(None, exc)  # type: ignore[arg-type]
    body = json.loads(response.body)
    assert "secret-patient-note" not in json.dumps(body)
    assert body["detail"][0]["msg"] == "Invalid value"


def test_global_scope_requires_unscoped_human_system_admin() -> None:
    human = _token(Role.SYSTEM_ADMIN.value, TENANT)
    assert _resolve_scope(human, "global", None) == ("global", None)

    for user in (
        _token(Role.ADMIN.value, TENANT),
        _token(Role.USER.value, TENANT),
        _token(Role.SYSTEM_ADMIN.value, TENANT, pat_id="pat-1"),
        _token(Role.SYSTEM_ADMIN.value, TENANT, integration_principal_id="ip-1"),
        _token(Role.SYSTEM_ADMIN.value, TENANT, switched=True),
    ):
        with pytest.raises(HTTPException) as exc:
            _resolve_scope(user, "global", None)
        assert exc.value.status_code == 403


def test_global_scope_rejects_conflicting_tenant_and_unknown_scope() -> None:
    human = _token(Role.SYSTEM_ADMIN.value, TENANT)
    with pytest.raises(HTTPException) as exc:
        _resolve_scope(human, "global", OTHER)
    assert exc.value.status_code == 422
    with pytest.raises(HTTPException) as exc:
        _resolve_scope(human, "world", None)
    assert exc.value.status_code == 422


def test_tenant_scope_stays_tenant_filtered() -> None:
    admin = _token(Role.ADMIN.value, TENANT)
    assert _resolve_scope(admin, None, None) == ("tenant", TENANT)
    assert _resolve_scope(admin, "tenant", TENANT) == ("tenant", TENANT)
    with pytest.raises(HTTPException) as exc:
        _resolve_scope(admin, "tenant", OTHER)
    assert exc.value.status_code == 403


def test_scoped_system_admin_pat_cannot_pass_scope_global_or_foreign_tenant() -> None:
    pat = _token(Role.SYSTEM_ADMIN.value, TENANT, pat_id="pat-1")
    with pytest.raises(HTTPException) as exc:
        _resolve_scope(pat, "global", None)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        _resolve_scope(pat, "tenant", OTHER)
    assert exc.value.status_code == 403
