"""Account erasure: user personas cascade, tenant/system authors anonymize."""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from app.ai.personas.service import PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.persona_model import AIPersona, AIPersonaDraft, AIPersonaVersion
from app.models.user_model import UserModel
from tests._persona_media import data_url as _media_url


@pytest.mark.asyncio
async def test_user_persona_rows_cascade_with_the_user(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="Private prompt",
                prompt_template="private",
            )
            persona_id = persona.id

    # The users FK cascade runs as the table owner's RI trigger, below RLS.
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            await db.execute(delete(UserModel).where(UserModel.id == user.id))
            await db.commit()

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(select(AIPersona).where(AIPersona.id == persona_id))
            ).scalars().all()
            assert rows == []


@pytest.mark.asyncio
async def test_tombstone_and_archive_clear_media_draft_and_version_snapshots(
    personas_on, persona_scope
):
    tenant_id, user = persona_scope
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=user.id,
                name="Media tenant",
                prompt_template="v1",
                avatar={"data_url": _media_url("png")},
                tags=[{"label": "Cardiology", "image_url": _media_url("webp")}],
                phi_attestation=True,
            )
            await svc.publish(persona, actor_id=user.id)
            stored_media = dict(persona.avatar or {})
            assert stored_media
            # Stage a draft with different media, then tombstone.
            await svc.update(
                persona,
                actor_id=user.id,
                name="Media draft",
                phi_attestation=True,
            )
            draft = (
                await db.execute(
                    select(AIPersonaDraft).where(AIPersonaDraft.persona_id == persona.id)
                )
            ).scalars().first()
            assert draft is not None
            await svc.archive(persona, actor_id=user.id, tombstone=True)
            refreshed = (
                await db.execute(select(AIPersona).where(AIPersona.id == persona.id))
            ).scalars().first()
            assert refreshed is not None
            assert refreshed.avatar is None
            assert refreshed.tags == []
            drafts = (
                await db.execute(
                    select(AIPersonaDraft).where(AIPersonaDraft.persona_id == persona.id)
                )
            ).scalars().all()
            assert drafts == []
            versions = (
                await db.execute(
                    select(AIPersonaVersion).where(
                        AIPersonaVersion.persona_id == persona.id
                    )
                )
            ).scalars().all()
            for version in versions:
                identity = version.identity or {}
                assert identity.get("avatar") is None
                assert identity.get("tags") == []
