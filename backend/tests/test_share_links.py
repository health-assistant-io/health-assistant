"""W3.4 — bridge summary + share-link management.

The summary route returns the app-shaped projection (sections, source ids,
counts, generated_at, locale) and re-checks patient reach before touching the
authorization-blind cache. Share links require ``patient:grant`` + ADMIN reach;
when the patient is linked to a user that user must also be the connector's
human owner, while an unowned patient is managed by whoever holds ADMIN reach
(the custodian). Only hashes are stored, the passcode is returned once, and
deleting the minting integration revokes the link.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.errors import AuthorizationError
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.extensions.sdk import BridgeError
from app.models.enums import IntegrationStatus
from app.models.fhir.patient import Observation, Patient
from app.models.patient_access_grant import (
    GrantPermission,
    GrantSource,
    GrantStatus,
    PatientAccessGrant,
)
from app.models.share_link import ShareLink, ShareLinkStatus
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from tests._principal_helpers import narrow_principal


@pytest.fixture(autouse=True)
def _enable_w34(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_SUMMARY_ENABLED", True)
    monkeypatch.setattr(settings, "BRIDGE_SHARE_ENABLED", True)


def _request(body: dict | None = None, headers: dict | None = None) -> MagicMock:
    req = MagicMock()
    req.query_params = {}
    req.headers = headers or {}
    req.json = AsyncMock(return_value=body or {})
    return req


@pytest_asyncio.fixture
async def world():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Share", slug=f"sh-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=owner_id,
                email=f"share-{owner_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
                full_name="Maria Owner",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                name={"family": "Owner", "given": ["Maria"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_id,
                provider="health_assistant_bridge",
                status=IntegrationStatus.ACTIVE,
                user_config={},
            )
        )
        await db.flush()
        db.add(
            Observation(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                patient_id=patient_id,
                status="final",
                code={"text": "Potassium"},
                subject={"reference": f"Patient/{patient_id}"},
                effective_datetime=__import__("datetime").datetime(
                    2026, 11, 11, 9, tzinfo=__import__("datetime").UTC
                ),
                value_quantity={"value": 6.2, "unit": "mmol/L"},
                reference_range=[{"low": {"value": 3.5}, "high": {"value": 5.1}}],
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
    return {
        "tenant_id": tenant_id,
        "owner_id": owner_id,
        "patient_id": patient_id,
        "integration_id": integration_id,
        "integration": integration,
    }


async def _summary(world, body=None):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        world["integration"], "summary", "POST", _request(body or {"format": "html"})
    )


async def _create(world, body=None):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        world["integration"], "share-links", "POST", _request(body or {})
    )


async def _list(world):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        world["integration"], "share-links", "GET", _request()
    )


async def _revoke(world, link_id):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        world["integration"], f"share-links/{link_id}", "DELETE", _request()
    )


async def _new_patient(world, *, user_id=None):
    """A patient in the world tenant, unowned unless ``user_id`` is given."""
    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=world["tenant_id"],
                user_id=user_id,
                name={"family": "Patient"},
                gender="UNKNOWN",
            )
        )
        await db.commit()
    return patient_id


async def _new_integration(world, *, patient_id, user_id):
    """A bridge integration in the world tenant bound to ``patient_id``."""
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=world["tenant_id"],
                user_id=user_id,
                patient_id=patient_id,
                provider="health_assistant_bridge",
                status=IntegrationStatus.ACTIVE,
                user_config={},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        return (
            await db.execute(
                select(UserIntegration).where(UserIntegration.id == integration_id)
            )
        ).scalar_one()


async def _call(integration, path, method, body=None):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        integration, path, method, _request(body or {})
    )


@pytest.mark.asyncio
async def test_summary_returns_app_payload_with_source_ids(world):
    body = await _summary(
        world,
        {
            "since": "2026-01-01",
            "format": "html",
        },
    )

    assert body["patient"]["display_name"] == "Maria Owner"
    assert body["since"] == "2026-01-01"
    assert body["generated_at"]
    assert body["locale"] == "en"
    assert body["has_data"] is True
    assert body["counts"] == {}
    assert [section["kind"] for section in body["sections"]] == [
        "changes",
        "conditions",
        "medications",
        "allergies",
        "vaccines",
        "results",
        "visits",
    ]
    results = body["sections"][5]["items"]
    assert results and results[0]["label"] == "Potassium"
    assert results[0]["source"]["kind"] == "observation"
    assert results[0]["source"]["id"]
    assert results[0]["range"] == {"low": 3.5, "high": 5.1}
    for section in body["sections"]:
        for item in section["items"]:
            assert item["source"]["id"], "every item traces to a source row"


@pytest.mark.asyncio
async def test_summary_requires_clinical_read(world):
    async with AsyncSessionLocal() as db:
        await narrow_principal(db, world["integration"], ["patient:read"])
        await db.commit()

    with pytest.raises(AuthorizationError) as exc:
        await _summary(world)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_summary_flag_off_404(world, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_SUMMARY_ENABLED", False)
    with pytest.raises(BridgeError) as exc:
        await _summary(world)
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_create_honours_since_and_locale(world):
    since = (dt.date.today() - dt.timedelta(days=90)).isoformat()
    created = await _create(world, {"since": since, "locale": "el"})

    assert created["since"] == since
    assert created["locale"] == "el"
    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, uuid.UUID(created["id"]))
        assert '<html lang="el">' in row.snapshot_html
        assert '<html lang="en">' not in row.snapshot_html
        assert "Σύνοψη επίσκεψης" in row.snapshot_html
        assert "Visit summary" not in row.snapshot_html


@pytest.mark.asyncio
async def test_create_clamps_locale_and_freezes_snapshot(world):
    created = await _create(world, {"locale": "fr-FR"})

    assert created["locale"] == "fr"
    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, uuid.UUID(created["id"]))
        assert '<html lang="fr">' in row.snapshot_html
        assert '<html lang="fr-FR">' not in row.snapshot_html
        assert "Résumé de la consultation" in row.snapshot_html
        assert "Partagé depuis Health Assistant" in row.snapshot_html


@pytest.mark.asyncio
async def test_summary_body_locale_takes_precedence_and_rejects_garbage(world):
    provider = HealthAssistantBridgeProvider()
    body = await provider.handle_api_request(
        world["integration"],
        "summary",
        "POST",
        _request(
            {"format": "html", "locale": "de-DE"},
            headers={"accept-language": "el-GR"},
        ),
    )
    assert body["locale"] == "de"

    from_header = await provider.handle_api_request(
        world["integration"],
        "summary",
        "POST",
        _request({"format": "html"}, headers={"accept-language": "el-GR"}),
    )
    assert from_header["locale"] == "el"

    unknown_header = await provider.handle_api_request(
        world["integration"],
        "summary",
        "POST",
        _request({"format": "html"}, headers={"accept-language": "pt-BR"}),
    )
    assert unknown_header["locale"] == "en"

    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            world["integration"],
            "summary",
            "POST",
            _request({"format": "html", "locale": "not a locale!"}),
        )
    assert (exc.value.status_code, exc.value.code) == (422, "validation")


@pytest.mark.asyncio
async def test_create_rejects_since_outside_the_summary_window(world):
    old = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    future = (dt.date.today() + dt.timedelta(days=1)).isoformat()

    for value in (old, future):
        with pytest.raises(BridgeError) as exc:
            await _create(world, {"since": value, "locale": "en"})
        assert (exc.value.status_code, exc.value.code) == (422, "validation")


@pytest.mark.asyncio
async def test_create_rejects_an_invalid_locale(world):
    with pytest.raises(BridgeError) as exc:
        await _create(world, {"locale": "not a locale!"})
    assert (exc.value.status_code, exc.value.code) == (422, "validation")


@pytest.mark.asyncio
async def test_create_returns_fragment_url_and_passcode_once(world):
    created = await _create(world, {"expiry_days": 7, "passcode_length": 6})

    assert created["status"] == "active"
    assert created["max_attempts"] == 20
    assert created["lockout_minutes"] == 15
    assert len(created["passcode"]) == 6 and created["passcode"].isdigit()
    assert "/share#" in created["url"]
    token = created["url"].split("#", 1)[1]
    assert token and token not in created["url"].split("#", 1)[0]

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(ShareLink).where(ShareLink.id == uuid.UUID(created["id"])))
        ).scalar_one()
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert row.passcode_hash != created["passcode"]
        assert row.passcode_hash.startswith("$2")
        assert row.snapshot_html
        assert row.created_by_user_id == world["owner_id"]
        assert row.created_by_integration_id == world["integration_id"]

    listed = await _list(world)
    assert [item["id"] for item in listed["data"]] == [created["id"]]
    serialized = str(listed)
    assert "token" not in serialized
    assert created["passcode"] not in serialized
    assert token not in serialized


@pytest.mark.asyncio
async def test_create_requires_grant_permission_not_clinical_read(world):
    async with AsyncSessionLocal() as db:
        await narrow_principal(db, world["integration"], ["clinical:read"])
        await db.commit()

    with pytest.raises(AuthorizationError) as exc:
        await _create(world)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_admin_grant_holder_cannot_mint_owner_link(world):
    """A non-owner with an ADMIN-level grant cannot create/list/revoke links."""
    grantee_id = uuid.uuid4()
    grantee_integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserModel(
                id=grantee_id,
                email=f"grantee-{grantee_id.hex[:6]}@test.local",
                tenant_id=world["tenant_id"],
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            PatientAccessGrant(
                tenant_id=world["tenant_id"],
                patient_id=world["patient_id"],
                grantee_user_id=grantee_id,
                permission=GrantPermission.ADMIN,
                source=GrantSource.ADMIN,
                status=GrantStatus.ACTIVE,
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=grantee_integration_id,
                tenant_id=world["tenant_id"],
                user_id=grantee_id,
                patient_id=world["patient_id"],
                provider="health_assistant_bridge",
                status=IntegrationStatus.ACTIVE,
                user_config={},
            )
        )
        await db.commit()
    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(
                select(UserIntegration).where(UserIntegration.id == grantee_integration_id)
            )
        ).scalar_one()

    provider = HealthAssistantBridgeProvider()
    with pytest.raises(AuthorizationError) as exc:
        await provider.handle_api_request(
            integration, "share-links", "POST", _request({})
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_unowned_patient_admin_can_create_link(world):
    """An unowned record has no other owner: ADMIN reach makes the caller its custodian."""
    patient_id = await _new_patient(world)
    integration = await _new_integration(
        world, patient_id=patient_id, user_id=world["owner_id"]
    )

    created = await _call(integration, "share-links", "POST")

    assert created["status"] == "active"
    assert "/share#" in created["url"]
    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, uuid.UUID(created["id"]))
        assert row.patient_id == patient_id
        assert row.created_by_user_id == world["owner_id"]


@pytest.mark.asyncio
async def test_unowned_patient_read_only_reach_still_refused(world):
    """The ADMIN gate still bites: a READ grant cannot mint a link for an unowned record."""
    user_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserModel(
                id=user_id,
                email=f"reader-{user_id.hex[:6]}@test.local",
                tenant_id=world["tenant_id"],
                role="USER",
            )
        )
        await db.commit()
    patient_id = await _new_patient(world)
    async with AsyncSessionLocal() as db:
        db.add(
            PatientAccessGrant(
                tenant_id=world["tenant_id"],
                patient_id=patient_id,
                grantee_user_id=user_id,
                permission=GrantPermission.READ,
                source=GrantSource.ADMIN,
                status=GrantStatus.ACTIVE,
            )
        )
        await db.commit()
    integration = await _new_integration(world, patient_id=patient_id, user_id=user_id)

    with pytest.raises(AuthorizationError) as exc:
        await _call(integration, "share-links", "POST")
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_owner_patient_create_succeeds(world):
    """The linked user is the integration's owner: sharing is unchanged."""
    created = await _create(world)
    assert created["status"] == "active"


