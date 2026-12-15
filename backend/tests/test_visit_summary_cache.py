"""W3.0.13 / W3.4 — the visit-summary cache key, watermark and retention.

A cached artifact is served only while it is younger than 24 hours and no
newer ``summary_dirty_at`` watermark exists. The key includes ``since`` and
``format``, grant transitions invalidate the patient's rows, and both tables
are tenant-RLS scoped.
"""

from __future__ import annotations

import datetime as dt
import uuid

import psycopg2
import pytest_asyncio
from sqlalchemy import func, select, text

from app.core.config import settings
from app.core.data_lifecycle import LifecycleClass
from app.core.database import AsyncSessionLocal
from app.models.biomarker_model import BiomarkerDefinition
from app.models.enums import CatalogScope
from app.models.fhir.patient import Observation, Patient
from app.models.patient_access_grant import (
    GrantPermission,
    GrantSource,
    GrantStatus,
    PatientAccessGrant,
)
from app.models.tenant_model import TenantModel
from app.models.user_model import UserModel
from app.models.visit_summary import PatientSummaryState, VisitSummaryCache
from app.schemas.user import TokenData
from app.services.auth.patient_grants import create_grant, expire_due_grants
from app.services.clinical import visit_summary_renderer
from app.services.clinical.visit_summary_service import (
    get_cached_summary,
    get_or_render_visit_summary,
    invalidate_visit_summary_cache,
    mark_summary_dirty,
    prune_expired_summary_cache,
    store_cached_summary,
)
from app.services.data_lifecycle.retention_service import effective_policy
from tests._db_roles import APP_ROLE, app_role_password

SINCE = dt.date(2026, 1, 1)


def _ts(day: int = 12) -> dt.datetime:
    return dt.datetime(2026, 11, day, 9, tzinfo=dt.UTC)


@pytest_asyncio.fixture
async def ctx():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    manager_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="SummaryCache", slug=f"sc-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add_all(
            [
                UserModel(
                    id=owner_id,
                    email=f"sc-{owner_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="USER",
                ),
                UserModel(
                    id=admin_id,
                    email=f"sc-{admin_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="ADMIN",
                ),
                UserModel(
                    id=manager_id,
                    email=f"sc-{manager_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="MANAGER",
                ),
            ]
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Cache", "given": ["Patient"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            Observation(
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={"text": "Ferritin"},
                subject={"reference": f"Patient/{patient_id}"},
                effective_datetime=_ts(),
                value_quantity={"value": 62.0, "unit": "ng/mL"},
            )
        )
        await db.commit()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "admin_id": admin_id,
        "manager_id": manager_id,
        "patient_id": patient_id,
    }


async def _cache_rows(tenant_id, patient_id):
    async with AsyncSessionLocal() as db:
        return (
            (
                await db.execute(
                    select(VisitSummaryCache).where(
                        VisitSummaryCache.tenant_id == tenant_id,
                        VisitSummaryCache.patient_id == patient_id,
                    )
                )
            )
            .scalars()
            .all()
        )


async def test_cache_key_changes_with_since(ctx):
    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=dt.date(2026, 1, 1),
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=dt.date(2026, 6, 1),
        )
        await db.commit()
    rows = await _cache_rows(ctx["tenant_id"], ctx["patient_id"])
    assert {row.since for row in rows} == {dt.date(2026, 1, 1), dt.date(2026, 6, 1)}


