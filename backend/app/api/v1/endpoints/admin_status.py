"""Minimal operator status facts for the system admin surface (C4.6/C4.7).

Read-only and deliberately small: database/migration head, queue depth,
backup health (last-success age), storage bytes and the in-process 5xx rate.
This is an ops baseline, not a business dashboard — there is no frontend page.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

import anyio
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.metrics import error_rate_stats
from app.core.redis import redis_client
from app.core.security import RoleChecker
from app.models.enums import Role
from app.schemas.user import TokenData
from app.services.ops.backup_monitor import (
    backup_configured,
    evaluate_backup_health,
    load_backup_runs,
    scheduler_installed,
)

router = APIRouter(prefix="/admin/system", tags=["admin"])

_BACKEND_ROOT = Path(__file__).resolve().parents[4]


class MigrationStatusOut(BaseModel):
    current: str | None = None
    head: str | None = None
    up_to_date: bool | None = None


class DatabaseStatusOut(BaseModel):
    connected: bool
    size_bytes: int | None = None
    migration: MigrationStatusOut


class QueueStatusOut(BaseModel):
    backlog: int | None = None


class BackupStatusOut(BaseModel):
    status: str
    last_success_at: datetime | None = None
    last_success_age_seconds: int | None = None
    scheduler_installed: bool
    configured: bool | None = None


class StorageUsageOut(BaseModel):
    database_bytes: int | None = None
    uploads_bytes: int | None = None


class HttpStatusOut(BaseModel):
    five_xx_rate: float
    window_seconds: int
    sampled_requests: int


class AdminStatusOut(BaseModel):
    database: DatabaseStatusOut
    queue: QueueStatusOut
    backup: BackupStatusOut
    storage: StorageUsageOut
    http: HttpStatusOut


async def _scalar(db: AsyncSession, statement: str) -> object | None:
    """One scalar, with a rollback so a missing table cannot poison the request."""
    try:
        return (await db.execute(text(statement))).scalar()
    except SQLAlchemyError:
        await db.rollback()
        return None


def _migration_head() -> str | None:
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        config = Config(str(_BACKEND_ROOT / "alembic.ini"))
        return ScriptDirectory.from_config(config).get_current_head()
    except Exception:
        return None


def _dir_bytes(root: str) -> int | None:
    path = Path(root)
    if not path.is_dir():
        return None
    total = 0
    try:
        for base, _dirs, files in os.walk(path):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(base, name))
                except OSError:
                    continue
    except OSError:
        return None
    return total


@router.get("/status", response_model=AdminStatusOut)
async def get_admin_status(
    current_user: TokenData = Depends(RoleChecker([Role.SYSTEM_ADMIN])),  # noqa: B008
    db: AsyncSession = Depends(get_db),
) -> AdminStatusOut:
    """The operator facts (SYSTEM_ADMIN only; redacted, no PHI)."""
    del current_user  # the dependency is the authorization gate

    connected = await _scalar(db, "SELECT 1") is not None
    current_revision = await _scalar(db, "SELECT version_num FROM alembic_version")
    head_revision = _migration_head()
    database_bytes = await _scalar(db, "SELECT pg_database_size(current_database())")

    try:
        backlog = int(await redis_client.llen("celery"))
    except Exception:
        backlog = None

    runs = await load_backup_runs(db)
    configured = backup_configured()
    scheduler_on = scheduler_installed()
    health = evaluate_backup_health(runs, configured=configured, scheduler_installed=scheduler_on)

    uploads_root = settings.HA_OBJECT_STORAGE_LOCAL_ROOT or settings.HA_UPLOAD_DIR
    uploads_bytes = await anyio.to_thread.run_sync(_dir_bytes, uploads_root)

    rate, sampled = error_rate_stats()
    return AdminStatusOut(
        database=DatabaseStatusOut(
            connected=connected,
            size_bytes=int(database_bytes) if database_bytes is not None else None,
            migration=MigrationStatusOut(
                current=str(current_revision) if current_revision is not None else None,
                head=head_revision,
                up_to_date=(
                    str(current_revision) == head_revision
                    if current_revision is not None and head_revision is not None
                    else None
                ),
            ),
        ),
        queue=QueueStatusOut(backlog=backlog),
        backup=BackupStatusOut(
            status=health.status,
            last_success_at=health.last_success_at,
            last_success_age_seconds=health.last_success_age_seconds,
            scheduler_installed=scheduler_on,
            configured=configured,
        ),
        storage=StorageUsageOut(
            database_bytes=int(database_bytes) if database_bytes is not None else None,
            uploads_bytes=uploads_bytes,
        ),
        http=HttpStatusOut(
            five_xx_rate=round(rate, 4),
            window_seconds=300,
            sampled_requests=sampled,
        ),
    )