@pytest.mark.asyncio
async def test_patient_owned_by_a_different_user_is_refused(world):
    """ADMIN reach alone cannot share a record that belongs to someone else."""
    other_user_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserModel(
                id=other_user_id,
                email=f"other-{other_user_id.hex[:6]}@test.local",
                tenant_id=world["tenant_id"],
                role="ADMIN",
            )
        )
        await db.commit()
    patient_id = await _new_patient(world, user_id=other_user_id)
    integration = await _new_integration(
        world, patient_id=patient_id, user_id=world["owner_id"]
    )

    with pytest.raises(AuthorizationError) as exc:
        await _call(integration, "share-links", "POST")
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_unowned_patient_list_and_revoke_follow_the_create_rule(world):
    patient_id = await _new_patient(world)
    integration = await _new_integration(
        world, patient_id=patient_id, user_id=world["owner_id"]
    )

    created = await _call(integration, "share-links", "POST")
    listed = await _call(integration, "share-links", "GET")
    assert [item["id"] for item in listed["data"]] == [created["id"]]

    revoked = await _call(integration, f"share-links/{created['id']}", "DELETE")
    assert revoked["status"] == "revoked"


@pytest.mark.asyncio
async def test_unowned_patient_read_only_list_and_revoke_refused(world):
    user_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserModel(
                id=user_id,
                email=f"reader2-{user_id.hex[:6]}@test.local",
                tenant_id=world["tenant_id"],
                role="USER",
            )
        )
        await db.commit()
    patient_id = await _new_patient(world)
    async with AsyncSessionLocal() as db:
        db.add(
            PatientAccessGrant(
                tenant_id=world["tenant_id"],
                patient_id=patient_id,
                grantee_user_id=user_id,
                permission=GrantPermission.READ,
                source=GrantSource.ADMIN,
                status=GrantStatus.ACTIVE,
            )
        )
        await db.commit()
    integration = await _new_integration(world, patient_id=patient_id, user_id=user_id)

    for path, method in (
        ("share-links", "GET"),
        (f"share-links/{uuid.uuid4()}", "DELETE"),
    ):
        with pytest.raises(AuthorizationError) as exc:
            await _call(integration, path, method)
        assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_list_and_revoke_are_patient_scoped(world):
    created = await _create(world)
    other_patient = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=other_patient,
                tenant_id=world["tenant_id"],
                user_id=world["owner_id"],
                name={"family": "Other"},
                gender="UNKNOWN",
            )
        )
        foreign = ShareLink(
            tenant_id=world["tenant_id"],
            patient_id=other_patient,
            token_hash=hashlib.sha256(b"foreign").hexdigest(),
            passcode_hash="$2b$12$not-a-real-hash",
            passcode_length=6,
            expires_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
            status=ShareLinkStatus.ACTIVE,
            created_by_user_id=world["owner_id"],
            snapshot_html="<html></html>",
        )
        db.add(foreign)
        await db.commit()
        foreign_id = foreign.id

    listed = await _list(world)
    assert [item["id"] for item in listed["data"]] == [created["id"]]

    with pytest.raises(BridgeError) as exc:
        await _revoke(world, foreign_id)
    assert (exc.value.status_code, exc.value.code) == (404, "not_found")


