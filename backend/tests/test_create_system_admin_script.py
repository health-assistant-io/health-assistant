"""Regression tests for backend/scripts/create_system_admin.py under RLS."""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import tenant_context
from app.core.config import settings
from app.models.enums import Role
from app.models.user_model import UserModel
from tests._auth_helpers import create_tenant, create_user
from tests._db_roles import APP_ROLE, db_url

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT_PATH = BACKEND / "scripts" / "create_system_admin.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("create_system_admin_script_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def app_role_session_factory(monkeypatch):
    module = _load_script()
    engine = create_async_engine(db_url(settings.POSTGRES_DB, role=APP_ROLE), poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(module, "AsyncSessionLocal", factory)
    monkeypatch.setattr(module, "engine", engine)
    return module, factory


@pytest.mark.asyncio
async def test_script_promotes_existing_user_under_app_role_rls(app_role_session_factory):
    module, _ = app_role_session_factory
    tenant_id = await create_tenant()
    email = f"script-promote-{uuid.uuid4().hex[:8]}@example.com"
    existing = await create_user(role=Role.USER, tenant_id=tenant_id, email=email, unique=False)
    prior_hash = existing.password_hash

    ok = await module.create_system_admin(email, "unused-password-123")
    assert ok is True

    with tenant_context.system_scope():
        async with module.AsyncSessionLocal() as session:
            row = await session.scalar(select(UserModel).where(UserModel.email == email))
            assert row is not None
            assert row.role == Role.SYSTEM_ADMIN
            assert row.password_hash == prior_hash
            assert row.tenant_id == tenant_id
            assert int(row.token_version) >= 2


@pytest.mark.asyncio
async def test_script_creates_new_system_admin_under_app_role_rls(app_role_session_factory):
    module, _ = app_role_session_factory
    email = f"script-create-{uuid.uuid4().hex[:8]}@example.com"

    ok = await module.create_system_admin(email, "strong-password-123")
    assert ok is True

    again = await module.create_system_admin(email, "strong-password-123")
    assert again is True

    with tenant_context.system_scope():
        async with module.AsyncSessionLocal() as session:
            rows = list(
                (await session.scalars(select(UserModel).where(UserModel.email == email))).all()
            )
            assert len(rows) == 1
            assert rows[0].role == Role.SYSTEM_ADMIN
