"""Closed vocabularies for the health persona tables (data-model §6).

The database mirrors each vocabulary as a CHECK constraint; the model column
is a non-native ``sa.Enum`` so the CHECK has a single source of truth.
"""

from __future__ import annotations

import enum

from sqlalchemy import Enum as SQLEnum


class PersonaScope(enum.StrEnum):
    SYSTEM = "system"
    TENANT = "tenant"
    USER = "user"


class PersonaStatus(enum.StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class LocaleStatus(enum.StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    SUPERSEDED = "superseded"


class LocaleSource(enum.StrEnum):
    AUTHORED = "authored"
    MACHINE = "machine"


class TemplateEngine(enum.StrEnum):
    RESTRICTED = "restricted"
    JINJA_SANDBOXED = "jinja_sandboxed"


class ToolMode(enum.StrEnum):
    INHERIT = "inherit"
    ALLOW = "allow"
    DENY = "deny"


class Activation(enum.StrEnum):
    ALWAYS = "always"
    AVAILABLE = "available"
    MANUAL = "manual"
    OFF = "off"


class ToolDecision(enum.StrEnum):
    ALLOW = "allow"
    DENY = "deny"


class AllowlistMode(enum.StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class PersonaIcon(enum.StrEnum):
    SPARKLES = "sparkles"
    COMPASS = "compass"
    BRIEFCASE = "briefcase"
    GRADUATION_CAP = "graduation-cap"
    HEART_PULSE = "heart-pulse"
    SEARCH = "search"
    FOCUS = "focus"
    BOOK_OPEN = "book-open"
    MESSAGE_CIRCLE = "message-circle"
    WAND = "wand"


class PersonaAccent(enum.StrEnum):
    PRIMARY = "primary"
    AI = "ai"
    SUCCESS = "success"
    WARNING = "warning"
    NEUTRAL = "neutral"


class MediaKind(enum.StrEnum):
    AVATAR = "avatar"
    TAG = "tag"


def persona_enum(enum_cls: type[enum.StrEnum], length: int) -> SQLEnum:
    """A varchar-backed enum whose CHECK stays the migration's named check."""
    return SQLEnum(
        enum_cls,
        native_enum=False,
        create_constraint=False,
        values_callable=lambda cls: [member.value for member in cls],
        length=length,
    )
