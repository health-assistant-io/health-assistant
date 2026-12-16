"""User-scope persona API (plan 87c §4.8.1).

Every route is additive and owner-scoped: the handler stamps ``scope='user'``,
``tenant_id`` and ``user_id`` from the verified principal, so a client-supplied
owner never widens reach. Org rows are read-only here; editing lives on the
tenant/system admin surface. Foreign and private ids answer 404, and the
handler never discloses that a row exists.

The domain logic lives in :mod:`app.ai.personas.service`; this module owns the
HTTP shape, visibility filtering and the read-side catalog projection.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.personas import render
from app.ai.personas.catalog import ASK_USER, TOOL_CATALOG
from app.ai.personas.localize import PersonaLocalizeService, localize_availability
from app.ai.personas.media import (
    MEDIA_RAW_MAX_BYTES,
    asset_read_payload,
    persona_media_enabled,
)
from app.ai.personas.resolve import (
    HEALTH_PERSONA_VARIABLES,
    personas_enabled,
)
from app.ai.personas.service import UNSET, PersonaError, PersonaService
from app.ai.schemas.personas import (
    PersonaBootstrapResponse,
    PersonaCreate,
    PersonaDefaultRead,
    PersonaDefaultUpdate,
    PersonaDuplicateRequest,
    PersonaLocaleRead,
    PersonaLocalesUpdate,
    PersonaLocalizeRequest,
    PersonaLocalizeResponse,
    PersonaMediaAssetRead,
    PersonaPreviewRequest,
    PersonaPreviewResponse,
    PersonaRead,
    PersonaSkillRead,
    PersonaSkillsUpdate,
    PersonaToolRead,
    PersonaToolRuleRead,
    PersonaToolRulesUpdate,
    PersonaToolsResponse,
    PersonaUpdate,
    SkillCatalogEntry,
    SkillCatalogVersionRead,
    default_read,
    locale_read,
    persona_read,
    version_read,
)
from app.core.database import get_db
from app.core.i18n import accept_language_locale
from app.core.rate_limit import rate_limit_user
from app.core.security import get_current_user
from app.models.persona_model import (
    AIPersona,
    AIPersonaDefault,
    AIPersonaDraft,
    AIPersonaLocale,
    AIPersonaSkillDefault,
    AIPersonaToolRule,
    AIPersonaVersion,
)
from app.models.skill_pack_model import AISkillPack, AISkillPackVersion
from app.models.tool_policy_model import AIToolPolicy, AIToolPolicySet
from app.schemas.user import TokenData

#: Aggregate request-body ceiling for persona writes: the largest valid
#: persona payload is one 96 KiB avatar + eight 32 KiB tag logos + bounded
#: prompt/locales/skill text (~500 KiB envelope); 1 MiB leaves headroom while
#: stopping multi-megabyte JSON from being parsed before field validation.
PERSONA_BODY_CAP_BYTES = 1_048_576

#: Aggregate media (avatar + tag image data-URL) budget for list/bootstrap
#: responses. Plan 253 will move media to upload assets/thumbnails; until then
#: these projections deterministically strip heavy media once the budget is
#: spent so one page cannot carry unbounded base64.
PERSONA_LIST_MEDIA_BUDGET_BYTES = 1_048_576

#: Shared per-user write bucket for create/update/duplicate/locale/tool/skill
#: persona mutations (user and admin surfaces).
PERSONA_WRITE_LIMIT = rate_limit_user("persona_write", max_requests=60, window=60, bucket="default")

#: Conservative per-user bucket for the stateless AI localize action (ADR-0087).
LOCALIZE_LIMIT = rate_limit_user(
    "persona_localize",
    max_requests=10,
    window=300,
    bucket="ai",
    error_code="localize_rate_limited",
)


async def reject_oversized_persona_body(request: Request) -> None:
    """Reject an aggregate persona request body above the hard cap (413)."""
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > PERSONA_BODY_CAP_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Request body too large",
        )
    body = await request.body()
    if len(body) > PERSONA_BODY_CAP_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Request body too large",
        )


async def reject_duplicate_json_keys(request: Request) -> None:
    """Reject duplicate JSON object keys (e.g. duplicated tool keys) as 422.

    Python's default JSON decoder silently keeps the last duplicate key, which
    would let two tool rules collapse to one instead of answering a typed
    validation error (plan 247 §1). The body is cached by Starlette so the
    normal Pydantic body parsing still works after this dependency.
    """
    content_type = request.headers.get("content-type", "")
    if "json" not in content_type:
        return
    body = await request.body()
    if not body:
        return
    duplicate_keys: list[str] = []

    def _hook(pairs):
        seen: set[str] = set()
        result = {}
        for key, value in pairs:
            if key in seen:
                duplicate_keys.append(key)
            seen.add(key)
            result[key] = value
        return result

    try:
        json.loads(body.decode("utf-8"), object_pairs_hook=_hook)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return  # Pydantic/FastAPI answers the malformed-body 422 itself
    if duplicate_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "duplicate_json_key",
                "message": f"Duplicate JSON key '{duplicate_keys[0]}'.",
                "fields": [{"field": duplicate_keys[0]}],
            },
        )


router = APIRouter(
    prefix="/personas",
    tags=["Personas"],
    dependencies=[
        Depends(reject_oversized_persona_body),
        Depends(reject_duplicate_json_keys),
    ],
)

#: Persona media routes live on a separate router mounted before the item
#: routes (``/media/{asset_id}`` must not be swallowed by ``/{persona_id}``)
#: and without the JSON 1 MiB body guard: uploads stream up to the 5 MiB raw
#: cap in-handler and serve immutable bytes from the tenant object store.
media_router = APIRouter(prefix="/personas", tags=["Personas"])

NOT_FOUND = "Persona not found"


# ---------------------------------------------------------------------------
# Shared read helpers (also used by personas_admin.py)
# ---------------------------------------------------------------------------


def selectable_tool_keys() -> set[str]:
    return {
        key
        for key, descriptor in TOOL_CATALOG.items()
        if descriptor.persona_selectable and not descriptor.always_on
    }


async def latest_version(
    db: AsyncSession, persona: AIPersona, *, prefer_current: bool = True
) -> AIPersonaVersion | None:
    """The persona's current published version or its newest stored version.

    ``prefer_current=False`` returns the newest stored version even when the
    publish pointer still names an older one — the admin editor needs to see
    the draft it just created; the switcher/turn resolver wants the published
    one.
    """
    if prefer_current and persona.current_version_id is not None:
        row = await db.get(AIPersonaVersion, persona.current_version_id)
        if row is not None and row.persona_id == persona.id:
            return row
    result = await db.execute(
        select(AIPersonaVersion)
        .where(AIPersonaVersion.persona_id == persona.id)
        .order_by(AIPersonaVersion.version.desc())
        .limit(1)
    )
    return result.scalars().first()


async def tool_rules_for(db: AsyncSession, version_id: UUID | None) -> list[tuple[str, str]]:
    if version_id is None:
        return []
    result = await db.execute(
        select(AIPersonaToolRule)
        .where(AIPersonaToolRule.version_id == version_id)
        .order_by(AIPersonaToolRule.tool_key)
    )
    return [(row.tool_key, row.mode) for row in result.scalars().all()]


async def _persona_source_description(db: AsyncSession, persona: AIPersona) -> str | None:
    """The description this persona inherited from, when it has one.

    A duplicate inherits its source persona's description; a seeded system
    persona inherits the built-in seed description. A hand-authored persona
    has no source fallback (``None``) — the editor then reflects it as custom.
    """
    if persona.forked_from_id is not None:
        source = await db.get(AIPersona, persona.forked_from_id)
        if source is not None and source.deleted_at is None:
            return source.description
    if persona.seed_key:
        from app.ai.personas.builtins import BUILTIN_PERSONAS

        for spec in BUILTIN_PERSONAS:
            if spec["seed_key"] == persona.seed_key:
                return str(spec["description"])
    return None


async def persona_payload(
    db: AsyncSession,
    persona: AIPersona,
    *,
    prefer_current: bool = True,
    include_draft: bool = False,
    media_enabled: bool | None = None,
    thumb_media: bool = False,
) -> PersonaRead:
    draft = None
    if include_draft:
        draft = (
            (
                await db.execute(
                    select(AIPersonaDraft).where(AIPersonaDraft.persona_id == persona.id)
                )
            )
            .scalars()
            .first()
        )
    if include_draft:
        if draft is not None and draft.version_id is not None:
            version = await db.get(AIPersonaVersion, draft.version_id)
            if version is None or version.persona_id != persona.id:
                version = await latest_version(db, persona, prefer_current=True)
        else:
            # No draft row: admin reads fall back to the published pointer,
            # never to an orphaned staged version.
            version = await latest_version(db, persona, prefer_current=True)
    else:
        version = await latest_version(db, persona, prefer_current=prefer_current)
    rules = await tool_rules_for(db, version.id if version else None)
    skills = await skills_for(db, version.id if version else None)
    media_on = await persona_media_enabled(db) if media_enabled is None else media_enabled
    return persona_read(
        persona,
        version=version,
        tool_rules=rules,
        skill_defaults=skills,
        draft=draft,
        media_enabled=media_on,
        thumb_media=thumb_media,
        source_description=await _persona_source_description(db, persona),
    )


async def locales_for(db: AsyncSession, version_id: UUID | None) -> list[PersonaLocaleRead]:
    if version_id is None:
        return []
    result = await db.execute(
        select(AIPersonaLocale)
        .where(AIPersonaLocale.version_id == version_id)
        .order_by(AIPersonaLocale.locale, AIPersonaLocale.revision.desc())
    )
    return [locale_read(row) for row in result.scalars().all()]


async def skills_for(db: AsyncSession, version_id: UUID | None) -> list[PersonaSkillRead]:
    if version_id is None:
        return []
    result = await db.execute(
        select(AIPersonaSkillDefault)
        .where(AIPersonaSkillDefault.version_id == version_id)
        .order_by(AIPersonaSkillDefault.priority, AIPersonaSkillDefault.skill_key)
    )
    return [
        PersonaSkillRead(
            skill_key=row.skill_key,
            activation=row.activation,
            variables=dict(row.variables or {}),
            priority=row.priority,
            skill_version_id=row.skill_version_id,
        )
        for row in result.scalars().all()
    ]


async def locale_dicts_for(db: AsyncSession, version_id: UUID | None) -> list[dict[str, Any]]:
    return [
        {
            "locale": row.locale,
            "name": row.name,
            "description": row.description,
            "language_notes": row.language_notes,
        }
        for row in await locales_for(db, version_id)
    ]


async def skill_dicts_for(db: AsyncSession, version_id: UUID | None) -> list[dict[str, Any]]:
    return [
        {
            "skill_key": row.skill_key,
            "activation": row.activation,
            "variables": dict(row.variables or {}),
            "priority": row.priority,
            "skill_version_id": row.skill_version_id,
        }
        for row in await skills_for(db, version_id)
    ]


async def locked_tool_decisions(db: AsyncSession, tenant_id: UUID | None) -> dict[str, str]:
    """Locked allow/deny decisions from the tenant/system tool ceilings."""
    stmt = select(AIToolPolicySet).where(
        (AIToolPolicySet.scope == "system")
        | ((AIToolPolicySet.scope == "tenant") & (AIToolPolicySet.tenant_id == tenant_id))
    )
    sets = (await db.execute(stmt)).scalars().all()
    if not sets:
        return {}
    rows = (
        (
            await db.execute(
                select(AIToolPolicy).where(
                    AIToolPolicy.policy_set_id.in_([row.id for row in sets]),
                    AIToolPolicy.locked.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    # A system deny is absolute; a tenant row only exists inside its tenant.
    decisions: dict[str, str] = {}
    for row in rows:
        decisions.setdefault(row.tool_key, row.decision)
    return decisions


async def tool_catalog(db: AsyncSession, tenant_id: UUID | None) -> list[PersonaToolRead]:
    locked = await locked_tool_decisions(db, tenant_id)
    return [
        PersonaToolRead(
            tool_key=descriptor.tool_key,
            name=descriptor.tool_key,
            description="",
            category=descriptor.category,
            risk_class=descriptor.risk_class,
            persona_selectable=descriptor.persona_selectable,
            always_on=descriptor.always_on or descriptor.tool_key == ASK_USER,
            available=descriptor.available,
            locked=descriptor.tool_key in locked,
            locked_decision=locked.get(descriptor.tool_key),
        )
        for descriptor in TOOL_CATALOG.values()
    ]


def unavailable_tool_names(
    rules: list[tuple[str, str]], catalog: list[PersonaToolRead]
) -> list[str]:
    available = {
        row.tool_key
        for row in catalog
        if row.persona_selectable and row.available and not row.always_on
    }
    return sorted({key for key, _mode in rules if key not in available})


def visible_filter(tenant_id: UUID, user_id: UUID):
    return or_(
        AIPersona.scope == "system",
        and_(AIPersona.scope == "tenant", AIPersona.tenant_id == tenant_id),
        and_(
            AIPersona.scope == "user",
            AIPersona.tenant_id == tenant_id,
            AIPersona.user_id == user_id,
        ),
    )


def user_visible(persona: AIPersona) -> bool:
    """Own rows always; org rows only when published (never archived/draft)."""
    if persona.scope == "user":
        return persona.deleted_at is None and persona.status != "archived"
    return persona.status == "published"


async def get_user_visible(
    db: AsyncSession, persona_id: UUID, current_user: TokenData
) -> AIPersona | None:
    result = await db.execute(
        select(AIPersona).where(
            AIPersona.id == persona_id,
            AIPersona.deleted_at.is_(None),
            visible_filter(current_user.tenant_id, current_user.user_id),
        )
    )
    persona = result.scalars().first()
    if persona is None or not user_visible(persona):
        return None
    return persona


async def get_owned(
    db: AsyncSession, persona_id: UUID, current_user: TokenData
) -> AIPersona | None:
    result = await db.execute(
        select(AIPersona).where(
            AIPersona.id == persona_id,
            AIPersona.scope == "user",
            AIPersona.tenant_id == current_user.tenant_id,
            AIPersona.user_id == current_user.user_id,
            AIPersona.deleted_at.is_(None),
        )
    )
    return result.scalars().first()


async def get_default_row(
    db: AsyncSession, *, scope: str, tenant_id: UUID | None, user_id: UUID | None
) -> AIPersonaDefault | None:
    stmt = select(AIPersonaDefault).where(AIPersonaDefault.scope == scope)
    if scope == "tenant":
        stmt = stmt.where(AIPersonaDefault.tenant_id == tenant_id)
    elif scope == "user":
        stmt = stmt.where(
            AIPersonaDefault.tenant_id == tenant_id,
            AIPersonaDefault.user_id == user_id,
        )
    return (await db.execute(stmt)).scalars().first()


async def effective_default(
    db: AsyncSession, current_user: TokenData
) -> tuple[AIPersonaDefault | None, AIPersona | None]:
    for scope in ("user", "tenant", "system"):
        row = await get_default_row(
            db,
            scope=scope,
            tenant_id=current_user.tenant_id,
            user_id=current_user.user_id,
        )
        if row is None:
            continue
        persona = (
            (
                await db.execute(
                    select(AIPersona).where(
                        AIPersona.id == row.persona_id,
                        AIPersona.deleted_at.is_(None),
                        visible_filter(current_user.tenant_id, current_user.user_id),
                    )
                )
            )
            .scalars()
            .first()
        )
        if persona is None or persona.status != "published":
            # Stale/archived/inaccessible defaults are ignored (plan 247 §1).
            continue
        if not user_visible(persona):
            continue
        return row, persona
    return None, None


def list_filter(current_user: TokenData):
    """Own non-archived rows + org rows that are published only."""
    return or_(
        and_(
            AIPersona.scope == "user",
            AIPersona.tenant_id == current_user.tenant_id,
            AIPersona.user_id == current_user.user_id,
            AIPersona.status != "archived",
        ),
        and_(
            AIPersona.scope == "tenant",
            AIPersona.tenant_id == current_user.tenant_id,
            AIPersona.status == "published",
        ),
        and_(
            AIPersona.scope == "system",
            AIPersona.status == "published",
        ),
    )


async def list_user_visible(db: AsyncSession, current_user: TokenData) -> list[AIPersona]:
    result = await db.execute(
        select(AIPersona)
        .where(AIPersona.deleted_at.is_(None), list_filter(current_user))
        .order_by(AIPersona.scope, AIPersona.name_normalized)
    )
    return list(result.scalars().all())


def _media_cost(row: PersonaRead) -> int:
    cost = 0
    if row.avatar is not None:
        if row.avatar.data_url:
            cost += len(row.avatar.data_url.encode("utf-8"))
        elif row.avatar.url:
            cost += len(row.avatar.url.encode("utf-8"))
    for tag in row.tags:
        if tag.image_url:
            cost += len(tag.image_url.encode("utf-8"))
        elif tag.url:
            cost += len(tag.url.encode("utf-8"))
    return cost


def bound_persona_media(rows: list[PersonaRead]) -> list[PersonaRead]:
    """Deterministically bound aggregate avatar/tag-image bytes in list rows."""
    bounded: list[PersonaRead] = []
    used = 0
    for row in rows:
        cost = _media_cost(row)
        if used + cost <= PERSONA_LIST_MEDIA_BUDGET_BYTES:
            bounded.append(row)
            used += cost
            continue
        stripped_tags = [
            tag.model_copy(update={"image_url": None, "asset_id": None, "url": None})
            if (tag.image_url or tag.asset_id or tag.url)
            else tag
            for tag in row.tags
        ]
        bounded.append(
            row.model_copy(
                update={
                    "avatar": None,
                    "tags": stripped_tags,
                    "media_omitted": True,
                }
            )
        )
    return bounded


async def _payload_to_read(db: AsyncSession, personas: list[AIPersona]) -> list[PersonaRead]:
    media_on = await persona_media_enabled(db)
    rows = [
        await persona_payload(db, persona, media_enabled=media_on, thumb_media=True)
        for persona in personas
    ]
    return bound_persona_media(rows)


def _service_error_from_value(exc: Exception) -> HTTPException:  # pragma: no cover - guard
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/bootstrap", response_model=PersonaBootstrapResponse)
async def bootstrap_personas(
    session_id: UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """One round trip for the switcher: list, default, pin, tool catalog."""
    from app.services.chat.chat_session_service import ChatSessionService

    pinned_persona_id: UUID | None = None
    pinned_locale: str | None = None
    if session_id is not None:
        session = await ChatSessionService(db).get_owned_session(
            session_id, current_user.user_id, current_user.tenant_id
        )
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found"
            )
        pinned_persona_id = session.persona_id
        pinned_locale = session.persona_locale

    personas = await list_user_visible(db, current_user)
    default_row, _ = await effective_default(db, current_user)
    catalog = await tool_catalog(db, current_user.tenant_id)

    pinned = None
    pinned_status: str | None = None
    pinned_unavailable = False
    unavailable: list[str] = []
    if pinned_persona_id is not None:
        pinned_persona = await get_user_visible(db, pinned_persona_id, current_user)
        if pinned_persona is None:
            # Return the pinned id/status explicitly so the client can block
            # send and prompt "Choose another persona" (plan 247 §1).
            raw_pinned = await PersonaService(db).get_visible(
                pinned_persona_id,
                tenant_id=current_user.tenant_id,
                user_id=current_user.user_id,
                include_deleted=True,
            )
            pinned_unavailable = True
            pinned_status = (
                "deleted"
                if raw_pinned is not None and raw_pinned.deleted_at is not None
                else (raw_pinned.status if raw_pinned is not None else "unavailable")
            )
        else:
            version = await latest_version(db, pinned_persona)
            rules = await tool_rules_for(db, version.id if version else None)
            unavailable = unavailable_tool_names(rules, catalog)
            pinned_status = pinned_persona.status
            pinned = PersonaDefaultRead(
                scope=pinned_persona.scope,
                persona_id=pinned_persona.id,
                locked=False,
            )

    localize_available, localize_disabled_reason = await localize_availability(
        db, current_user.tenant_id, current_user.user_id
    )
    return PersonaBootstrapResponse(
        enabled=await personas_enabled(db),
        localize_available=localize_available,
        localize_disabled_reason=localize_disabled_reason,
        personas=await _payload_to_read(db, personas),
        default=default_read(default_row),
        pinned=pinned,
        pinned_persona_id=pinned_persona_id,
        pinned_status=pinned_status,
        pinned_unavailable=pinned_unavailable,
        pinned_locale=pinned_locale,
        tool_catalog=catalog,
        unavailable_tools=unavailable,
    )


@router.get("", response_model=list[PersonaRead])
async def list_personas(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    personas = await list_user_visible(db, current_user)
    return await _payload_to_read(db, personas)


@router.post("", response_model=PersonaRead, status_code=status.HTTP_201_CREATED)
async def create_persona(
    payload: PersonaCreate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    service = PersonaService(db)
    persona = await service.create(
        scope="user",
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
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
    return await persona_payload(db, persona)


@router.get("/tools", response_model=PersonaToolsResponse)
async def list_tools(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    catalog = await tool_catalog(db, current_user.tenant_id)
    return PersonaToolsResponse(tools=catalog)


@router.get("/skills/catalog", response_model=list[SkillCatalogEntry])
async def list_skill_catalog(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    """Visible, published skill packs the persona editor can pin (plan 89).

    Visibility mirrors personas: system + the caller's tenant + the caller's
    own user packs. A foreign tenant/user pack is never listed, and a draft or
    unpublished version is not selectable for a persona.
    """
    visible = or_(
        AISkillPack.scope == "system",
        and_(
            AISkillPack.scope == "tenant",
            AISkillPack.tenant_id == current_user.tenant_id,
        ),
        and_(
            AISkillPack.scope == "user",
            AISkillPack.tenant_id == current_user.tenant_id,
            AISkillPack.user_id == current_user.user_id,
        ),
    )
    rows = (
        await db.execute(
            select(AISkillPack, AISkillPackVersion)
            .join(AISkillPackVersion, AISkillPackVersion.pack_id == AISkillPack.id)
            .where(
                visible,
                AISkillPack.status == "published",
                AISkillPackVersion.published_at.is_not(None),
            )
            .order_by(
                AISkillPack.scope,
                AISkillPack.name_normalized,
                AISkillPackVersion.version.desc(),
            )
        )
    ).all()
    # One entry per pack: its newest published version (the "current" one).
    entries: list[SkillCatalogEntry] = []
    seen: set[UUID] = set()
    for pack, version in rows:
        if pack.id in seen:
            continue
        seen.add(pack.id)
        entries.append(
            SkillCatalogEntry(
                id=pack.id,
                key=pack.key,
                name=pack.name,
                description=pack.description,
                scope=pack.scope,
                status=pack.status,
                current=True,
                version=SkillCatalogVersionRead(
                    id=version.id,
                    version=version.version,
                    activation=version.activation,
                    capabilities=list(version.capabilities or []),
                    instructions_template=version.instructions_template or "",
                ),
            )
        )
    return entries


@router.get("/default", response_model=PersonaDefaultRead)
async def get_default(
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    row, _persona = await effective_default(db, current_user)
    resolved = default_read(row)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No default persona")
    return resolved


@router.put("/default", response_model=PersonaDefaultRead)
async def set_default(
    payload: PersonaDefaultUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    for scope in ("tenant", "system"):
        higher = await get_default_row(
            db,
            scope=scope,
            tenant_id=current_user.tenant_id if scope == "tenant" else None,
            user_id=None,
        )
        if higher is None or not higher.locked or higher.persona_id == payload.persona_id:
            continue
        higher_persona = (
            (
                await db.execute(
                    select(AIPersona).where(
                        AIPersona.id == higher.persona_id,
                        AIPersona.deleted_at.is_(None),
                        visible_filter(current_user.tenant_id, current_user.user_id),
                    )
                )
            )
            .scalars()
            .first()
        )
        # A stale locked default (archived/deleted/inaccessible target) is
        # ignored rather than blocking the replacement (plan 247 §1).
        if higher_persona is None or higher_persona.status != "published":
            continue
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "default_locked",
                "message": "This default is locked by your organization.",
            },
        )
    persona = await get_user_visible(db, payload.persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    service = PersonaService(db)
    row = await service.set_default(
        scope="user",
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        persona_id=persona.id,
        actor_id=current_user.user_id,
    )
    return default_read(row)  # type: ignore[return-value]


@router.post("/localize", response_model=PersonaLocalizeResponse, response_model_exclude_none=True)
async def localize_persona(
    payload: PersonaLocalizeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(LOCALIZE_LIMIT),
):
    """Stateless persona metadata localization; writes no persona state."""
    persona_id: UUID | None = None
    if payload.persona_id is not None:
        persona = await get_user_visible(db, payload.persona_id, current_user)
        if persona is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        persona_id = persona.id
    return await PersonaLocalizeService(db).localize(
        payload,
        scope="user",
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        actor_id=current_user.user_id,
        persona_id=persona_id,
    )


@router.get("/{persona_id}", response_model=PersonaRead)
async def get_persona(
    persona_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    persona = await get_user_visible(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return await persona_payload(db, persona)


@router.patch("/{persona_id}", response_model=PersonaRead)
async def update_persona(
    persona_id: UUID,
    payload: PersonaUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    persona = await get_owned(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    service = PersonaService(db)
    await service.update(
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
    return await persona_payload(db, persona)


@router.delete("/{persona_id}")
async def delete_persona(
    persona_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    persona = await get_owned(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    await PersonaService(db).archive(
        persona,
        actor_id=current_user.user_id,
        tombstone=True,
        media_tenant_id=current_user.tenant_id,
    )
    return {"success": True}


@router.post("/{persona_id}/duplicate", response_model=PersonaRead)
async def duplicate_persona(
    persona_id: UUID,
    request: Request,
    payload: PersonaDuplicateRequest | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    persona = await get_user_visible(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    service = PersonaService(db)
    created, _dropped = await service.duplicate(
        persona,
        tenant_id=current_user.tenant_id,
        user_id=current_user.user_id,
        actor_id=current_user.user_id,
        available_tool_keys=selectable_tool_keys(),
        phi_attestation=payload.phi_attestation if payload is not None else False,
        locale=accept_language_locale(request.headers.get("accept-language")),
        media_tenant_id=current_user.tenant_id,
    )
    return await persona_payload(db, created)


@router.get("/{persona_id}/locales", response_model=list[PersonaLocaleRead])
async def get_locales(
    persona_id: UUID,
    version_id: UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    persona = await get_user_visible(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    if version_id is not None:
        # A caller-chosen version must belong to this persona; a wrong-persona
        # or foreign version id is the same hidden 404 as an unknown persona.
        version = await db.get(AIPersonaVersion, version_id)
        if version is None or version.persona_id != persona.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Version not found")
        return await locales_for(db, version.id)
    version = await latest_version(db, persona)
    return await locales_for(db, version.id if version else None)


@router.put("/{persona_id}/locales", response_model=list[PersonaLocaleRead])
async def put_locales(
    persona_id: UUID,
    payload: PersonaLocalesUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    persona = await get_owned(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    version = await latest_version(db, persona)
    current_skills = await skill_dicts_for(db, version.id if version else None)
    version = await PersonaService(db).update(
        persona,
        actor_id=current_user.user_id,
        locale_variants=_locale_dicts(payload.locales),
        skill_defaults=current_skills,
        phi_attestation=payload.phi_attestation,
        available_tool_keys=selectable_tool_keys(),
    )
    return await locales_for(db, version.id)


@router.get("/{persona_id}/tools", response_model=PersonaToolsResponse)
async def get_persona_tools(
    persona_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    persona = await get_user_visible(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    version = await latest_version(db, persona)
    rules = await tool_rules_for(db, version.id if version else None)
    catalog = await tool_catalog(db, current_user.tenant_id)
    return PersonaToolsResponse(
        tools=catalog,
        rules=[PersonaToolRuleRead(tool_key=key, mode=mode) for key, mode in rules],
        unavailable_tools=unavailable_tool_names(rules, catalog),
    )


@router.put("/{persona_id}/tools", response_model=PersonaToolsResponse)
async def put_persona_tools(
    persona_id: UUID,
    payload: PersonaToolRulesUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    persona = await get_owned(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    version = await latest_version(db, persona)
    version_id = version.id if version else None
    await PersonaService(db).update(
        persona,
        actor_id=current_user.user_id,
        tool_rules=payload.tool_rules,
        locale_variants=await locale_dicts_for(db, version_id),
        skill_defaults=await skill_dicts_for(db, version_id),
        phi_attestation=payload.phi_attestation,
        available_tool_keys=selectable_tool_keys(),
    )
    return await get_persona_tools(persona_id, db, current_user)


@router.get("/{persona_id}/skills", response_model=list[PersonaSkillRead])
async def get_persona_skills(
    persona_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
):
    persona = await get_user_visible(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    version = await latest_version(db, persona)
    return await skills_for(db, version.id if version else None)


@router.put("/{persona_id}/skills", response_model=list[PersonaSkillRead])
async def put_persona_skills(
    persona_id: UUID,
    payload: PersonaSkillsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    persona = await get_owned(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    version = await latest_version(db, persona)
    version = await PersonaService(db).update(
        persona,
        actor_id=current_user.user_id,
        skill_defaults=_skill_dicts(payload.skills),
        locale_variants=await locale_dicts_for(db, version.id if version else None),
        phi_attestation=payload.phi_attestation,
        available_tool_keys=selectable_tool_keys(),
    )
    return await skills_for(db, version.id)


@router.post("/{persona_id}/preview", response_model=PersonaPreviewResponse)
async def preview_persona(
    persona_id: UUID,
    payload: PersonaPreviewRequest,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(rate_limit_user("persona_preview", max_requests=30, window=300)),
):
    persona = await get_user_visible(db, persona_id, current_user)
    if persona is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    version = await latest_version(db, persona)
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Persona has no version")
    from app.core.config import settings

    values: dict[str, Any] = {
        "now": "2026-01-01T09:00:00+00:00",
        "today": "2026-01-01",
        "time": "09:00",
        "timezone": "UTC",
        "day_of_week": "Thursday",
        "locale": payload.locale or version.default_locale,
        "ui_locale": payload.locale or version.default_locale,
        "user": {"display_name": "Dr. Example", "first_name": "Example"},
        "tenant": {"name": "Example Clinic"},
        "product": {"name": settings.APP_NAME, "version": settings.VERSION},
        "response_language": version.response_language,
    }
    values.update(payload.values)
    unknown = sorted(
        {
            match.group(1)
            for match in render.TOKEN_RE.finditer(version.prompt_template or "")
            if match.group(1) not in HEALTH_PERSONA_VARIABLES
        }
    )
    try:
        rendered = render.render_persona(
            {
                "prompt_template": version.prompt_template,
                "variables_schema": dict(version.variables_schema or {}),
            },
            values,
            HEALTH_PERSONA_VARIABLES,
        )
    except render.TemplateError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return PersonaPreviewResponse(
        rendered=rendered,
        language_notes=version.language_notes,
        token_estimate=max(1, len(rendered) // 4) if rendered else 0,
        unknown_variables=unknown,
    )


# ---------------------------------------------------------------------------
# Media upload/serve routes (plan 253)
# ---------------------------------------------------------------------------


@media_router.post("/media", response_model=PersonaMediaAssetRead)
async def upload_persona_media(
    request: Request,
    kind: str = Query(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
    _rl: None = Depends(PERSONA_WRITE_LIMIT),
):
    """Upload a persona avatar or tag logo (multipart ``file`` + ``kind``)."""
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > MEDIA_RAW_MAX_BYTES + 65_536
    ):
        raise PersonaError(
            "media_too_large",
            "Image upload exceeds the 5 MiB raw limit.",
            status_code=413,
            fields=[{"field": "file"}],
        )
    declared_content_type = file.content_type
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = await file.read(64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MEDIA_RAW_MAX_BYTES:
                raise PersonaError(
                    "media_too_large",
                    "Image upload exceeds the 5 MiB raw limit.",
                    status_code=413,
                    fields=[{"field": "file"}],
                )
            chunks.append(chunk)
    finally:
        await file.close()
    asset = await PersonaService(db).upload_media(
        tenant_id=current_user.tenant_id,
        actor_id=current_user.user_id,
        kind=kind,
        raw=b"".join(chunks),
        content_type=declared_content_type,
    )
    return PersonaMediaAssetRead(**asset_read_payload(asset))


async def _serve_persona_media(
    *,
    asset_id: str,
    thumb: bool,
    request: Request,
    db: AsyncSession,
    current_user: TokenData,
) -> Response:
    result = await PersonaService(db).get_media_asset(
        tenant_id=current_user.tenant_id,
        asset_id=asset_id,
        thumb=thumb,
        user_id=current_user.user_id,
        role=current_user.role,
    )
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media not found")
    asset, data = result
    sha = asset.thumb_sha256 if thumb else asset.sha256
    etag = f'"{sha}"'
    headers = {
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if request.headers.get("if-none-match") in {etag, sha}:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    content_type = asset.thumb_content_type if thumb else asset.content_type
    return Response(content=data, media_type=content_type, headers=headers)


@media_router.get("/media/{asset_id}/thumb")
async def get_persona_media_thumb(
    asset_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
) -> Response:
    return await _serve_persona_media(
        asset_id=asset_id,
        thumb=True,
        request=request,
        db=db,
        current_user=current_user,
    )


@media_router.get("/media/{asset_id}")
async def get_persona_media(
    asset_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: TokenData = Depends(get_current_user),
) -> Response:
    return await _serve_persona_media(
        asset_id=asset_id,
        thumb=False,
        request=request,
        db=db,
        current_user=current_user,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _locale_dicts(items: list[Any] | None) -> list[dict[str, Any]] | None:
    if items is None:
        return None
    return [item.model_dump() if hasattr(item, "model_dump") else dict(item) for item in items]


def _skill_dicts(items: list[Any] | None) -> list[dict[str, Any]] | None:
    if items is None:
        return None
    return [item.model_dump() if hasattr(item, "model_dump") else dict(item) for item in items]


def _generation_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_none=True)
    return dict(value)


__all__ = [
    "effective_default",
    "get_default_row",
    "get_user_visible",
    "latest_version",
    "locale_read",
    "locales_for",
    "locked_tool_decisions",
    "media_router",
    "persona_payload",
    "persona_read",
    "router",
    "selectable_tool_keys",
    "skills_for",
    "tool_catalog",
    "tool_rules_for",
    "unavailable_tool_names",
    "version_read",
]
