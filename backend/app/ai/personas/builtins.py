"""Seeded system personas for health (plan 87c §4.4).

The seed is idempotent by ``seed_key``: a row an admin edited is never
overwritten (the migration and the test-suite seed both skip an existing
key). The system default points at ``health-general`` and is inserted only
when the system scope has no default yet.

The seed data lives here so the migration and ``tests/conftest.py`` (which
truncates the database after migrating) share one source of truth. The
function takes a SQLAlchemy sync ``Connection``/``Engine.begin()`` and does
not commit — the caller owns the transaction.

Seeds carry no PHI and no patient-specific content. ``Ward handoff`` is the
read-only preset: it denies every ``propose_*`` HITL tool and keeps every
read tool plus the always-on ``ask_user``.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

#: Every ``propose_*`` HITL tool in health's chat catalog. A persona hides
#: them with ``mode='deny'``; the tools stay candidates for other personas.
PROPOSE_TOOL_KEYS: tuple[str, ...] = (
    "propose_anatomy_graph_generation",
    "propose_create_clinical_event",
    "propose_define_allergy",
    "propose_define_biomarker",
    "propose_define_medication",
    "propose_prescribe_medication",
    "propose_record_allergy",
    "propose_record_biomarker_result",
)

BUILTIN_PERSONAS: tuple[dict[str, Any], ...] = (
    {
        "seed_key": "health-general",
        "key": "health-general",
        "name": "General assistant",
        "description": "Balanced clinical assistant for everyday questions.",
        "icon": "sparkles",
        "accent": "ai",
        "prompt_template": "",
        "language_notes": "",
        "tool_rules": {},
    },
    {
        "seed_key": "health-clinical-study",
        "key": "health-clinical-study",
        "name": "Clinical study assistant",
        "description": "Explains clinical concepts and study material.",
        "icon": "book-open",
        "accent": "primary",
        "prompt_template": (
            "Explain clinical concepts and study material clearly and concisely. "
            "Use headings and examples where they help. Do not invent references "
            "or patient-specific facts."
        ),
        "language_notes": "",
        "tool_rules": {},
    },
    {
        "seed_key": "health-ward-handoff",
        "key": "health-ward-handoff",
        "name": "Ward handoff",
        "description": "Read-only summaries for shift handoff.",
        "icon": "heart-pulse",
        "accent": "success",
        "prompt_template": (
            "Summarize the patient's current status for a ward handoff. Keep it "
            "concise, factual and organized by active problems, recent results "
            "and pending tasks."
        ),
        "language_notes": "",
        "tool_rules": dict.fromkeys(PROPOSE_TOOL_KEYS, "deny"),
    },
)

SYSTEM_DEFAULT_SEED_KEY = "health-general"


def normalize_name(value: str) -> str:
    """``trim + NFKC + casefold + collapse whitespace`` (plan 87c §4.2)."""
    return " ".join(unicodedata.normalize("NFKC", value).strip().casefold().split())


def content_hash(
    *,
    prompt_template: str,
    response_language: str,
    language_notes: str,
    tool_rules: dict[str, str],
    generation_config: dict[str, Any] | None = None,
    default_locale: str = "en",
    skill_defaults: list[dict[str, Any]] | None = None,
    locale_variants: list[dict[str, Any]] | None = None,
    identity: dict[str, Any] | None = None,
) -> str:
    """Deterministic content digest for an immutable version.

    Optional identity/media/locale/generation inputs are folded in when
    supplied so a draft publish/diff detects identity-only edits (plan 244 §B).
    """
    payload: dict[str, Any] = {
        "prompt_template": prompt_template,
        "response_language": response_language,
        "language_notes": language_notes,
        "tool_rules": sorted(tool_rules.items()),
    }
    if generation_config:
        payload["generation_config"] = generation_config
    if default_locale and default_locale != "en":
        payload["default_locale"] = default_locale
    if skill_defaults:
        payload["skill_defaults"] = sorted(
            (
                {
                    "skill_key": item.get("skill_key"),
                    "activation": item.get("activation"),
                    "variables": item.get("variables") or {},
                    "priority": int(item.get("priority") or 0),
                    "skill_version_id": str(item.get("skill_version_id"))
                    if item.get("skill_version_id")
                    else None,
                }
                for item in skill_defaults
            ),
            key=lambda row: str(row["skill_key"]),
        )
    if locale_variants:
        payload["locale_variants"] = sorted(
            (
                {
                    "locale": item.get("locale"),
                    "name": item.get("name"),
                    "description": item.get("description") or "",
                    "language_notes": item.get("language_notes") or "",
                }
                for item in locale_variants
            ),
            key=lambda row: str(row["locale"]).casefold(),
        )
    if identity is not None:
        payload["identity"] = identity
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def seed_builtins(bind) -> dict[str, list[str] | bool]:
    """Insert the missing system personas and the system default.

    Returns ``{"inserted": [seed_key], "skipped": [seed_key],
    "default_inserted": bool}`` for the caller's log/assertions.
    """
    inserted: list[str] = []
    skipped: list[str] = []

    for spec in BUILTIN_PERSONAS:
        existing = bind.execute(
            text("SELECT id FROM ai_personas WHERE seed_key = :seed_key"),
            {"seed_key": spec["seed_key"]},
        ).first()
        if existing is not None:
            skipped.append(spec["seed_key"])
            continue

        persona_id = uuid.uuid4()
        version_id = uuid.uuid4()
        now = datetime.now(UTC)
        rules: dict[str, str] = dict(spec["tool_rules"])

        bind.execute(
            text(
                "INSERT INTO ai_personas ("
                'id, "key", seed_key, scope, tenant_id, user_id, name, '
                "name_normalized, description, icon, accent, status, deleted_at, "
                "current_version_id, forked_from_id, copyable, created_by, "
                "updated_by, created_at, updated_at"
                ") VALUES ("
                ":id, :key, :seed_key, 'system', NULL, NULL, :name, "
                ":name_normalized, :description, :icon, :accent, 'published', NULL, "
                "NULL, NULL, true, NULL, NULL, :now, :now"
                ")"
            ),
            {
                "id": persona_id,
                "key": spec["key"],
                "seed_key": spec["seed_key"],
                "name": spec["name"],
                "name_normalized": normalize_name(spec["name"]),
                "description": spec["description"],
                "icon": spec["icon"],
                "accent": spec["accent"],
                "now": now,
            },
        )
        bind.execute(
            text(
                "INSERT INTO ai_persona_versions ("
                "id, persona_id, version, default_locale, prompt_template, "
                "template_engine, variables_schema, response_language, "
                "language_notes, generation_config, content_hash, published_at, "
                "created_by, created_at"
                ") VALUES ("
                ":id, :persona_id, 1, 'en', :prompt_template, 'restricted', "
                "CAST(:variables_schema AS jsonb), 'auto', :language_notes, "
                "CAST(:generation_config AS jsonb), :content_hash, :published_at, "
                "NULL, :created_at"
                ")"
            ),
            {
                "id": version_id,
                "persona_id": persona_id,
                "prompt_template": spec["prompt_template"],
                "variables_schema": json.dumps({}),
                "language_notes": spec["language_notes"],
                "generation_config": json.dumps({}),
                "content_hash": content_hash(
                    prompt_template=spec["prompt_template"],
                    response_language="auto",
                    language_notes=spec["language_notes"],
                    tool_rules=rules,
                ),
                "published_at": now,
                "created_at": now,
            },
        )
        bind.execute(
            text("UPDATE ai_personas SET current_version_id = :version_id WHERE id = :id"),
            {"version_id": version_id, "id": persona_id},
        )
        for tool_key, mode in sorted(rules.items()):
            bind.execute(
                text(
                    "INSERT INTO ai_persona_tool_rules (id, version_id, tool_key, mode) "
                    "VALUES (:id, :version_id, :tool_key, :mode)"
                ),
                {
                    "id": uuid.uuid4(),
                    "version_id": version_id,
                    "tool_key": tool_key,
                    "mode": mode,
                },
            )
        inserted.append(spec["seed_key"])

    default_inserted = False
    has_system_default = bind.execute(
        text("SELECT 1 FROM ai_persona_defaults WHERE scope = 'system' LIMIT 1")
    ).first()
    if has_system_default is None:
        general_id = bind.execute(
            text("SELECT id FROM ai_personas WHERE seed_key = :seed_key"),
            {"seed_key": SYSTEM_DEFAULT_SEED_KEY},
        ).scalar_one_or_none()
        if general_id is not None:
            bind.execute(
                text(
                    "INSERT INTO ai_persona_defaults ("
                    "id, scope, tenant_id, user_id, persona_id, locked, created_by, "
                    "created_at"
                    ") VALUES (:id, 'system', NULL, NULL, :persona_id, false, NULL, :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "persona_id": general_id,
                    "now": datetime.now(UTC),
                },
            )
            default_inserted = True

    return {
        "inserted": inserted,
        "skipped": skipped,
        "default_inserted": default_inserted,
    }