async def test_cache_hit_skips_render_until_watermark_moves(ctx, monkeypatch):
    calls = {"n": 0}
    real_html = visit_summary_renderer.render_summary_html

    def counting_html(payload):
        calls["n"] += 1
        return real_html(payload)

    monkeypatch.setattr(visit_summary_renderer, "render_summary_html", counting_html)

    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
    assert calls["n"] == 1

    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
    assert calls["n"] == 1

    async with AsyncSessionLocal() as db:
        await mark_summary_dirty(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            now=dt.datetime.now(dt.UTC) + dt.timedelta(seconds=1),
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
    assert calls["n"] == 2


async def test_stale_row_regenerates_and_retention_deletes(ctx, monkeypatch):
    calls = {"n": 0}
    real_html = visit_summary_renderer.render_summary_html

    def counting_html(payload):
        calls["n"] += 1
        return real_html(payload)

    monkeypatch.setattr(visit_summary_renderer, "render_summary_html", counting_html)

    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
        row = (
            await db.execute(
                select(VisitSummaryCache).where(
                    VisitSummaryCache.tenant_id == ctx["tenant_id"],
                    VisitSummaryCache.patient_id == ctx["patient_id"],
                )
            )
        ).scalar_one()
        earlier = row.cached_at - dt.timedelta(minutes=5)
        row.cached_at = earlier
        await db.commit()

    async with AsyncSessionLocal() as db:
        await mark_summary_dirty(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            now=earlier + dt.timedelta(seconds=1),
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
    assert calls["n"] == 2

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(VisitSummaryCache).where(
                    VisitSummaryCache.tenant_id == ctx["tenant_id"],
                    VisitSummaryCache.patient_id == ctx["patient_id"],
                )
            )
        ).scalar_one()
        row.cached_at = dt.datetime.now(dt.UTC) - dt.timedelta(hours=25)
        await db.commit()

    async with AsyncSessionLocal() as db:
        pruned = await prune_expired_summary_cache(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"]
        )
        await db.commit()
    assert pruned == 1
    assert await _cache_rows(ctx["tenant_id"], ctx["patient_id"]) == []


async def test_grant_expiry_invalidates_the_cache(ctx):
    async with AsyncSessionLocal() as db:
        await store_cached_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=SINCE,
            render_format="html",
            content="<html>cached</html>",
        )
        db.add(
            PatientAccessGrant(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_id"],
                grantee_user_id=ctx["owner_id"],
                permission=GrantPermission.READ,
                source=GrantSource.CARE_TEAM,
                status=GrantStatus.ACTIVE,
                expires_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1),
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        expired = await expire_due_grants(db)
        assert expired == 1
    assert await _cache_rows(ctx["tenant_id"], ctx["patient_id"]) == []


async def test_invalidate_visit_summary_cache_clears_rows(ctx):
    async with AsyncSessionLocal() as db:
        await store_cached_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=SINCE,
            render_format="html",
            content="<html>cached</html>",
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        removed = await invalidate_visit_summary_cache(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"]
        )
        await db.commit()
    assert removed == 1
    assert await _cache_rows(ctx["tenant_id"], ctx["patient_id"]) == []


async def test_tenant_scoping_and_rls_are_active(ctx):
    async with AsyncSessionLocal() as db:
        await store_cached_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=SINCE,
            render_format="html",
            content="<html>cached</html>",
        )
        await mark_summary_dirty(db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"])
        await db.commit()

    async with AsyncSessionLocal() as db:
        foreign = await get_cached_summary(
            db,
            tenant_id=uuid.uuid4(),
            patient_id=ctx["patient_id"],
            since=SINCE,
        )
    assert foreign is None

    async with AsyncSessionLocal() as db:
        rls = (
            await db.execute(
                text(
                    "SELECT relname, relrowsecurity FROM pg_class "
                    "WHERE relname IN ('patient_summary_state', 'visit_summary_cache')"
                )
            )
        ).all()
        policies = (
            await db.execute(
                text(
                    "SELECT tablename, policyname FROM pg_policies "
                    "WHERE tablename IN ('patient_summary_state', 'visit_summary_cache')"
                )
            )
        ).all()
        state_count = (
            await db.execute(select(func.count()).select_from(PatientSummaryState))
        ).scalar_one()
    assert {row[0] for row in rls} == {"patient_summary_state", "visit_summary_cache"}
    assert all(row[1] is True for row in rls)
    assert {row[0] for row in policies} == {"patient_summary_state", "visit_summary_cache"}
    assert state_count >= 1


async def test_app_role_rls_blocks_cross_tenant_select_and_delete(ctx):
    async with AsyncSessionLocal() as db:
        await store_cached_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=SINCE,
            render_format="html",
            content="<html>private</html>",
        )
        await mark_summary_dirty(db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"])
        await db.commit()

    other_tenant = uuid.uuid4()
    conn = psycopg2.connect(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        user=APP_ROLE,
        password=app_role_password(),
        dbname=settings.POSTGRES_DB,
    )
    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL app.tenant_id = %s", (str(other_tenant),))
            cur.execute(
                "SELECT count(*) FROM visit_summary_cache WHERE tenant_id = %s",
                (ctx["tenant_id"],),
            )
            assert cur.fetchone()[0] == 0
            cur.execute(
                "DELETE FROM visit_summary_cache WHERE tenant_id = %s",
                (ctx["tenant_id"],),
            )
            assert cur.rowcount == 0
            cur.execute(
                "SELECT count(*) FROM patient_summary_state WHERE tenant_id = %s",
                (ctx["tenant_id"],),
            )
            assert cur.fetchone()[0] == 0
        conn.commit()
    finally:
        conn.close()

    assert len(await _cache_rows(ctx["tenant_id"], ctx["patient_id"])) == 1


async def test_reference_range_edit_regenerates_the_next_summary(ctx, monkeypatch):
    biomarker_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            BiomarkerDefinition(
                id=biomarker_id,
                tenant_id=ctx["tenant_id"],
                slug=f"potassium-{biomarker_id.hex[:8]}",
                name="Potassium",
                scope=CatalogScope.TENANT,
                reference_range_min=3.5,
                reference_range_max=5.1,
            )
        )
        await db.flush()
        db.add(
            Observation(
                tenant_id=ctx["tenant_id"],
                patient_id=ctx["patient_id"],
                status="final",
                code={"text": "Potassium"},
                subject={"reference": f"Patient/{ctx['patient_id']}"},
                biomarker_id=biomarker_id,
                effective_datetime=_ts(),
                value_quantity={"value": 6.2, "unit": "mmol/L"},
            )
        )
        await db.commit()

    calls = {"n": 0}
    real_html = visit_summary_renderer.render_summary_html

    def counting_html(payload):
        calls["n"] += 1
        return real_html(payload)

    monkeypatch.setattr(visit_summary_renderer, "render_summary_html", counting_html)

    async with AsyncSessionLocal() as db:
        _content, first = await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
    assert calls["n"] == 1
    assert first is not None
    assert first["out_of_range_results"][0]["reference_range"]["high"] == 5.1

    async with AsyncSessionLocal() as db:
        biomarker = (
            await db.execute(
                select(BiomarkerDefinition).where(BiomarkerDefinition.id == biomarker_id)
            )
        ).scalar_one()
        biomarker.reference_range_max = 7.0
        await db.commit()

    async with AsyncSessionLocal() as db:
        _content, second = await get_or_render_visit_summary(
            db, tenant_id=ctx["tenant_id"], patient_id=ctx["patient_id"], since=SINCE
        )
        await db.commit()
    assert calls["n"] == 2
    assert second is not None
    assert second["out_of_range_results"] == []


