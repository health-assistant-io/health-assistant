"""Tenant and system persona administration (plan 87c §4.8.1).

Two routers share this module: ``/admin/personas`` (tenant scope) and
``/admin/system/personas`` (system scope). The scope is derived from the
router, never from the request body, so a tenant admin cannot author a system
row and a system admin cannot author a tenant row through this surface. Every
mutation writes its required audit row in the same transaction (the service
owns create/update/publish/archive/restore/default audit; this module owns the
tool-ceiling audit).

Publish, archive, default, lock and delete demand the closed
``persona_admin`` step-up proof. Foreign/private ids answer 404; a row is
never disclosed across tenants.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.personas.audit import PERSONA_UPDATE, audit_persona
from app.ai.personas.localize import PersonaLocalizeService
from app.ai.personas.media import persona_media_enabled
from app.ai.personas.service import UNSET, PersonaService
from app.ai.schemas.personas import (
    PersonaCreate,
    PersonaDefaultLockRequest,
    PersonaDefaultRead,
    PersonaDefaultUpdate,
    PersonaDiffResponse,
    PersonaDuplicateRequest,
    PersonaLocaleRead,
    PersonaLocaleReviewRequest,
    PersonaLocalizeRequest,
    PersonaLocalizeResponse,
    PersonaPublishRequest,
    PersonaRead,
    PersonaRestoreRequest,
    PersonaUpdate,
    PersonaVersionRead,
    ToolPolicyRead,
    ToolPolicyRuleIn,
    ToolPolicyUpdate,
    default_read,
    locale_read,
    version_read,
)
from app.api.v1.endpoints.personas import (
    LOCALIZE_LIMIT,
    PERSONA_WRITE_LIMIT,
    _generation_dict,
    bound_persona_media,
    get_default_row,
    locale_dicts_for,
    locales_for,
    persona_payload,
    reject_duplicate_json_keys,
    reject_oversized_persona_body,
    selectable_tool_keys,
    skill_dicts_for,
    skills_for,
    tool_rules_for,
)
from app.core.authz.scope_checks import check_requested_scope, check_scope_access
from app.core.database import get_db
from app.core.i18n import accept_language_locale
from app.core.security import get_current_user
from app.models.persona_model import AIPersona, AIPersonaDraft, AIPersonaVersion
from app.models.tool_policy_model import AIToolPolicy, AIToolPolicySet
from app.schemas.user import TokenData
from app.services.auth import step_up

NOT_FOUND = "Persona not found"

_DIFF_FIELDS = (
    "prompt_template",
    "template_engine",
    "default_locale",
    "response_language",
    "language_notes",
    "generation_config",
    "variables_schema",
    "identity",
)


def _is_switched_away(current_user: TokenData) -> bool:
    if not getattr(current_user, "switched", False):
        return False
    original = getattr(current_user, "original_tenant_id", None)
    return original is not None and str(original) != str(current_user.tenant_id)


def _tenant_for(scope: str, current_user: TokenData) -> UUID | None:
    return current_user.tenant_id if scope == "tenant" else None


def _guard(scope: str, current_user: TokenData) -> None:
    check_scope_access(
        scope,
        current_user,
        tenant_id=_tenant_for(scope, current_user),
        user_id=None,
        system_admin_user_read=False,
        allow_manager_tenant=True,
    )


def _guard_write(scope: str, current_user: TokenData) -> None:
    _guard(scope, current_user)
    # Decided rule (plan 244 §B): a switched SYSTEM_ADMIN is read-only for
    # tenant persona writes; home-tenant writes remain allowed. Answer a typed
    # 403 instead of letting RLS fail closed as a 500.
    if scope == "tenant" and _is_switched_away(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "switched_admin_read_only",
                "message": "Switched system admins are read-only for tenant persona writes.",
            },
        )


def _admin_scope_filter(scope: str, current_user: TokenData):
    stmt = select(AIPersona).where(AIPersona.scope == scope, AIPersona.deleted_at.is_(None))
    if scope == "tenant":
        stmt = stmt.where(AIPersona.tenant_id == current_user.tenant_id)
    return stmt


async def _get_row(
    db: AsyncSession, persona_id: UUID, scope: str, current_user: TokenData
) -> AIPersona:
    stmt = _admin_scope_filter(scope, current_user).where(AIPersona.id == persona_id)
    persona = (await db.execute(stmt)).scalars().first()
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return persona


async def _get_version(
    db: AsyncSession, persona: AIPersona, version_id: UUID | None, *, latest: bool = False
) -> AIPersonaVersion:
    stmt = select(AIPersonaVersion).where(AIPersonaVersion.persona_id == persona.id)
    if version_id is not None:
        stmt = stmt.where(AIPersonaVersion.id == version_id)
    elif latest:
        draft_id = (
            (
                await db.execute(
                    select(AIPersonaDraft.version_id).where(AIPersonaDraft.persona_id == persona.id)
                )
            )
            .scalars()
            .first()
        )
        target_id = draft_id or persona.current_version_id
        if target_id is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")
        stmt = stmt.where(AIPersonaVersion.id == target_id)
    else:
        stmt = stmt.order_by(AIPersonaVersion.version.desc()).limit(1)
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")
    return row


async def _version_payload(db: AsyncSession, version: AIPersonaVersion) -> PersonaVersionRead:
    rules = await tool_rules_for(db, version.id)
    skills = await skills_for(db, version.id)
    return version_read(version, tool_rules=rules, skill_defaults=skills)


async def _policy_set(
    db: AsyncSession, scope: str, current_user: TokenData
) -> AIToolPolicySet | None:
    stmt = select(AIToolPolicySet).where(AIToolPolicySet.scope == scope)
    if scope == "tenant":
        stmt = stmt.where(AIToolPolicySet.tenant_id == current_user.tenant_id)
    return (await db.execute(stmt)).scalars().first()


async def _policy_payload(db: AsyncSession, scope: str, current_user: TokenData) -> ToolPolicyRead:
    policy_set = await _policy_set(db, scope, current_user)
    if policy_set is None:
        return ToolPolicyRead(scope=scope, allowlist_mode="open", rules=[])
    rows = (
        (
            await db.execute(
                select(AIToolPolicy)
                .where(AIToolPolicy.policy_set_id == policy_set.id)
                .order_by(AIToolPolicy.tool_key)
            )
        )
        .scalars()
        .all()
    )
    return ToolPolicyRead(
        scope=scope,
        allowlist_mode=policy_set.allowlist_mode,
        rules=[
            ToolPolicyRuleIn(
                tool_key=row.tool_key,
                decision=row.decision,
                locked=bool(row.locked),
                config_profile_id=row.config_profile_id,
            )
            for row in rows
        ],
    )


def build_admin_router(*, prefix: str, scope: str) -> APIRouter:
    router = APIRouter(
        prefix=prefix,
        tags=[f"{scope.title()} Personas"],
        dependencies=[
            Depends(reject_oversized_persona_body),
            Depends(reject_duplicate_json_keys),
        ],
    )

    @router.get("", response_model=list[PersonaRead])
    async def list_admin_personas(
        tenant_id: UUID | None = Query(default=None),
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        _guard(scope, current_user)
        check_requested_scope(current_user, tenant_id=tenant_id, system_admin_user_read=False)
        stmt = _admin_scope_filter(scope, current_user).order_by(AIPersona.name_normalized)
        rows = (await db.execute(stmt)).scalars().all()
        media_on = await persona_media_enabled(db)
        return bound_persona_media(
            [
                await persona_payload(
                    db,
                    row,
                    prefer_current=False,
                    include_draft=True,
                    media_enabled=media_on,
                    thumb_media=True,
                )
                for row in rows
            ]
        )

    @router.post("", response_model=PersonaRead, status_code=status.HTTP_201_CREATED)
    async def create_admin_persona(
        payload: PersonaCreate,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        tenant_id = _tenant_for(scope, current_user)
        persona = await PersonaService(db).create(
            scope=scope,
            tenant_id=tenant_id,
            user_id=None,
            actor_id=current_user.user_id,
            name=payload.name,
            description=payload.description,
            icon=payload.icon,
            accent=payload.accent,
            avatar=payload.avatar,
            tags=payload.tags,
            prompt_template=payload.prompt_template,
            default_locale=payload.default_locale,
            response_language=payload.response_language,
            language_notes=payload.language_notes,
            tool_rules=payload.tool_rules,
            skill_defaults=_skill_dicts(payload.skill_defaults),
            locale_variants=_locale_dicts(payload.locale_variants),
            generation_config=_generation_dict(payload.generation_config),
            template_engine=payload.template_engine,
            phi_attestation=payload.phi_attestation,
            available_tool_keys=selectable_tool_keys(),
            media_tenant_id=current_user.tenant_id,
        )
        return await persona_payload(db, persona, prefer_current=False, include_draft=True)

    @router.get("/default", response_model=PersonaDefaultRead)
    async def get_admin_default(
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        _guard(scope, current_user)
        row = await get_default_row(
            db,
            scope=scope,
            tenant_id=_tenant_for(scope, current_user),
            user_id=None,
        )
        resolved = default_read(row)
        if resolved is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No default persona")
        return resolved

    @router.put("/default", response_model=PersonaDefaultRead)
    async def set_admin_default(
        payload: PersonaDefaultUpdate,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        target = await _get_row(db, payload.persona_id, scope, current_user)
        row = await PersonaService(db).set_default(
            scope=scope,
            tenant_id=_tenant_for(scope, current_user),
            user_id=None,
            persona_id=target.id,
            actor_id=current_user.user_id,
        )
        return default_read(row)  # type: ignore[return-value]

    @router.post("/default/lock", response_model=PersonaDefaultRead)
    async def lock_admin_default(
        payload: PersonaDefaultLockRequest,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        existing = await get_default_row(
            db,
            scope=scope,
            tenant_id=_tenant_for(scope, current_user),
            user_id=None,
        )
        persona_id = payload.persona_id or (existing.persona_id if existing else None)
        if persona_id is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "default_missing", "message": "No default persona is set."},
            )
        target = await _get_row(db, persona_id, scope, current_user)
        row = await PersonaService(db).set_default(
            scope=scope,
            tenant_id=_tenant_for(scope, current_user),
            user_id=None,
            persona_id=target.id,
            actor_id=current_user.user_id,
            locked=payload.locked,
        )
        return default_read(row)  # type: ignore[return-value]

    @router.get("/tool-policy", response_model=ToolPolicyRead)
    async def get_tool_policy(
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        _guard(scope, current_user)
        return await _policy_payload(db, scope, current_user)

    @router.put("/tool-policy", response_model=ToolPolicyRead)
    async def put_tool_policy(
        payload: ToolPolicyUpdate,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        known = set(selectable_tool_keys())
        unknown = sorted(rule.tool_key for rule in payload.rules if rule.tool_key not in known)
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "tool_unavailable",
                    "message": f"Tool '{unknown[0]}' is not a persona-selectable tool.",
                    "fields": [{"field": "tool_key", "tool_key": unknown[0]}],
                },
            )
        policy_set = await _policy_set(db, scope, current_user)
        if policy_set is None:
            policy_set = AIToolPolicySet(
                scope=scope,
                tenant_id=_tenant_for(scope, current_user),
                user_id=None,
                allowlist_mode=payload.allowlist_mode,
                updated_by=current_user.user_id,
            )
            db.add(policy_set)
            await db.flush()
        else:
            policy_set.allowlist_mode = payload.allowlist_mode
            policy_set.updated_by = current_user.user_id
        await db.execute(delete(AIToolPolicy).where(AIToolPolicy.policy_set_id == policy_set.id))
        for rule in payload.rules:
            db.add(
                AIToolPolicy(
                    policy_set_id=policy_set.id,
                    tool_key=rule.tool_key,
                    decision=rule.decision,
                    locked=rule.locked,
                    config_profile_id=rule.config_profile_id,
                    updated_by=current_user.user_id,
                )
            )
        await audit_persona(
            db,
            action=PERSONA_UPDATE,
            tenant_id=_tenant_for(scope, current_user),
            user_id=current_user.user_id,
            resource_id=policy_set.id,
            scope=scope,
            changed=["tool_policy"],
            required=True,
        )
        await db.commit()
        return await _policy_payload(db, scope, current_user)

    @router.post(
        "/localize", response_model=PersonaLocalizeResponse, response_model_exclude_none=True
    )
    async def localize_admin_persona(
        payload: PersonaLocalizeRequest,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(LOCALIZE_LIMIT),
    ):
        """Stateless metadata localization on the admin surface (no writes)."""
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona_id: UUID | None = None
        if payload.persona_id is not None:
            persona = await _get_row(db, payload.persona_id, scope, current_user)
            persona_id = persona.id
        return await PersonaLocalizeService(db).localize(
            payload,
            scope=scope,
            tenant_id=_tenant_for(scope, current_user),
            user_id=current_user.user_id,
            actor_id=current_user.user_id,
            persona_id=persona_id,
        )

    @router.get("/{persona_id}", response_model=PersonaRead)
    async def get_admin_persona(
        persona_id: UUID,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        _guard(scope, current_user)
        persona = await _get_row(db, persona_id, scope, current_user)
        return await persona_payload(db, persona, prefer_current=False, include_draft=True)

    @router.patch("/{persona_id}", response_model=PersonaRead)
    async def update_admin_persona(
        persona_id: UUID,
        payload: PersonaUpdate,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        if payload.template_engine not in (None, "restricted"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "unsupported_engine",
                    "message": "Only the restricted template engine is accepted.",
                },
            )
        await PersonaService(db).update(
            persona,
            actor_id=current_user.user_id,
            name=payload.name,
            description=payload.description,
            icon=payload.icon,
            accent=payload.accent,
            avatar=payload.avatar if "avatar" in payload.model_fields_set else UNSET,
            tags=payload.tags if "tags" in payload.model_fields_set else UNSET,
            prompt_template=payload.prompt_template,
            default_locale=payload.default_locale,
            response_language=payload.response_language,
            language_notes=payload.language_notes,
            tool_rules=payload.tool_rules,
            template_engine=payload.template_engine,
            skill_defaults=_skill_dicts(payload.skill_defaults),
            locale_variants=_locale_dicts(payload.locale_variants),
            generation_config=_generation_dict(payload.generation_config),
            phi_attestation=payload.phi_attestation,
            available_tool_keys=selectable_tool_keys(),
            expected_draft_revision=payload.expected_draft_revision,
            media_tenant_id=current_user.tenant_id,
        )
        return await persona_payload(db, persona, prefer_current=False, include_draft=True)

    @router.delete("/{persona_id}/draft", response_model=PersonaRead)
    async def discard_admin_persona_draft(
        persona_id: UUID,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        """Discard the staged draft and revert the editor to published values."""
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        await PersonaService(db).discard_draft(
            persona,
            actor_id=current_user.user_id,
            media_tenant_id=current_user.tenant_id,
        )
        return await persona_payload(db, persona, include_draft=True)

    @router.delete("/{persona_id}")
    async def delete_admin_persona(
        persona_id: UUID,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        await PersonaService(db).archive(
            persona,
            actor_id=current_user.user_id,
            tombstone=True,
            media_tenant_id=current_user.tenant_id,
        )
        return {"success": True}

    @router.post("/{persona_id}/publish", response_model=PersonaVersionRead)
    async def publish_admin_persona(
        persona_id: UUID,
        payload: PersonaPublishRequest | None = None,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        body = payload or PersonaPublishRequest()
        version = await PersonaService(db).publish(
            persona,
            actor_id=current_user.user_id,
            version_id=body.version_id,
            expected_hash=body.expected_hash,
            expected_revision=body.expected_revision,
            change_note=body.change_note,
        )
        return await _version_payload(db, version)

    @router.post("/{persona_id}/duplicate", response_model=PersonaRead)
    async def duplicate_admin_persona(
        persona_id: UUID,
        request: Request,
        payload: PersonaDuplicateRequest | None = None,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        """Duplicate an org persona *within its own scope/tenant*.

        The copy carries no user owner for tenant/system rows; the scope is the
        router's, never the request body's. Foreign ids stay hidden 404 and the
        same transactional audit as every admin mutation is written.
        """
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        created, _dropped = await PersonaService(db).duplicate(
            persona,
            scope=scope,
            tenant_id=_tenant_for(scope, current_user),
            user_id=None,
            actor_id=current_user.user_id,
            name=payload.name if payload is not None else None,
            available_tool_keys=selectable_tool_keys(),
            phi_attestation=payload.phi_attestation if payload is not None else False,
            locale=accept_language_locale(request.headers.get("accept-language")),
            media_tenant_id=current_user.tenant_id,
        )
        return await persona_payload(db, created, prefer_current=False, include_draft=True)

    @router.get("/{persona_id}/locales", response_model=list[PersonaLocaleRead])
    async def get_admin_locales(
        persona_id: UUID,
        version_id: UUID | None = Query(default=None),
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        """Locales for the editor, optionally for a specific (draft) version.

        Without ``version_id`` the active draft's version is used, falling
        back to the published pointer when no draft exists; a version that does
        not belong to the persona is a hidden 404.
        """
        _guard(scope, current_user)
        persona = await _get_row(db, persona_id, scope, current_user)
        version = await _get_version(db, persona, version_id, latest=True)
        return await locales_for(db, version.id)

    @router.post("/{persona_id}/archive", response_model=PersonaRead)
    async def archive_admin_persona(
        persona_id: UUID,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        await PersonaService(db).archive(
            persona,
            actor_id=current_user.user_id,
            media_tenant_id=current_user.tenant_id,
        )
        return await persona_payload(db, persona, prefer_current=False, include_draft=True)

    @router.get("/{persona_id}/versions", response_model=list[PersonaVersionRead])
    async def list_admin_versions(
        persona_id: UUID,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        _guard(scope, current_user)
        persona = await _get_row(db, persona_id, scope, current_user)
        versions = await PersonaService(db).list_versions(persona.id)
        return [await _version_payload(db, version) for version in versions]

    @router.get("/{persona_id}/diff", response_model=PersonaDiffResponse)
    async def diff_admin_persona(
        persona_id: UUID,
        from_version: UUID | None = Query(default=None),
        to_version: UUID | None = Query(default=None),
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
    ):
        _guard(scope, current_user)
        persona = await _get_row(db, persona_id, scope, current_user)
        target = await _get_version(db, persona, to_version, latest=True)
        if from_version is not None:
            source = await _get_version(db, persona, from_version)
        else:
            previous = (
                (
                    await db.execute(
                        select(AIPersonaVersion)
                        .where(
                            AIPersonaVersion.persona_id == persona.id,
                            AIPersonaVersion.version < target.version,
                        )
                        .order_by(AIPersonaVersion.version.desc())
                        .limit(1)
                    )
                )
                .scalars()
                .first()
            )
            source = previous
        changed: list[str] = []
        if source is not None:
            for field in _DIFF_FIELDS:
                if getattr(source, field) != getattr(target, field):
                    changed.append(field)
            source_rules = dict(await tool_rules_for(db, source.id))
            target_rules = dict(await tool_rules_for(db, target.id))
            if source_rules != target_rules:
                changed.append("tool_rules")
            if source.default_locale != target.default_locale:
                changed.append("default_locale")
            if dict(source.generation_config or {}) != dict(target.generation_config or {}):
                changed.append("generation_config")
            if await locale_dicts_for(db, source.id) != await locale_dicts_for(db, target.id):
                changed.append("locales")
            if await skill_dicts_for(db, source.id) != await skill_dicts_for(db, target.id):
                changed.append("skill_defaults")
            if (source.identity or {}) != (target.identity or {}):
                source_identity = source.identity or {}
                target_identity = target.identity or {}
                for field in ("name", "description", "icon", "accent", "avatar", "tags"):
                    if source_identity.get(field) != target_identity.get(field):
                        changed.append(field)
        changed = sorted(set(changed))
        return PersonaDiffResponse(
            from_version=await _version_payload(db, source) if source else None,
            to_version=await _version_payload(db, target),
            changed=sorted(changed),
            from_hash=source.content_hash if source else None,
            to_hash=target.content_hash,
        )

    @router.post("/{persona_id}/restore", response_model=PersonaVersionRead)
    async def restore_admin_persona(
        persona_id: UUID,
        payload: PersonaRestoreRequest,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        version = await PersonaService(db).restore(
            persona,
            version_id=payload.version_id,
            actor_id=current_user.user_id,
            media_tenant_id=current_user.tenant_id,
        )
        return await _version_payload(db, version)

    @router.post("/{persona_id}/locales/{locale}/review", response_model=PersonaLocaleRead)
    async def review_admin_persona_locale(
        persona_id: UUID,
        locale: str,
        payload: PersonaLocaleReviewRequest | None = None,
        db: AsyncSession = Depends(get_db),
        current_user: TokenData = Depends(get_current_user),
        _rl: None = Depends(PERSONA_WRITE_LIMIT),
    ):
        """Server-controlled review transition for a staged locale variant."""
        _guard_write(scope, current_user)
        await step_up.enforce(current_user, step_up.StepUpAction.PERSONA_ADMIN)
        persona = await _get_row(db, persona_id, scope, current_user)
        body = payload or PersonaLocaleReviewRequest()
        row = await PersonaService(db).review_locale(
            persona,
            locale=locale,
            reviewed_by=current_user.user_id if body.reviewed else None,
            reviewed=body.reviewed,
        )
        return locale_read(row)

    return router


def _locale_dicts(items: list[Any] | None) -> list[dict[str, Any]] | None:
    if items is None:
        return None
    return [item.model_dump() if hasattr(item, "model_dump") else dict(item) for item in items]


def _skill_dicts(items: list[Any] | None) -> list[dict[str, Any]] | None:
    if items is None:
        return None
    return [item.model_dump() if hasattr(item, "model_dump") else dict(item) for item in items]


__all__ = ["build_admin_router"]
