"""W3.0.7 — patient-scoped outbound grants over the bridge.

``GET /grants`` returns only the bound patient's ledger; ``DELETE
/grants/{id}`` is tenant- and patient-scoped, idempotent and audited. Both
require ``patient:grant`` and ADMIN-level reach: a READ/WRITE grant (or a
credential narrowed to ``patient:read``) is refused. A grant belonging to
another patient (same tenant included) is a hidden 404, and the whole surface
is behind ``BRIDGE_GRANTS_ENABLED`` (off → 404).
"""

import logging
import uuid
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.core.errors import AuthorizationError, NotFoundError
from app.extensions.builtin.health_assistant_bridge.provider import (
    HealthAssistantBridgeProvider,
)
from app.extensions.sdk import BridgeError
from app.models.audit_model import AuditEvent
from app.models.fhir.patient import Patient
from app.models.patient_access_grant import (
    GrantPermission,
    GrantSource,
    GrantStatus,
    PatientAccessGrant,
)
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel


@pytest.fixture(autouse=True)
def _enable_grants(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_GRANTS_ENABLED", True)


def _get_request() -> MagicMock:
    req = MagicMock()
    req.query_params = {}
    return req


@pytest_asyncio.fixture
async def bridge_ctx():
    tenant_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    grantee_id = uuid.uuid4()
    patient_a = uuid.uuid4()
    patient_b = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="Grants", slug=f"gr-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add_all(
            [
                UserModel(
                    id=owner_id,
                    email=f"owner-{owner_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="ADMIN",
                ),
                UserModel(
                    id=grantee_id,
                    email=f"grantee-{grantee_id.hex[:6]}@test.local",
                    tenant_id=tenant_id,
                    role="USER",
                    full_name="Dr Ada Lovelace",
                ),
            ]
        )
        await db.flush()
        db.add_all(
            [
                Patient(
                    id=patient_a,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "A", "given": ["Bound"]},
                    gender="UNKNOWN",
                ),
                Patient(
                    id=patient_b,
                    tenant_id=tenant_id,
                    user_id=owner_id,
                    name={"family": "B", "given": ["Other"]},
                    gender="UNKNOWN",
                ),
            ]
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=owner_id,
                patient_id=patient_a,
                provider="health_assistant_bridge",
                status="ACTIVE",
                user_config={},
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
        "grantee_id": grantee_id,
        "patient_a": patient_a,
        "patient_b": patient_b,
        "integration": integration,
    }


async def _seed_grant(
    ctx,
    *,
    patient_id,
    status=GrantStatus.ACTIVE,
    permission=GrantPermission.READ,
) -> PatientAccessGrant:
    async with AsyncSessionLocal() as db:
        grant = PatientAccessGrant(
            tenant_id=ctx["tenant_id"],
            patient_id=patient_id,
            grantee_user_id=ctx["grantee_id"],
            permission=permission,
            source=GrantSource.ADMIN,
            status=status,
        )
        db.add(grant)
        await db.commit()
        await db.refresh(grant)
    return grant


async def _grantee_integration(ctx):
    """A second bridge instance owned by the grantee, bound to patient A."""
    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=ctx["tenant_id"],
                user_id=ctx["grantee_id"],
                patient_id=ctx["patient_a"],
                provider="health_assistant_bridge",
                status="ACTIVE",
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


async def _list(ctx):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        integration=ctx["integration"],
        path="grants",
        method="GET",
        request=_get_request(),
    )


async def _revoke(ctx, grant_id):
    provider = HealthAssistantBridgeProvider()
    return await provider.handle_api_request(
        integration=ctx["integration"],
        path=f"grants/{grant_id}",
        method="DELETE",
        request=_get_request(),
    )


@pytest.mark.asyncio
async def test_list_is_patient_scoped(bridge_ctx):
    ours = await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_a"])
    foreign = await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_b"])

    result = await _list(bridge_ctx)

    ids = [item["id"] for item in result["data"]]
    assert ids == [str(ours.id)]
    assert str(foreign.id) not in ids
    assert result["data"][0]["grantee_label"] == "Dr Ada Lovelace"
    assert result["data"][0]["permission"] == "read"
    assert result["data"][0]["status"] == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize("permission", [GrantPermission.READ, GrantPermission.WRITE])
async def test_list_requires_admin_reach(bridge_ctx, permission):
    """A READ/WRITE care-team grant cannot enumerate the patient's ledger."""
    await _seed_grant(
        bridge_ctx,
        patient_id=bridge_ctx["patient_a"],
        permission=permission,
    )
    integration = await _grantee_integration(bridge_ctx)
    provider = HealthAssistantBridgeProvider()

    with pytest.raises(AuthorizationError) as exc:
        await provider.handle_api_request(
            integration=integration,
            path="grants",
            method="GET",
            request=_get_request(),
        )

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_list_refused_without_grant_permission(bridge_ctx):
    """A credential narrowed to ``patient:read`` cannot list grants."""
    from app.services.integration.integration_actor import resolve_integration_actor
    from app.services.integration.integration_principals import (
        active_principal_for_integration,
    )

    await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_a"])
    integration = await _grantee_integration(bridge_ctx)
    async with AsyncSessionLocal() as db:
        await resolve_integration_actor(db, integration)
        principal = await active_principal_for_integration(db, integration)
        principal.scopes = ["patient:read"]
        db.add(principal)
        await db.commit()
    provider = HealthAssistantBridgeProvider()

    with pytest.raises(AuthorizationError) as exc:
        await provider.handle_api_request(
            integration=integration,
            path="grants",
            method="GET",
            request=_get_request(),
        )

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_revoke_write_only_refused(bridge_ctx):
    """A WRITE grant is not grant-management authority: revoke is refused."""
    grant = await _seed_grant(
        bridge_ctx, patient_id=bridge_ctx["patient_a"], permission=GrantPermission.WRITE
    )
    integration = await _grantee_integration(bridge_ctx)
    provider = HealthAssistantBridgeProvider()

    with pytest.raises(AuthorizationError) as exc:
        await provider.handle_api_request(
            integration=integration,
            path=f"grants/{grant.id}",
            method="DELETE",
            request=_get_request(),
        )

    assert exc.value.status_code == 403
    async with AsyncSessionLocal() as db:
        stored = await db.get(PatientAccessGrant, grant.id)
        assert stored.status == GrantStatus.ACTIVE