@pytest.mark.asyncio
async def test_revoke_is_immediate_and_idempotent(world):
    created = await _create(world)
    first = await _revoke(world, created["id"])
    second = await _revoke(world, created["id"])

    assert first["status"] == "revoked"
    assert second["status"] == "revoked"
    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, uuid.UUID(created["id"]))
        assert row.status == ShareLinkStatus.REVOKED
        assert row.revoked_at is not None
        assert row.snapshot_html is None


@pytest.mark.asyncio
async def test_share_flag_off_404s_all_routes(world, monkeypatch):
    from app.core.config import settings

    created = await _create(world)
    monkeypatch.setattr(settings, "BRIDGE_SHARE_ENABLED", False)
    provider = HealthAssistantBridgeProvider()
    for method, path in (
        ("GET", "share-links"),
        ("POST", "share-links"),
        ("DELETE", f"share-links/{created['id']}"),
    ):
        with pytest.raises(BridgeError) as exc:
            await provider.handle_api_request(world["integration"], path, method, _request({}))
        assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_integration_delete_revokes_its_links(world):
    from app.api.v1.endpoints.integrations import remove_integration
    from app.schemas.user import TokenData

    created = await _create(world)
    token = TokenData(
        user_id=world["owner_id"],
        tenant_id=world["tenant_id"],
        role="ADMIN",
        email="share@test.local",
    )
    async with AsyncSessionLocal() as db:
        await remove_integration(
            integration_id=str(world["integration_id"]),
            patient_id=str(world["patient_id"]),
            current_user=token,
            db=db,
        )

    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, uuid.UUID(created["id"]))
        assert row.status == ShareLinkStatus.REVOKED
        assert row.revoked_at is not None


