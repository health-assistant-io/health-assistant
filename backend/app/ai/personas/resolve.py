"""Persona resolution and turn snapshot (plan 87c §4.5.3-§4.5.4).

Resolution order: the conversation's pinned persona, then the user default,
the tenant default, the system default, and finally the code-owned base prompt
(health has no built-in DB row). Version selection prefers the persona's
current published version and otherwise its latest published version, so an
archived persona keeps serving existing conversations without becoming
selectable for new ones.

The snapshot is frozen for the whole turn (including tool rounds and HITL
resume): clock, locale, user/tenant display values, response language and tool
policy are recorded once. Only ids, hashes and the non-PHI variable snapshot
are persisted on ``chat_messages.metadata_json`` — never the rendered prompt.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.personas import render
from app.ai.personas.audit import (
    PERSONA_FALLBACK,
    PERSONA_SELECTED,
    audit_persona,
)
from app.core.config import settings
from app.models.persona_model import (
    AIPersona,
    AIPersonaDefault,
    AIPersonaLocale,
    AIPersonaToolRule,
    AIPersonaVersion,
)
from app.models.system_setting import SystemSetting

logger = logging.getLogger(__name__)

PERSONAS_ENABLED_SETTING = "ai.personas_enabled"

#: The health product allowlist (plan 87c §4.7). Deliberately excludes
#: ``conversation.title``/``page.route``, every ``patient.*`` token and every
#: environment/request/settings value.
HEALTH_PERSONA_VARIABLES: tuple[str, ...] = (
    "now",
    "today",
    "time",
    "timezone",
    "day_of_week",
    "locale",
    "ui_locale",
    "user.display_name",
    "user.first_name",
    "tenant.name",
    "product.name",
    "product.version",
    "response_language",
)

_SCOPE_LADDER = ("user", "tenant", "system")


class PersonaUnavailable(Exception):
    """A pinned persona is deleted/tombstoned (send is refused with 409)."""

    code = "persona_unavailable"
    status_code = 409

    def __init__(self, detail: str = "This persona is no longer available."):
        super().__init__(detail)
        self.detail = detail


@dataclass
class PersonaSnapshot:
    """The frozen persona state of one turn."""

    enabled: bool = False
    persona_id: UUID | None = None
    persona_key: str | None = None
    persona_name: str | None = None
    persona_scope: str | None = None
    version_id: UUID | None = None
    version_number: int | None = None
    content_hash: str | None = None
    locale: str = "en"
    locale_id: UUID | None = None
    locale_name: str | None = None
    locale_description: str | None = None
    prompt_template: str = ""
    variables_schema: Mapping[str, Any] = field(default_factory=dict)
    response_language: str = "auto"
    language_notes: str = ""
    tool_rules: tuple[dict[str, Any], ...] = ()
    skill_version_ids: tuple[str, ...] = ()
    tool_policy_hash: str | None = None
    prompt_hash: str | None = None
    variable_snapshot: Mapping[str, Any] = field(default_factory=dict)
    bound_tool_keys: tuple[str, ...] = ()
    fallback_from: str | None = None
    fallback_to: str | None = None
    source: str = "builtin"

    @property
    def is_persona(self) -> bool:
        return self.persona_id is not None

    def overlay_text(self) -> str:
        """Render the persona overlay for this frozen snapshot.

        A render failure falls back to the same persona's last published
        version (whose template is carried by the caller) and, if even that
        fails, to an empty overlay — never to another persona and never to an
        empty *base* prompt.
        """
        if not self.prompt_template:
            return ""
        version = {
            "prompt_template": self.prompt_template,
            "variables_schema": dict(self.variables_schema),
        }
        try:
            return render.render_persona(
                version, dict(self.variable_snapshot), HEALTH_PERSONA_VARIABLES
            )
        except render.TemplateError as exc:
            logger.warning(
                "persona render failed (%s v%s): %s",
                self.persona_key,
                self.version_number,
                exc.code,
            )
            return ""

    def to_metadata(self) -> dict[str, Any]:
        """The persisted attribution/snapshot (ids, hashes, no prompt text)."""
        return {
            "persona_id": str(self.persona_id) if self.persona_id else None,
            "persona_name": (self.persona_name or None),
            "persona_version_id": str(self.version_id) if self.version_id else None,
            "persona_locale": self.locale,
            "persona_locale_id": str(self.locale_id) if self.locale_id else None,
            "prompt_hash": self.prompt_hash,
            "skill_version_ids": list(self.skill_version_ids),
            "bound_tool_keys": list(self.bound_tool_keys),
            "tool_policy_hash": self.tool_policy_hash,
            "variable_snapshot": dict(self.variable_snapshot),
            "fallback_from": self.fallback_from,
            "fallback_to": self.fallback_to,
        }

    def with_prompt_hash(self, prompt_hash: str) -> PersonaSnapshot:
        return replace(self, prompt_hash=prompt_hash)


def personas_flag_enabled(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "on", "yes"}
    return False


async def personas_enabled(db: AsyncSession) -> bool:
    """Read ``ai.personas_enabled`` (default off, per plan 87c §8)."""
    value = await SystemSetting.get_value(db, PERSONAS_ENABLED_SETTING)
    return personas_flag_enabled(value)


def _as_uuid(value: Any) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _visible(persona: AIPersona, tenant_id: UUID | None, user_id: UUID | None) -> bool:
    if persona.scope == "system":
        return True
    if persona.scope == "tenant":
        return persona.tenant_id == tenant_id
    if persona.scope == "user":
        return persona.tenant_id == tenant_id and persona.user_id == user_id
    return False


async def _load_persona(db: AsyncSession, persona_id: UUID) -> AIPersona | None:
    result = await db.execute(select(AIPersona).where(AIPersona.id == persona_id))
    return result.scalars().first()


async def _load_default(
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
    result = await db.execute(stmt)
    return result.scalars().first()


async def _load_published_version(
    db: AsyncSession, persona: AIPersona
) -> AIPersonaVersion | None:
    if persona.current_version_id:
        result = await db.execute(
            select(AIPersonaVersion).where(
                AIPersonaVersion.id == persona.current_version_id,
                AIPersonaVersion.persona_id == persona.id,
            )
        )
        version = result.scalars().first()
        if version is not None and version.published_at is not None:
            return version
    result = await db.execute(
        select(AIPersonaVersion)
        .where(
            AIPersonaVersion.persona_id == persona.id,
            AIPersonaVersion.published_at.is_not(None),
        )
        .order_by(AIPersonaVersion.version.desc())
        .limit(1)
    )
    return result.scalars().first()


async def _load_locale(
    db: AsyncSession, version_id: UUID, locale: str
) -> AIPersonaLocale | None:
    result = await db.execute(
        select(AIPersonaLocale)
        .where(
            AIPersonaLocale.version_id == version_id,
            AIPersonaLocale.locale == locale,
            AIPersonaLocale.status == "published",
        )
        .order_by(AIPersonaLocale.revision.desc())
        .limit(1)
    )
    return result.scalars().first()


def _timezone_name(*, user_timezone: str | None, tenant_timezone: str | None) -> str:
    return user_timezone or tenant_timezone or "UTC"


def build_variable_snapshot(
    *,
    now: datetime,
    locale: str,
    response_language: str,
    timezone_name: str,
    user_name: str | None = None,
    tenant_name: str | None = None,
) -> dict[str, Any]:
    """Freeze the health allowlist values for the whole turn."""
    try:
        tz = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = UTC
        timezone_name = "UTC"
    local = now.astimezone(tz)
    first_name = (user_name or "").strip().split(" ")[0] if (user_name or "").strip() else ""
    return {
        "now": local.isoformat(),
        "today": local.date().isoformat(),
        "time": local.strftime("%H:%M"),
        "timezone": timezone_name,
        "day_of_week": local.strftime("%A"),
        "locale": locale,
        "ui_locale": locale,
        "user": {
            "display_name": user_name or "",
            "first_name": first_name,
        },
        "tenant": {"name": tenant_name or ""},
        "product": {"name": settings.APP_NAME, "version": settings.VERSION},
        "response_language": response_language,
    }


async def _choose_version_and_locale(
    db: AsyncSession,
    *,
    persona: AIPersona,
    requested_locale: str | None,
) -> tuple[AIPersonaVersion | None, str, AIPersonaLocale | None]:
    version = await _load_published_version(db, persona)
    if version is None:
        return None, requested_locale or "en", None
    locale = requested_locale or version.default_locale or "en"
    locale_row = await _load_locale(db, version.id, locale)
    if locale_row is None and locale != version.default_locale:
        # Fall back to the canonical version locale, never a raw key.
        locale = version.default_locale or "en"
        locale_row = await _load_locale(db, version.id, locale)
    return version, locale, locale_row


async def _render_overlay(
    db: AsyncSession,
    *,
    persona: AIPersona | None,
    version: AIPersonaVersion | None,
    variable_snapshot: Mapping[str, Any],
) -> tuple[str, str | None, str | None]:
    """Render the canonical template with same-persona last-good fallback."""
    if persona is None or version is None:
        return "", "version" if persona is not None else None, "base"
    primary = {
        "prompt_template": version.prompt_template,
        "variables_schema": dict(version.variables_schema or {}),
    }
    try:
        if not version.prompt_template:
            return "", None, None
        return (
            render.render_persona(primary, dict(variable_snapshot), HEALTH_PERSONA_VARIABLES),
            None,
            None,
        )
    except render.TemplateError as exc:
        logger.warning(
            "persona render fallback for %s v%s: %s",
            persona.key,
            version.version,
            exc.code,
        )
    fallback = await db.execute(
        select(AIPersonaVersion)
        .where(
            AIPersonaVersion.persona_id == persona.id,
            AIPersonaVersion.id != version.id,
            AIPersonaVersion.published_at.is_not(None),
        )
        .order_by(AIPersonaVersion.version.desc())
        .limit(1)
    )
    last_good = fallback.scalars().first()
    if last_good is not None:
        try:
            return (
                render.render_persona(
                    {
                        "prompt_template": last_good.prompt_template,
                        "variables_schema": dict(last_good.variables_schema or {}),
                    },
                    dict(variable_snapshot),
                    HEALTH_PERSONA_VARIABLES,
                ),
                "version",
                "last_good",
            )
        except render.TemplateError:
            pass
    return "", "version", "base"


async def resolve_turn_persona(
    db: AsyncSession,
    *,
    session: Any | None,
    tenant_id: UUID | None,
    user_id: UUID | None,
    request_locale: str | None = None,
    request_cache: dict[str, PersonaSnapshot] | None = None,
    enabled: bool | None = None,
    now: datetime | None = None,
    user_name: str | None = None,
    tenant_name: str | None = None,
    user_timezone: str | None = None,
    tenant_timezone: str | None = None,
) -> PersonaSnapshot:
    """Resolve the turn persona and freeze its snapshot.

    Raises :class:`PersonaUnavailable` only for a pinned deleted persona; a
    missing default chain continues down the ladder to the built-in base.
    """
    if enabled is None:
        enabled = await personas_enabled(db)
    if not enabled:
        return PersonaSnapshot(enabled=False)

    session_id = getattr(session, "id", None)
    cache_key = f"{tenant_id}:{user_id}:{session_id}:{request_locale or ''}"
    if request_cache is not None and cache_key in request_cache:
        return request_cache[cache_key]

    pinned_id = _as_uuid(getattr(session, "persona_id", None))
    persona: AIPersona | None = None
    if pinned_id is not None:
        persona = await _load_persona(db, pinned_id)
        if persona is None or not _visible(persona, tenant_id, user_id):
            raise PersonaUnavailable()
        if persona.deleted_at is not None:
            raise PersonaUnavailable()
    else:
        for scope in _SCOPE_LADDER:
            default = await _load_default(
                db, scope=scope, tenant_id=tenant_id, user_id=user_id
            )
            if default is None:
                continue
            candidate = await _load_persona(db, default.persona_id)
            if candidate is None or candidate.deleted_at is not None:
                continue
            if candidate.status != "published":
                continue
            if not _visible(candidate, tenant_id, user_id):
                continue
            persona = candidate
            break

    if persona is None:
        snapshot = PersonaSnapshot(
            enabled=True,
            locale=request_locale or "en",
            variable_snapshot=build_variable_snapshot(
                now=now or datetime.now(UTC),
                locale=request_locale or "en",
                response_language="auto",
                timezone_name=_timezone_name(
                    user_timezone=user_timezone, tenant_timezone=tenant_timezone
                ),
                user_name=user_name,
                tenant_name=tenant_name,
            ),
            source="builtin",
        )
        if request_cache is not None:
            request_cache[cache_key] = snapshot
        return snapshot

    version, locale, locale_row = await _choose_version_and_locale(
        db,
        persona=persona,
        requested_locale=request_locale
        or getattr(session, "persona_locale", None),
    )
    response_language = version.response_language if version is not None else "auto"
    language_notes = (
        (locale_row.language_notes if locale_row is not None else None)
        or (version.language_notes if version is not None else "")
        or ""
    )
    variable_snapshot = build_variable_snapshot(
        now=now or datetime.now(UTC),
        locale=locale,
        response_language=response_language,
        timezone_name=_timezone_name(
            user_timezone=user_timezone, tenant_timezone=tenant_timezone
        ),
        user_name=user_name,
        tenant_name=tenant_name,
    )
    # Render once here to record the fallback outcome; composition renders the
    # same frozen snapshot again (pure and cheap) so the overlay is not stored.
    _, fallback_from, fallback_to = await _render_overlay(
        db, persona=persona, version=version, variable_snapshot=variable_snapshot
    )
    tool_rules: list[dict[str, Any]] = []
    if version is not None:
        # Tool rules are immutable per version and frozen into the snapshot.
        rules = await db.execute(
            select(AIPersonaToolRule).where(AIPersonaToolRule.version_id == version.id)
        )
        tool_rules = [
            {"tool_key": rule.tool_key, "mode": rule.mode}
            for rule in rules.scalars().all()
        ]
    snapshot = PersonaSnapshot(
        enabled=True,
        persona_id=persona.id,
        persona_key=persona.key,
        persona_name=(locale_row.name if locale_row is not None else None) or persona.name,
        persona_scope=persona.scope,
        version_id=version.id if version is not None else None,
        version_number=version.version if version is not None else None,
        content_hash=version.content_hash if version is not None else None,
        locale=locale,
        locale_id=locale_row.id if locale_row is not None else None,
        locale_name=locale_row.name if locale_row is not None else None,
        locale_description=locale_row.description if locale_row is not None else None,
        prompt_template=version.prompt_template if version is not None else "",
        variables_schema=dict(version.variables_schema or {}) if version is not None else {},
        response_language=response_language,
        language_notes=language_notes,
        tool_rules=tuple(tool_rules),
        variable_snapshot=variable_snapshot,
        fallback_from=fallback_from,
        fallback_to=fallback_to,
        source="persona",
    )
    if request_cache is not None:
        request_cache[cache_key] = snapshot
    # Selection/fallback are observations on the caller's transaction; they
    # never refuse an otherwise safe turn.
    await audit_persona(
        db,
        action=PERSONA_SELECTED if fallback_from is None else PERSONA_FALLBACK,
        tenant_id=tenant_id,
        user_id=user_id,
        resource_id=persona.id,
        scope=persona.scope,
        version=snapshot.version_number,
        content_hash=snapshot.content_hash,
        fallback_from=fallback_from,
        fallback_to=fallback_to,
        required=False,
    )
    return snapshot


async def rehydrate_snapshot(
    db: AsyncSession,
    metadata: Mapping[str, Any] | None,
    *,
    session: Any | None = None,
    tenant_id: UUID | None = None,
    user_id: UUID | None = None,
    request_locale: str | None = None,
    user_name: str | None = None,
    tenant_name: str | None = None,
    user_timezone: str | None = None,
    tenant_timezone: str | None = None,
) -> PersonaSnapshot | None:
    """Rebuild a frozen snapshot from ``chat_messages.metadata_json.persona``.

    The persisted document deliberately has no prompt text, so the canonical
    template is fetched by version id and rendered with the recorded variable
    snapshot. A missing version falls back to resolving the session's current
    persona (same source order); a missing/invalid document yields ``None``.
    """
    record = (metadata or {}).get("persona") if isinstance(metadata, Mapping) else None
    if not isinstance(record, Mapping):
        return None
    persona_id = _as_uuid(record.get("persona_id"))
    version_id = _as_uuid(record.get("persona_version_id"))
    if persona_id is None:
        return None
    persona = await _load_persona(db, persona_id)
    version = None
    if version_id is not None:
        result = await db.execute(
            select(AIPersonaVersion).where(
                AIPersonaVersion.id == version_id,
                AIPersonaVersion.persona_id == persona_id,
            )
        )
        version = result.scalars().first()
    if persona is None or version is None:
        return await resolve_turn_persona(
            db,
            session=session,
            tenant_id=tenant_id,
            user_id=user_id,
            request_locale=request_locale,
            user_name=user_name,
            tenant_name=tenant_name,
            user_timezone=user_timezone,
            tenant_timezone=tenant_timezone,
        )
    locale = str(record.get("persona_locale") or version.default_locale or "en")
    locale_row = await _load_locale(db, version.id, locale)
    variable_snapshot = record.get("variable_snapshot")
    if not isinstance(variable_snapshot, Mapping):
        variable_snapshot = build_variable_snapshot(
            now=datetime.now(UTC),
            locale=locale,
            response_language=version.response_language,
            timezone_name=_timezone_name(
                user_timezone=user_timezone, tenant_timezone=tenant_timezone
            ),
            user_name=user_name,
            tenant_name=tenant_name,
        )
    rules_result = await db.execute(
        select(AIPersonaToolRule).where(AIPersonaToolRule.version_id == version.id)
    )
    rules = list(rules_result.scalars().all())
    recorded_name = record.get("persona_name")
    display_name = (
        recorded_name
        if isinstance(recorded_name, str) and recorded_name.strip()
        else ((locale_row.name if locale_row is not None else None) or persona.name)
    )
    return PersonaSnapshot(
        enabled=True,
        persona_id=persona.id,
        persona_key=persona.key,
        persona_name=display_name,
        persona_scope=persona.scope,
        version_id=version.id,
        version_number=version.version,
        content_hash=version.content_hash,
        locale=locale,
        locale_id=locale_row.id if locale_row is not None else None,
        locale_name=locale_row.name if locale_row is not None else None,
        locale_description=locale_row.description if locale_row is not None else None,
        prompt_template=version.prompt_template,
        variables_schema=dict(version.variables_schema or {}),
        response_language=version.response_language,
        language_notes=(locale_row.language_notes if locale_row is not None else None)
        or version.language_notes,
        tool_rules=tuple(
            {"tool_key": rule.tool_key, "mode": rule.mode}
            for rule in rules
        ),
        tool_policy_hash=record.get("tool_policy_hash"),
        prompt_hash=record.get("prompt_hash"),
        variable_snapshot=dict(variable_snapshot),
        bound_tool_keys=tuple(record.get("bound_tool_keys") or ()),
        fallback_from=record.get("fallback_from"),
        fallback_to=record.get("fallback_to"),
        source="persona",
    )


def snapshot_from_metadata(metadata: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The raw persisted persona document (for tests/inspection)."""
    if not isinstance(metadata, Mapping):
        return None
    record = metadata.get("persona")
    return record if isinstance(record, Mapping) else None


__all__ = [
    "HEALTH_PERSONA_VARIABLES",
    "PERSONAS_ENABLED_SETTING",
    "PersonaSnapshot",
    "PersonaUnavailable",
    "build_variable_snapshot",
    "personas_enabled",
    "personas_flag_enabled",
    "rehydrate_snapshot",
    "resolve_turn_persona",
    "snapshot_from_metadata",
]