@pytest.mark.asyncio
async def test_admin_grant_holder_can_list(bridge_ctx):
    """An ADMIN-level grant confers grant-management reach (list succeeds)."""
    grant = await _seed_grant(
        bridge_ctx, patient_id=bridge_ctx["patient_a"], permission=GrantPermission.ADMIN
    )
    integration = await _grantee_integration(bridge_ctx)
    provider = HealthAssistantBridgeProvider()

    result = await provider.handle_api_request(
        integration=integration,
        path="grants",
        method="GET",
        request=_get_request(),
    )

    assert [item["id"] for item in result["data"]] == [str(grant.id)]


@pytest.mark.asyncio
async def test_owner_revoke_ends_grantee_access(bridge_ctx):
    """The owner revokes the grant; the grantee's next read is a hidden 404."""
    grant = await _seed_grant(
        bridge_ctx, patient_id=bridge_ctx["patient_a"], permission=GrantPermission.ADMIN
    )
    grantee_integration = await _grantee_integration(bridge_ctx)
    provider = HealthAssistantBridgeProvider()

    before = await provider.handle_api_request(
        integration=grantee_integration,
        path="medications",
        method="GET",
        request=_get_request(),
    )
    assert "data" in before

    revoked = await _revoke(bridge_ctx, grant.id)
    assert revoked["status"] == "revoked"

    with pytest.raises(NotFoundError) as exc:
        await provider.handle_api_request(
            integration=grantee_integration,
            path="medications",
            method="GET",
            request=_get_request(),
        )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_revoke_works_and_is_audited(bridge_ctx):
    grant = await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_a"])

    result = await _revoke(bridge_ctx, grant.id)

    assert result["id"] == str(grant.id)
    assert result["status"] == "revoked"
    async with AsyncSessionLocal() as db:
        stored = await db.get(PatientAccessGrant, grant.id)
        assert stored.status == GrantStatus.REVOKED
        audits = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "grant_revoke",
                    AuditEvent.resource_id == grant.id,
                )
            )
        ).scalars().all()
    assert len(audits) == 1


@pytest.mark.asyncio
async def test_revoke_is_idempotent(bridge_ctx):
    grant = await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_a"])

    first = await _revoke(bridge_ctx, grant.id)
    second = await _revoke(bridge_ctx, grant.id)

    assert first["status"] == "revoked"
    assert second["status"] == "revoked"
    async with AsyncSessionLocal() as db:
        audits = (
            await db.execute(
                select(AuditEvent).where(
                    AuditEvent.action == "grant_revoke",
                    AuditEvent.resource_id == grant.id,
                )
            )
        ).scalars().all()
    assert len(audits) == 1, "a second revoke must not write a second audit row"


@pytest.mark.asyncio
async def test_revoke_foreign_patient_grant_404(bridge_ctx):
    foreign = await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_b"])

    with pytest.raises(BridgeError) as exc:
        await _revoke(bridge_ctx, foreign.id)

    assert (exc.value.status_code, exc.value.code) == (404, "not_found")
    async with AsyncSessionLocal() as db:
        stored = await db.get(PatientAccessGrant, foreign.id)
        assert stored.status == GrantStatus.ACTIVE


@pytest.mark.asyncio
async def test_revoke_unknown_grant_404(bridge_ctx):
    with pytest.raises(BridgeError) as exc:
        await _revoke(bridge_ctx, uuid.uuid4())
    assert (exc.value.status_code, exc.value.code) == (404, "not_found")


@pytest.mark.asyncio
async def test_grants_flag_off_404s_both_routes(bridge_ctx, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "BRIDGE_GRANTS_ENABLED", False)
    grant = await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_a"])
    provider = HealthAssistantBridgeProvider()
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path="grants",
            method="GET",
            request=_get_request(),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")
    with pytest.raises(BridgeError) as exc:
        await provider.handle_api_request(
            integration=bridge_ctx["integration"],
            path=f"grants/{grant.id}",
            method="DELETE",
            request=_get_request(),
        )
    assert (exc.value.status_code, exc.value.code) == (404, "feature_disabled")


@pytest.mark.asyncio
async def test_grant_list_logs_no_grantee_phi(bridge_ctx, caplog):
    caplog.set_level(logging.DEBUG)
    await _seed_grant(bridge_ctx, patient_id=bridge_ctx["patient_a"])

    caplog.clear()
    result = await _list(bridge_ctx)
    assert result["data"]

    assert "Dr Ada Lovelace" not in caplog.text