async def test_visit_summary_retention_policy_is_one_day(ctx):
    async with AsyncSessionLocal() as db:
        policy = await effective_policy(db, "visit_summary_cache", LifecycleClass.TRANSIENT)
    assert policy.days == 1
    assert policy.timestamp_column == "cached_at"
    assert policy.enabled is True


async def test_hourly_prune_is_scheduled_and_prunes_all_tenants(ctx):
    from app.services.clinical.visit_summary_service import (
        prune_expired_summary_cache_all,
    )
    from app.workers.celery_app import celery_app

    entry = celery_app.conf.beat_schedule.get("prune-visit-summary-cache-hourly")
    assert entry is not None
    assert entry["task"] == "app.workers.tasks.prune_visit_summary_cache"

    async with AsyncSessionLocal() as db:
        await store_cached_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=SINCE,
            render_format="html",
            content="<html>old</html>",
            now=dt.datetime.now(dt.UTC) - dt.timedelta(hours=25),
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        removed = await prune_expired_summary_cache_all(db)
        await db.commit()
    assert removed == 1


async def test_normal_grant_create_invalidates_the_summary_immediately(ctx):
    async with AsyncSessionLocal() as db:
        await store_cached_summary(
            db,
            tenant_id=ctx["tenant_id"],
            patient_id=ctx["patient_id"],
            since=SINCE,
            render_format="html",
            content="<html>cached</html>",
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        patient = await db.get(Patient, ctx["patient_id"])
        actor = TokenData(
            user_id=ctx["admin_id"],
            tenant_id=ctx["tenant_id"],
            role="ADMIN",
        )
        grant = await create_grant(
            db,
            patient=patient,
            actor=actor,
            permission="read",
            grantee_user_id=ctx["manager_id"],
            source="admin",
        )
        assert grant.id is not None

    assert await _cache_rows(ctx["tenant_id"], ctx["patient_id"]) == []
