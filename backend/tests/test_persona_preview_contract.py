"""Cross-checked persona preview contract vectors (plan 253 QA)."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

from app.ai.personas.builtins import content_hash
from app.ai.personas.service import slugify_key
from app.models.enums import Role
from tests._auth_helpers import auth_headers, create_user, make_user_headers


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Ward Handoff", "ward-handoff"),
        ("  Ärzte  Team ", "arzte-team"),
        ("Straße", "strasse"),
        ("Ομάδα Υγείας", "p-persona"),
        ("医生助手", "p-persona"),
        ("ab", "ab"),
        ("a", "a-persona"),
        ("---", "p-persona"),
        ("A" * 70, "a" * 64),
    ],
)
def test_preview_key_slugify_vectors(name: str, expected: str):
    assert slugify_key(name) == expected


def test_preview_content_hash_vectors():
    first = content_hash(
        prompt_template="Hello {{user.first_name}}, today is {{today}}.",
        response_language="auto",
        language_notes="Be concise.",
        tool_rules={"get_patient_summary": "allow", "search_medications": "deny"},
        generation_config={"temperature": 0.7, "max_tokens": 1024, "stop": ["END"]},
        default_locale="en",
        skill_defaults=[
            {
                "skill_key": "clinical-summary",
                "skill_version_id": None,
                "activation": "always",
                "variables": {"lang": "en"},
                "priority": 1,
            }
        ],
        locale_variants=[
            {
                "locale": "el",
                "name": "Παράδοση βάρδιας",
                "description": "Περίληψη",
                "language_notes": "",
            }
        ],
        identity={
            "name": "Ward handoff",
            "description": "Read-only summaries",
            "icon": "heart-pulse",
            "accent": "success",
            "avatar": None,
            "tags": [{"label": "Cardiology", "icon": "heart"}],
        },
    )
    assert first == "6c52bed30e79db234eef7d7a761f33ca580be437fb8e663f8c34144640c3cb0a"

    second = content_hash(
        prompt_template="Hello {{user.first_name}}",
        response_language="auto",
        language_notes="",
        tool_rules={},
        identity={
            "name": "General assistant",
            "description": "Balanced help.",
            "icon": "sparkles",
            "accent": "neutral",
            "avatar": None,
            "tags": [],
        },
    )
    assert second == "f1083c3781b6153471411710ba583ffe78e296e56dfef6e58c6b6a1d06c760ee"


@pytest.mark.asyncio
async def test_persona_read_exposes_created_by_and_source_description(
    personas_on, async_client: AsyncClient
):
    user, headers = await make_user_headers(role=Role.USER)
    created = await async_client.post(
        "/api/v1/personas",
        json={
            "name": f"Authored {uuid.uuid4().hex[:8]}",
            "description": "Hand-authored copy.",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["created_by"] == str(user.id)
    assert body["source_description"] is None

    sysadmin = await create_user(role=Role.SYSTEM_ADMIN)
    sys_headers = await auth_headers(sysadmin, step_up=True)
    listing = await async_client.get("/api/v1/admin/system/personas", headers=sys_headers)
    assert listing.status_code == 200, listing.text
    seed = next(row for row in listing.json() if row["key"] == "health-general")
    assert seed["created_by"] is None
    assert seed["source_description"] == "Balanced clinical assistant for everyday questions."