@pytest.mark.asyncio
async def test_provider_disable_revokes_its_links(world, monkeypatch):
    from app.api.v1.endpoints.admin_integrations import disable_system_integration
    from app.extensions.registry import integration_registry
    from app.schemas.user import TokenData

    created = await _create(world)

    async def _noop_initialize(db):
        return None

    monkeypatch.setattr(integration_registry, "unload", lambda domain: None)
    monkeypatch.setattr(integration_registry, "initialize", _noop_initialize)

    token = TokenData(
        user_id=world["owner_id"],
        tenant_id=world["tenant_id"],
        role="SYSTEM_ADMIN",
        email="share@test.local",
    )
    async with AsyncSessionLocal() as db:
        await disable_system_integration(
            domain="health_assistant_bridge",
            current_user=token,
            db=db,
        )

    async with AsyncSessionLocal() as db:
        row = await db.get(ShareLink, uuid.UUID(created["id"]))
        assert row.status == ShareLinkStatus.REVOKED


@pytest.mark.asyncio
async def test_cross_tenant_token_lookup_404s(world):
    """A link in another tenant is invisible to this bridge credential."""
    other_tenant = uuid.uuid4()
    other_owner = uuid.uuid4()
    other_patient = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=other_tenant, name="Other", slug=f"ot-{other_tenant.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=other_owner,
                email=f"other-{other_owner.hex[:6]}@test.local",
                tenant_id=other_tenant,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=other_patient,
                tenant_id=other_tenant,
                user_id=other_owner,
                name={"family": "Foreign"},
                gender="UNKNOWN",
            )
        )
        foreign = ShareLink(
            tenant_id=other_tenant,
            patient_id=other_patient,
            token_hash=hashlib.sha256(b"cross-tenant").hexdigest(),
            passcode_hash="$2b$12$not-a-real-hash",
            passcode_length=6,
            expires_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
            status=ShareLinkStatus.ACTIVE,
            created_by_user_id=other_owner,
            snapshot_html="<html></html>",
        )
        db.add(foreign)
        await db.commit()
        foreign_id = foreign.id

    with pytest.raises(BridgeError) as exc:
        await _revoke(world, foreign_id)
    assert (exc.value.status_code, exc.value.code) == (404, "not_found")
