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


@pytest.mark.asyncio
async def test_draft_discard_removes_staged_media_and_keeps_published(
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
                name="Discard media",
                prompt_template="v1",
                avatar={"data_url": _media_url("png")},
                tags=[{"label": "Published", "icon": "heart"}],
                phi_attestation=True,
            )
            published_avatar = dict(persona.avatar or {})
            published_tags = list(persona.tags or [])
            await svc.publish(persona, actor_id=user.id)
            await svc.update(
                persona,
                actor_id=user.id,
                name="Discard media draft",
                avatar={"data_url": _media_url("jpeg")},
                tags=[{"label": "Draft", "image_url": _media_url("webp")}],
                phi_attestation=True,
            )
            draft = (
                await db.execute(
                    select(AIPersonaDraft).where(AIPersonaDraft.persona_id == persona.id)
                )
            ).scalars().first()
            assert draft is not None and draft.avatar is not None
            staged_version = await db.get(AIPersonaVersion, draft.version_id)
            assert staged_version is not None
            assert (staged_version.identity or {}).get("avatar") is not None

            await svc.discard_draft(persona, actor_id=user.id)
            refreshed = await db.get(AIPersona, persona.id)
            assert refreshed is not None
            assert refreshed.avatar == published_avatar
            assert refreshed.tags == published_tags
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
            assert len(versions) == 1
            assert (versions[0].identity or {}).get("avatar") == published_avatar
            assert "Draft" not in str(versions[0].identity or {})


@pytest.mark.asyncio
async def test_user_erasure_and_restore_replay_scrub_persona_media(
    personas_on, persona_scope
):
    from datetime import UTC, datetime

    from app.models.data_lifecycle_model import ErasureRequest
    from app.models.enums import ErasureStatus, ErasureSubjectType, Role
    from app.services.data_lifecycle.erasure import replay_erasure_ledger, run_erasure
    from tests._auth_helpers import create_user

    tenant_id, author = persona_scope
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            persona = await svc.create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=author.id,
                name="Erasure media",
                prompt_template="v1",
                avatar={"data_url": _media_url("png")},
                tags=[{"label": "Cardiology", "image_url": _media_url("webp")}],
                phi_attestation=True,
            )
            await svc.publish(persona, actor_id=author.id)
            persona_id = persona.id

    # Simulate a restored backup that still carries the pre-erasure rows and a
    # done ledger request: replay must clear the writer's persona media and
    # version identity snapshots.
    replay_user = await create_user(role=Role.USER, tenant_id=tenant_id)
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            media_persona = await svc.create(
                scope="tenant",
                tenant_id=tenant_id,
                user_id=None,
                actor_id=replay_user.id,
                name="Replay media",
                prompt_template="v1",
                avatar={"data_url": _media_url("png")},
                tags=[{"label": "Cardiology", "image_url": _media_url("webp")}],
                phi_attestation=True,
            )
            media_persona_id = media_persona.id

    async with AsyncSessionLocal() as db:
        request = ErasureRequest(
            tenant_id=tenant_id,
            subject_type=ErasureSubjectType.USER,
            subject_id=replay_user.id,
            requested_by=replay_user.id,
            status=ErasureStatus.DONE,
            dry_run=False,
            report={},
            report_schema_version=1,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )
        db.add(request)
        await db.commit()
        await replay_erasure_ledger(db)

    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            row = await db.get(AIPersona, media_persona_id)
            assert row is not None
            assert row.avatar is None
            assert row.tags == []
            assert row.created_by is None
            versions = (
                await db.execute(
                    select(AIPersonaVersion).where(
                        AIPersonaVersion.persona_id == media_persona_id
                    )
                )
            ).scalars().all()
            assert versions
            for version in versions:
                identity = version.identity or {}
                assert identity.get("avatar") is None
                assert identity.get("tags") == []
            # The unrelated persona created by another author is untouched.
            untouched = await db.get(AIPersona, persona_id)
            assert untouched is not None
            assert untouched.avatar is not None

    # Real user erasure follows the same scrub on the first pass.
    async with AsyncSessionLocal() as db:
        erased = await run_erasure(
            db,
            subject_type=ErasureSubjectType.USER,
            subject_id=author.id,
            requested_by=author.id,
            dry_run=False,
        )
        assert erased.status is ErasureStatus.DONE
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            row = await db.get(AIPersona, persona_id)
            assert row is not None
            assert row.avatar is None
            assert row.tags == []
            versions = (
                await db.execute(
                    select(AIPersonaVersion).where(
                        AIPersonaVersion.persona_id == persona_id
                    )
                )
            ).scalars().all()
            assert versions
            for version in versions:
                identity = version.identity or {}
                assert identity.get("avatar") is None
                assert identity.get("tags") == []
