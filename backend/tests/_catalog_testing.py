"""Shared synthetic catalog documents and test fixtures (ADR-0089 W1-C)."""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.extensions.catalog.canonical import canonical_bytes, loads_strict
from app.extensions.catalog.parse_catalog import catalog_path, entry_checksum
from app.extensions.catalog.signing import (
    b64url_encode,
    make_signature_entry,
    parse_trust_anchor,
    trust_anchor_path,
)

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
TEST_KEY_ID = "catalog-test-key"
TEST_KEY = Ed25519PrivateKey.generate()


def _public_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64url_encode(raw)


def combined_anchor(key: Ed25519PrivateKey = TEST_KEY, key_id: str = TEST_KEY_ID):
    """The shipped trust anchor PLUS a synthetic test key (both verify)."""
    document = loads_strict(trust_anchor_path().read_bytes())
    anchor_doc = copy.deepcopy(document)
    anchor_doc["keys"].append(
        {
            "keyId": key_id,
            "alg": "Ed25519",
            "publicKey": _public_b64(key),
            "status": "active",
            "notBefore": "2026-01-01T00:00:00Z",
            "notAfter": None,
        }
    )
    return parse_trust_anchor(anchor_doc)


def shipped_signed() -> dict[str, Any]:
    document = loads_strict(catalog_path().read_bytes())
    return copy.deepcopy(document["signed"])


def shipped_envelope_bytes() -> bytes:
    return catalog_path().read_bytes()


def shipped_envelope_dict() -> dict[str, Any]:
    document = loads_strict(catalog_path().read_bytes())
    return copy.deepcopy(document)


def _revocation_matches(revocation: dict[str, Any], entry: dict[str, Any]) -> bool:
    if revocation.get("id") != entry.get("id"):
        return False
    version = revocation.get("version")
    if version is not None and version != entry.get("version"):
        return False
    digest = revocation.get("manifestDigest")
    return not (digest is not None and digest != entry.get("manifestDigest"))


def sign_envelope(
    signed: dict[str, Any],
    *,
    key: Ed25519PrivateKey = TEST_KEY,
    key_id: str = TEST_KEY_ID,
) -> bytes:
    envelope = {
        "signed": signed,
        "signatures": [make_signature_entry(signed, key_id, key)],
    }
    return canonical_bytes(envelope)


def signed_document(
    *,
    catalog_version: str = "2026-12-20.1",
    generated_at: str = "2026-12-20T00:00:00Z",
    revocations: list[dict[str, Any]] | None = None,
    entry_mutator: Any = None,
    key: Ed25519PrivateKey = TEST_KEY,
    key_id: str = TEST_KEY_ID,
) -> tuple[bytes, dict[str, Any]]:
    """Re-sign the shipped payload under the test key with requested mutations."""
    signed = shipped_signed()
    signed["catalogVersion"] = catalog_version
    signed["generatedAt"] = generated_at
    if revocations is not None:
        signed["revocations"] = copy.deepcopy(revocations)
        for entry in signed["integrations"]:
            entry["revoked"] = any(
                _revocation_matches(revocation, entry) for revocation in revocations
            )
    if entry_mutator is not None:
        entry_mutator(signed)
    for entry in signed["integrations"]:
        entry["checksum"] = entry_checksum(entry)
    return sign_envelope(signed, key=key, key_id=key_id), signed


def revocation_record(
    extension_id: str,
    *,
    reason_key: str = "security",
    version: str | None = None,
    manifest_digest: str | None = None,
    revoked_at: str = "2026-12-19T00:00:00Z",
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": extension_id,
        "reasonKey": reason_key,
        "revokedAt": revoked_at,
    }
    if version is not None:
        record["version"] = version
    if manifest_digest is not None:
        record["manifestDigest"] = manifest_digest
    return record


async def clear_catalog_state() -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(text("DELETE FROM integration_catalog_state"))
        await db.commit()


async def create_patient(tenant_id: uuid.UUID, name: str = "Catalog Patient") -> uuid.UUID:
    from app.models.fhir.patient import Patient

    patient_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": name, "given": ["Test"]},
                gender="UNKNOWN",
            )
        )
        await db.commit()
    return patient_id


async def create_org_user(role: str = "USER"):
    from app.models.enums import Role
    from tests._auth_helpers import auth_headers, create_tenant, create_user

    tenant_id = await create_tenant(name="Catalog Tenant")
    user = await create_user(role=Role(role), tenant_id=tenant_id, full_name="Catalog User")
    headers = await auth_headers(user)
    patient_id = await create_patient(tenant_id)
    return {
        "tenant_id": tenant_id,
        "user": user,
        "user_id": user.id,
        "headers": headers,
        "patient_id": patient_id,
    }


async def make_integration(
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    patient_id: uuid.UUID,
    provider: str = "withings",
    status: str = "ACTIVE",
):
    from app.models.user_integration import UserIntegration

    integration_id = uuid.uuid4()
    async with AsyncSessionLocal() as db:
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider=provider,
                instance_name=f"{provider}-instance",
                status=status,
                user_config={"sync_interval": 15},
            )
        )
        await db.commit()
    return integration_id


async def grant_official_consent(
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    extension_id: str = "dev-dummy",
    decisions: dict[str, str] | None = None,
):
    """Persist official consent rows for the bundled manifest digest."""
    from app.extensions.catalog.parse_catalog import load_bundled_manifests
    from app.services.integration import catalog_service
    from app.services.integration import extension_consent_service as consents

    binding = load_bundled_manifests()[extension_id]
    chosen = decisions or dict.fromkeys(binding.capabilities, "granted")
    async with AsyncSessionLocal() as db:
        row = await catalog_service.ensure_catalog_entry_version(db, binding)
        await consents.record_decisions(
            db,
            user_id=user_id,
            tenant_id=tenant_id,
            catalog_entry_version=row,
            decisions=chosen,
            decided_by=user_id,
        )
        await db.commit()
    return binding


__all__ = [
    "NOW",
    "TEST_KEY",
    "TEST_KEY_ID",
    "clear_catalog_state",
    "combined_anchor",
    "create_org_user",
    "create_patient",
    "grant_official_consent",
    "make_integration",
    "revocation_record",
    "shipped_envelope_bytes",
    "shipped_envelope_dict",
    "shipped_signed",
    "sign_envelope",
    "signed_document",
]
