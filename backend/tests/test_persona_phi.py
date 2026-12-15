"""Deterministic PHI/PII detector and scoped save policy (plan 87c §4.7)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.ai.personas.phi import scan_persona_payload
from app.ai.personas.service import PersonaError, PersonaService
from app.core import tenant_context
from app.core.database import AsyncSessionLocal
from app.models.audit_model import AuditEvent
from app.models.persona_model import AIPersona

MRN_TEXT = "Patient MRN 1234567 should be summarized."


def test_detector_flags_shapes_without_returning_the_text():
    verdict = scan_persona_payload(
        name="Helper",
        prompt_template=MRN_TEXT,
        language_notes="email jane.doe@example.org",
    )
    assert verdict.blocked
    names = verdict.field_names
    assert "prompt_template" in names
    assert "language_notes" in names
    payload = verdict.as_dict()
    assert "1234567" not in str(payload)
    assert "jane.doe" not in str(payload)
    assert payload["detector_version"]


def test_detector_covers_phone_dob_and_person_name_context():
    verdict = scan_persona_payload(
        prompt_template=(
            "Call +30 210 555 0100; DOB 1980-02-03; patient John Smith arrived."
        )
    )
    categories = {
        category for item in verdict.fields for category in item["categories"]
    }
    assert {"phone", "date_of_birth", "person_name"} <= categories


def test_detector_does_not_flag_clean_clinical_prose():
    verdict = scan_persona_payload(
        prompt_template="Summarize active problems, recent results and pending tasks."
    )
    assert not verdict.blocked


@pytest.mark.asyncio
async def test_system_scope_phi_is_blocked_and_not_saved(personas_on):
    with tenant_context.system_scope("test"):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            name = f"System {uuid.uuid4().hex[:8]}"
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="system",
                    tenant_id=None,
                    user_id=None,
                    actor_id=None,
                    name=name,
                    prompt_template=MRN_TEXT,
                )
            assert exc.value.code == "phi_detected"
            assert exc.value.status_code == 422
            assert "1234567" not in str(exc.value.fields)
            saved = await db.execute(select(AIPersona).where(AIPersona.name == name))
            assert saved.scalars().first() is None


@pytest.mark.asyncio
async def test_tenant_scope_phi_is_blocked(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.tenant_scope(tenant_id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="tenant",
                    tenant_id=tenant_id,
                    user_id=None,
                    actor_id=user.id,
                    name="Tenant PHI",
                    description="DOB 1980-02-03",
                )
            assert exc.value.code == "phi_detected"


@pytest.mark.asyncio
async def test_user_scope_requires_attestation_then_saves(personas_on, persona_scope):
    tenant_id, user = persona_scope
    with tenant_context.user_scope(tenant_id, user.id):
        async with AsyncSessionLocal() as db:
            svc = PersonaService(db)
            with pytest.raises(PersonaError) as exc:
                await svc.create(
                    scope="user",
                    tenant_id=tenant_id,
                    user_id=user.id,
                    actor_id=user.id,
                    name="User PHI",
                    prompt_template=MRN_TEXT,
                )
            assert exc.value.code == "phi_attestation_required"
            assert exc.value.status_code == 422

            persona = await svc.create(
                scope="user",
                tenant_id=tenant_id,
                user_id=user.id,
                actor_id=user.id,
                name="User PHI",
                prompt_template=MRN_TEXT,
                phi_attestation=True,
            )
            assert persona.id is not None

            rows = (
                await db.execute(
                    select(AuditEvent).where(AuditEvent.action == "persona.phi_attested")
                )
            ).scalars().all()
            assert rows
            for row in rows:
                assert "1234567" not in str(row.new_value)
