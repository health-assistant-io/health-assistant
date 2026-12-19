"""Signed catalog parser, shipped artifact, baseline snapshot and generator gates."""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import re
import shutil
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.extensions.catalog import (
    baseline,
    parse_catalog,
    signing,
)
from app.extensions.catalog.canonical import canonical_bytes, loads_strict
from app.extensions.catalog.parse_catalog import (
    MAX_ASSET_MANIFEST_BYTES,
    MAX_CATALOG_BYTES,
    BundledManifest,
    entry_checksum,
    load_asset_manifest,
    load_verified_catalog,
)
from app.extensions.catalog.signing import (
    CatalogVerificationError,
    b64url_encode,
    load_trust_anchor,
    make_signature_entry,
    parse_trust_anchor,
)

BACKEND = Path(__file__).resolve().parents[1]
BUILTIN_DIR = BACKEND / "app" / "extensions" / "builtin"
CATALOG_DIR = BACKEND / "app" / "extensions" / "catalog"
SCRIPT = BACKEND / "scripts" / "generate_integration_catalog.py"
NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
BUILTIN_IDS = frozenset(
    {
        "dev-dummy",
        "fhir-client",
        "fhir-server",
        "health-assistant-bridge",
        "mcp-client",
        "webhook",
        "withings",
    }
)
PLANNED_IDS = frozenset({"dexcom", "oura", "whoop", "google-health", "omron"})
PLAY_STORE = "https://play.google.com/store/apps/details?id=com.acme.demo"


def _expect_code(code: str, fn) -> None:
    with pytest.raises(CatalogVerificationError) as exc_info:
        fn()
    assert exc_info.value.code == code
    assert len(exc_info.value.message) <= 200


def _synthetic_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def _synthetic_anchor(key: Ed25519PrivateKey) -> signing.TrustAnchor:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return parse_trust_anchor(
        {
            "schemaVersion": 1,
            "keys": [
                {
                    "keyId": "test-key-a",
                    "alg": "Ed25519",
                    "publicKey": b64url_encode(raw),
                    "status": "active",
                    "notBefore": "2026-01-01T00:00:00Z",
                    "notAfter": None,
                }
            ],
        }
    )


def _shipped_signed() -> dict:
    document = loads_strict(parse_catalog.catalog_path().read_bytes())
    return copy.deepcopy(document["signed"])


def _envelope_bytes(signed: dict, key: Ed25519PrivateKey) -> bytes:
    envelope = {
        "signed": signed,
        "signatures": [make_signature_entry(signed, "test-key-a", key)],
    }
    return canonical_bytes(envelope)


def _envelope_bytes_with_signers(
    signed: dict, signers: list[tuple[str, Ed25519PrivateKey]]
) -> bytes:
    envelope = {
        "signed": signed,
        "signatures": [make_signature_entry(signed, key_id, key) for key_id, key in signers],
    }
    return canonical_bytes(envelope)


def _refresh_checksums(signed: dict) -> None:
    for entry in signed["integrations"]:
        entry["checksum"] = entry_checksum(entry)


def _small_binding() -> BundledManifest:
    return BundledManifest(
        extension_id="withings",
        manifest_digest="a" * 64,
        version="1.0.0",
        api_version="extension/v1",
        kind_version=1,
        kind="connector",
        capabilities=("sync",),
        data_classes=(),
        envelope={"id": "withings", "version": "1.0.0"},
    )


def _load_synthetic(
    signed: dict,
    key: Ed25519PrivateKey,
    *,
    bundled_manifests: object = "default",
    **kwargs,
):
    envelope = _envelope_bytes(signed, key)
    if bundled_manifests == "default":
        bundled_manifests = {"withings": _small_binding()}
    return load_verified_catalog(
        envelope,
        _synthetic_anchor(key),
        now=NOW,
        assets=load_asset_manifest(),
        bundled_manifests=bundled_manifests,
        **kwargs,
    )


def _small_entry() -> dict:
    entry = {
        "id": "withings",
        "version": "1.0.0",
        "tier": "Official",
        "availability": "bundled",
        "manifestDigest": "a" * 64,
        "checksum": "",
        "apiVersion": "extension/v1",
        "kindVersion": 1,
        "kind": "connector",
        "categories": ["data"],
        "capabilities": ["sync"],
        "dataClasses": [],
        "display": {"title": "Withings", "summary": "Test entry."},
        "icon": "withings",
        "screenshots": [],
        "docs": None,
        "links": [],
        "updateMode": "bundled-with-core",
        "revoked": False,
    }
    entry["checksum"] = entry_checksum(entry)
    return entry


def _small_devices() -> dict:
    return {
        "schemaVersion": 1,
        "updated": "2026-12-19",
        "devices": [
            {
                "id": "demo-watch",
                "vendor": "acme",
                "model": "Demo Watch",
                "category": "wearables",
                "availability": "available",
                "routes": [
                    {
                        "platform": "android",
                        "kind": "health_connect",
                        "status": "via_relay",
                    }
                ],
            }
        ],
    }


def _small_signed(*, revocations: list | None = None) -> dict:
    return {
        "schemaVersion": 1,
        "catalogSchemaVersion": 1,
        "catalogVersion": "2026-12-19.1",
        "generatedAt": "2026-12-19T00:00:00Z",
        "baselineSnapshotDigest": "b" * 64,
        "integrations": [_small_entry()],
        "devices": _small_devices(),
        "revocations": list(revocations or []),
    }


def _device_with(*, route: dict, companion: dict | None = None, icon: str | None = None) -> dict:
    device: dict = {
        "id": "demo-watch",
        "vendor": "acme",
        "model": "Demo Watch",
        "category": "wearables",
        "availability": "available",
        "routes": [route],
    }
    if companion is not None:
        device["companionApps"] = {"android": companion}
    if icon is not None:
        device["icon"] = icon
    return {
        "schemaVersion": 1,
        "updated": "2026-12-19",
        "devices": [device],
    }


def test_shipped_catalog_verifies_and_covers_bundled_planned_and_devices() -> None:
    catalog = load_verified_catalog(parse_catalog.catalog_path())
    anchor = load_trust_anchor()
    assert catalog.verified_key_id in anchor.keys
    assert catalog.verified_key_id in catalog.verified_key_ids
    assert catalog.catalog_version == "2026-12-19.1"
    assert catalog.catalog_schema_version == 1
    assert catalog.schema_version == 1
    assert catalog.generated_at == "2026-12-19T00:00:00Z"
    assert set(catalog.integration_order) == BUILTIN_IDS | PLANNED_IDS
    assert set(catalog.integrations) == BUILTIN_IDS | PLANNED_IDS
    assert catalog.catalog_digest.startswith("sha256:")
    document = loads_strict(parse_catalog.catalog_path().read_bytes())
    signed = document["signed"]
    expected_digest = "sha256:" + hashlib.sha256(canonical_bytes(signed)).hexdigest()
    assert catalog.catalog_digest == expected_digest
    for entry in catalog.integrations.values():
        if entry.id in PLANNED_IDS:
            assert entry.availability == "planned"
            assert entry.version is None
            assert entry.manifest_digest is None
            assert entry.official_bundled is False
        else:
            assert entry.availability == "bundled"
            assert entry.official_bundled is True
            raw_manifest = (BUILTIN_DIR / entry.id.replace("-", "_") / "manifest.json").read_bytes()
            manifest = loads_strict(raw_manifest)
            assert entry.manifest_digest == hashlib.sha256(raw_manifest).hexdigest()
            assert entry.version == manifest["version"]
            assert list(entry.capabilities) == manifest["capabilities"]
        assert entry.compatible is True
    for raw_entry in signed["integrations"]:
        assert raw_entry["checksum"] == entry_checksum(raw_entry)
    assert len(catalog.devices.order) == 32
    for device in catalog.devices.devices.values():
        for route in device.routes:
            if route.integration_id is not None:
                assert route.integration_id in catalog.integrations
                if route.kind == "cloud" and route.status in ("supported", "via_relay"):
                    assert catalog.integrations[route.integration_id].availability == "bundled"


def test_shipped_catalog_checksums_are_stable_and_assets_resolve() -> None:
    document = loads_strict(parse_catalog.catalog_path().read_bytes())
    first = [entry_checksum(entry) for entry in document["signed"]["integrations"]]
    second = [entry_checksum(entry) for entry in document["signed"]["integrations"]]
    assert first == second
    assets = load_asset_manifest(verify_files=True)
    catalog = load_verified_catalog(parse_catalog.catalog_path())
    for entry in catalog.integrations.values():
        assert entry.icon in assets.ids()
        for screenshot in entry.screenshots:
            assert screenshot in assets.ids()


def test_catalog_digest_binding_and_manifest_digest_check_against_image() -> None:
    digest_map = {
        extension_id: hashlib.sha256(
            (BUILTIN_DIR / extension_id.replace("-", "_") / "manifest.json").read_bytes()
        ).hexdigest()
        for extension_id in BUILTIN_IDS
    }
    catalog = load_verified_catalog(
        parse_catalog.catalog_path(), bundled_manifest_digests=digest_map
    )
    assert set(catalog.integrations) == BUILTIN_IDS | PLANNED_IDS
    bad = dict(digest_map)
    bad["withings"] = "0" * 64
    _expect_code(
        "catalog_manifest_digest_mismatch",
        lambda: load_verified_catalog(parse_catalog.catalog_path(), bundled_manifest_digests=bad),
    )


def test_verify_before_parse_and_envelope_checks() -> None:
    raw = parse_catalog.catalog_path().read_bytes()
    document = loads_strict(raw)
    missing_sig = copy.deepcopy(document)
    del missing_sig["signatures"]
    _expect_code(
        "catalog_signature_missing",
        lambda: load_verified_catalog(canonical_bytes(missing_sig)),
    )
    extra_meta = copy.deepcopy(document)
    extra_meta["extra"] = 1
    _expect_code(
        "catalog_schema_invalid",
        lambda: load_verified_catalog(canonical_bytes(extra_meta)),
    )
    tampered = copy.deepcopy(document)
    tampered["signed"]["schemaVersion"] = 999
    _expect_code(
        "catalog_signature_invalid",
        lambda: load_verified_catalog(canonical_bytes(tampered)),
    )
    tampered_version = copy.deepcopy(document)
    tampered_version["signed"]["catalogVersion"] = "2026-12-19.2"
    _expect_code(
        "catalog_signature_invalid",
        lambda: load_verified_catalog(canonical_bytes(tampered_version)),
    )
    _expect_code(
        "catalog_document_oversize",
        lambda: load_verified_catalog(b" " * (MAX_CATALOG_BYTES + 1)),
    )
    _expect_code("catalog_parse_error", lambda: load_verified_catalog(b"{not json"))
    _expect_code(
        "catalog_parse_error",
        lambda: load_verified_catalog(b'{"signed":{"a":1.0},"signatures":[]}'),
    )
    _expect_code(
        "catalog_signature_missing",
        lambda: load_verified_catalog(b'{"signed":{"a":1},"signatures":[]}'),
    )


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (
            lambda s: s["integrations"][0]["display"].update({"title": "Changed"}),
            "catalog_checksum_mismatch",
        ),
        (
            lambda s: s["integrations"].append(copy.deepcopy(s["integrations"][0])),
            "catalog_entry_duplicate",
        ),
        (lambda s: s["integrations"][0].pop("display"), "catalog_schema_invalid"),
        (lambda s: s["integrations"][0].update({"icon": "missing-icon"}), "catalog_asset_invalid"),
        (
            lambda s: s["integrations"][0].update({"docs": "https://example.com/docs"}),
            "catalog_schema_invalid",
        ),
        (
            lambda s: s["integrations"][0].update({"docs": "//evil.example/x"}),
            "catalog_schema_invalid",
        ),
        (
            lambda s: s["integrations"][0].update(
                {"links": [{"kind": "vendor-site", "url": "https://evil.example/"}]}
            ),
            "catalog_schema_invalid",
        ),
        (
            lambda s: s["integrations"][0].update(
                {
                    "links": [
                        {
                            "kind": "vendor-store",
                            "url": "http://play.google.com/store/apps/details?id=com.acme.demo",
                        }
                    ]
                }
            ),
            "catalog_schema_invalid",
        ),
        (
            lambda s: s["integrations"][0].update({"availability": "planned"}),
            "catalog_manifest_digest_mismatch",
        ),
        (
            lambda s: s["integrations"][0]["display"].update({"summary": "x" * 201}),
            "catalog_schema_invalid",
        ),
        (lambda s: s.update({"catalogSchemaVersion": 2}), "catalog_unsupported_version"),
        (lambda s: s.update({"generatedAt": "not-a-time"}), "catalog_schema_invalid"),
    ],
)
def test_signed_payload_schema_and_entry_rejections(mutate, code: str) -> None:
    key = _synthetic_key()
    signed = _small_signed()
    mutate(signed)
    if code != "catalog_checksum_mismatch":
        _refresh_checksums(signed)
    _expect_code(code, lambda: _load_synthetic(signed, key))


def test_compatibility_ranges_mark_incompatible_entries() -> None:
    key = _synthetic_key()
    future_api = _small_signed()
    future_api["integrations"][0]["apiVersion"] = "extension/v2"
    _refresh_checksums(future_api)
    catalog = _load_synthetic(
        future_api,
        key,
        bundled_manifests={"withings": replace(_small_binding(), api_version="extension/v2")},
    )
    assert catalog.integrations["withings"].incompatible is True
    assert catalog.integrations["withings"].compatible is False
    assert catalog.integrations["withings"].official_bundled is False
    future_kind = _small_signed()
    future_kind["integrations"][0]["kindVersion"] = 2
    _refresh_checksums(future_kind)
    assert (
        _load_synthetic(
            future_kind,
            key,
            bundled_manifests={"withings": replace(_small_binding(), kind_version=2)},
        )
        .integrations["withings"]
        .incompatible
        is True
    )
    malformed = _small_signed()
    malformed["integrations"][0]["apiVersion"] = "v2"
    _refresh_checksums(malformed)
    _expect_code(
        "catalog_schema_invalid",
        lambda: _load_synthetic(malformed, key),
    )


def test_planned_entry_with_digest_and_bundled_with_null_digest_rejected() -> None:
    key = _synthetic_key()
    signed = _small_signed()
    signed["integrations"][0]["availability"] = "planned"
    signed["integrations"][0]["manifestDigest"] = "c" * 64
    _refresh_checksums(signed)
    _expect_code(
        "catalog_manifest_digest_mismatch",
        lambda: _load_synthetic(signed, key),
    )
    signed = _small_signed()
    signed["integrations"][0]["manifestDigest"] = None
    _refresh_checksums(signed)
    _expect_code(
        "catalog_manifest_digest_mismatch",
        lambda: _load_synthetic(signed, key),
    )


def test_tier_must_be_official_and_official_authority_is_derived() -> None:
    key = _synthetic_key()
    for tier in ("Verified", "Community"):
        signed = _small_signed()
        signed["integrations"][0]["tier"] = tier
        _refresh_checksums(signed)
        _expect_code(
            "catalog_entry_mismatch",
            lambda signed=signed: _load_synthetic(signed, key),
        )
    catalog = _load_synthetic(_small_signed(), key)
    entry = catalog.integrations["withings"]
    binding = _small_binding()
    assert entry.tier == "Official"
    assert entry.official_bundled is True
    assert entry.version == binding.version
    assert entry.api_version == binding.api_version
    assert entry.kind_version == binding.kind_version
    assert entry.kind == binding.kind
    assert set(entry.capabilities) == set(binding.capabilities)
    assert set(entry.data_classes) == set(binding.data_classes)
    revoked_signed = _small_signed(
        revocations=[
            {
                "id": "withings",
                "manifestDigest": "a" * 64,
                "reasonKey": "revoked",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
        ]
    )
    revoked_signed["integrations"][0]["revoked"] = True
    _refresh_checksums(revoked_signed)
    revoked_catalog = _load_synthetic(revoked_signed, key)
    assert revoked_catalog.integrations["withings"].official_bundled is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("capabilities", []),
        ("capabilities", ["sync", "secrets"]),
        ("version", "1.0.1"),
        ("apiVersion", "extension/v2"),
        ("kindVersion", 2),
        ("kind", "bridge"),
        ("dataClasses", ["observation"]),
    ],
)
def test_bundled_metadata_must_equal_the_manifest_binding(field: str, value) -> None:
    key = _synthetic_key()
    signed = _small_signed()
    signed["integrations"][0][field] = value
    _refresh_checksums(signed)
    _expect_code(
        "catalog_entry_mismatch",
        lambda: _load_synthetic(signed, key),
    )


def test_bundled_manifest_digest_must_match_binding() -> None:
    key = _synthetic_key()
    signed = _small_signed()
    signed["integrations"][0]["manifestDigest"] = "c" * 64
    _refresh_checksums(signed)
    _expect_code(
        "catalog_manifest_digest_mismatch",
        lambda: _load_synthetic(signed, key),
    )


def test_load_bundled_catalog_requires_image_manifest_binding(monkeypatch) -> None:
    catalog = parse_catalog.load_bundled_catalog()
    assert set(catalog.integrations) == BUILTIN_IDS | PLANNED_IDS
    _expect_code(
        "catalog_entry_mismatch",
        lambda: load_verified_catalog(parse_catalog.catalog_path(), bundled_manifests={}),
    )
    bindings = dict(parse_catalog.load_bundled_manifests())
    bindings["withings"] = replace(bindings["withings"], manifest_digest="0" * 64)
    monkeypatch.setattr(parse_catalog, "load_bundled_manifests", lambda *a, **k: bindings)
    _expect_code(
        "catalog_manifest_digest_mismatch",
        lambda: parse_catalog.load_bundled_catalog(),
    )


def test_bundled_manifest_helper_matches_current_image() -> None:
    bindings = parse_catalog.load_bundled_manifests()
    digests = parse_catalog.bundled_manifest_digests()
    assert set(bindings) == BUILTIN_IDS
    assert set(digests) == BUILTIN_IDS
    for extension_id in BUILTIN_IDS:
        raw_manifest = (BUILTIN_DIR / extension_id.replace("-", "_") / "manifest.json").read_bytes()
        manifest = loads_strict(raw_manifest)
        binding = bindings[extension_id]
        assert binding.manifest_digest == hashlib.sha256(raw_manifest).hexdigest()
        assert digests[extension_id] == binding.manifest_digest
        assert binding.version == manifest["version"]
        assert binding.api_version == manifest["apiVersion"]
        assert binding.kind_version == manifest["kindVersion"]
        assert binding.kind == manifest["kind"]
        assert list(binding.capabilities) == manifest["capabilities"]
        expected_classes = sorted((manifest.get("itemSchema") or {}).get("properties", {}).keys())
        assert list(binding.data_classes) == expected_classes


def test_verified_key_id_prefers_active_during_dual_sign() -> None:
    active_key = _synthetic_key()
    verify_key = _synthetic_key()
    anchor = parse_trust_anchor(
        {
            "schemaVersion": 1,
            "keys": [
                {
                    "keyId": "test-key-verify",
                    "alg": "Ed25519",
                    "publicKey": b64url_encode(
                        verify_key.public_key().public_bytes(
                            serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw,
                        )
                    ),
                    "status": "verify-only",
                    "notBefore": "2026-01-01T00:00:00Z",
                    "notAfter": None,
                },
                {
                    "keyId": "test-key-active",
                    "alg": "Ed25519",
                    "publicKey": b64url_encode(
                        active_key.public_key().public_bytes(
                            serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw,
                        )
                    ),
                    "status": "active",
                    "notBefore": "2026-01-01T00:00:00Z",
                    "notAfter": None,
                },
            ],
        }
    )
    signed = _small_signed()
    envelope = _envelope_bytes_with_signers(
        signed, [("test-key-verify", verify_key), ("test-key-active", active_key)]
    )
    catalog = load_verified_catalog(
        envelope,
        anchor,
        now=NOW,
        assets=load_asset_manifest(),
        bundled_manifests={"withings": _small_binding()},
    )
    assert catalog.verified_key_ids == ("test-key-verify", "test-key-active")
    assert catalog.verified_active_key_ids == ("test-key-active",)
    assert catalog.verified_key_id == "test-key-active"
    only_verify = load_verified_catalog(
        _envelope_bytes_with_signers(signed, [("test-key-verify", verify_key)]),
        anchor,
        now=NOW,
        assets=load_asset_manifest(),
        bundled_manifests={"withings": _small_binding()},
    )
    assert only_verify.verified_key_id == "test-key-verify"
    assert only_verify.verified_active_key_ids == ()


def test_verification_time_must_be_timezone_aware() -> None:
    _expect_code(
        "catalog_schema_invalid",
        lambda: load_verified_catalog(parse_catalog.catalog_path(), now="2026-12-19T12:00:00Z"),
    )
    _expect_code(
        "catalog_schema_invalid",
        lambda: load_verified_catalog(
            parse_catalog.catalog_path(), now=datetime(2026, 12, 19, 12, 0, 0)
        ),
    )


def test_vendor_store_links_validate_store_url_shape() -> None:
    key = _synthetic_key()
    for url in (
        "https://play.google.com/store/apps/details?id=com.acme.demo",
        "https://apps.apple.com/app/id123456789",
    ):
        signed = _small_signed()
        signed["integrations"][0]["links"] = [{"kind": "vendor-store", "url": url}]
        _refresh_checksums(signed)
        catalog = _load_synthetic(signed, key)
        assert catalog.integrations["withings"].links[0].url == url
    for bad_url in (
        "https://play.google.com/store/apps/details",
        "https://play.google.com/store/apps?id=com.acme.demo",
        "https://play.google.com/store/apps/details?id=nodots",
        "https://play.google.com/store/apps/details?id=com.acme.demo&extra=1",
        "https://apps.apple.com/foo/id123456789",
        "https://withings.com/app/id123",
    ):
        signed = _small_signed()
        signed["integrations"][0]["links"] = [{"kind": "vendor-store", "url": bad_url}]
        _refresh_checksums(signed)
        _expect_code(
            "catalog_schema_invalid",
            lambda signed=signed: _load_synthetic(signed, key),
        )


def test_revocations_validation_and_caps() -> None:
    key = _synthetic_key()
    signed = _small_signed()
    signed["revocations"] = [
        {
            "id": "withings",
            "manifestDigest": "a" * 64,
            "reasonKey": "revoked",
            "revokedAt": "2026-12-19T00:00:00Z",
        }
    ]
    _refresh_checksums(signed)
    _refresh_checksums(signed)
    signed["integrations"][0]["revoked"] = True
    _refresh_checksums(signed)
    catalog = _load_synthetic(signed, key)
    assert catalog.integrations["withings"].revoked is True
    assert catalog.revocations[0].reason_key == "revoked"

    bad_reason = _small_signed(
        revocations=[
            {
                "id": "x-0000",
                "reasonKey": "Bad Key",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
        ]
    )
    _expect_code(
        "catalog_revocation_invalid",
        lambda: _load_synthetic(bad_reason, key),
    )
    bad_selectors = _small_signed(
        revocations=[
            {
                "id": "x-0000",
                "version": "1.0.0",
                "manifestDigest": "a" * 64,
                "reasonKey": "revoked",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
        ]
    )
    _expect_code(
        "catalog_revocation_invalid",
        lambda: _load_synthetic(bad_selectors, key),
    )
    duplicate = _small_signed(
        revocations=[
            {
                "id": "x-0000",
                "reasonKey": "revoked",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
        ]
        * 2
    )
    _expect_code(
        "catalog_revocation_duplicate",
        lambda: _load_synthetic(duplicate, key),
    )
    under_cap = _small_signed(
        revocations=[
            {
                "id": f"x-{index:04d}",
                "reasonKey": "revoked",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
            for index in range(1000)
        ]
    )
    assert len(_load_synthetic(under_cap, key).revocations) == 1000
    over_cap = _small_signed(
        revocations=[
            {
                "id": f"x-{index:04d}",
                "reasonKey": "revoked",
                "revokedAt": "2026-12-19T00:00:00Z",
            }
            for index in range(1001)
        ]
    )
    _expect_code("catalog_schema_invalid", lambda: _load_synthetic(over_cap, key))


def test_device_catalog_referential_and_link_integrity() -> None:
    key = _synthetic_key()
    signed = _small_signed()
    signed["devices"] = _device_with(
        route={
            "platform": "android",
            "kind": "cloud",
            "integrationId": "missing-integration",
            "status": "planned",
        }
    )
    _expect_code(
        "catalog_device_invalid",
        lambda: _load_synthetic(signed, key),
    )
    signed = _small_signed()
    signed["devices"] = _device_with(
        route={
            "platform": "android",
            "kind": "cloud",
            "integrationId": "dexcom",
            "status": "supported",
        }
    )
    _expect_code(
        "catalog_reference_invalid",
        lambda: _load_synthetic(signed, key),
    )
    signed = _small_signed()
    signed["devices"] = _device_with(
        route={
            "platform": "android",
            "kind": "cloud",
            "integrationId": "withings",
            "status": "supported",
        },
        companion={
            "packageId": "com.acme.other",
            "storeUrl": PLAY_STORE,
        },
    )
    _expect_code(
        "catalog_reference_invalid",
        lambda: _load_synthetic(signed, key),
    )
    signed = _small_signed()
    signed["devices"] = _device_with(
        route={
            "platform": "android",
            "kind": "cloud",
            "integrationId": "withings",
            "status": "supported",
        },
        icon="missing-icon",
    )
    _expect_code(
        "catalog_asset_invalid",
        lambda: _load_synthetic(signed, key),
    )


EXPECTED_BASELINE = {
    "dev-dummy": (
        "3.0.0",
        "32908bc8d310cd19394cfdad47eae293d36afa3d2b70cae15518d1581cee3d9f",
        "8c81a249e56c2a73f2b3cee32b9bb0f1c6924c0ef4655853a192658be0be3ebd",
    ),
    "fhir-client": (
        "1.0.0",
        "3799eb665a3cfdae5e1c6a0fb331dde7dac25392a20a2e0fc3506b1dfcbe08c9",
        "070e2b0a27de447baa50eb0b663a67acc59332d6e3cf9a8f55224668bb2d3d44",
    ),
    "fhir-server": (
        "1.0.0",
        "d5609f54ba92f47c217b0c6d4b237ca27f673ee6b0f2920622af3c9095869a5c",
        "918847d5c8caf663226be49cbe9e344447e152e2dec1fd7073d9302485fc2039",
    ),
    "health-assistant-bridge": (
        "2.0.0",
        "908d09a903669da84aaa6f3fc3a433f9c653033bc98f3f83b246c77cc14fb09f",
        "d95a918ae6cce9464655c8828520100cba98771ef0f11e022d87b4fc7aa90da1",
    ),
    "mcp-client": (
        "2.0.0",
        "05f10985f35839916b7fe99105582c3348cb1bca546a445e170c838bc8dd22f3",
        "e3cc54b374c68769d48e13ab87b79798acfbd18d5891ab206e7ec14d0aa309b2",
    ),
    "webhook": (
        "2.0.0",
        "390c242c0b0f71609335d318d0b217ba65276a4a4c223833b2ce21d79ae26532",
        "f04e894574acb12a844dbd8476882bd2979a7dbd1c6b685d4864a42b3aa61709",
    ),
    "withings": (
        "1.0.0",
        "557f4af6222c22f744b0466b05674bd6fb41734e6522635e4c5c40ba44bf4794",
        "4e284ea3850c408f8f0f36245dd8d6e062126b6b52ca5e97bfae3fa936db41c7",
    ),
}
EXPECTED_SNAPSHOT_DIGEST = "1a8b3ea9666cfb9a9d3a5ba9936a6ac29978813cdf88dfcf0c5bab5c2ac86313"


def test_baseline_snapshot_validates_frozen_content_and_binding() -> None:
    snapshot = baseline.load_baseline_snapshot()
    assert set(snapshot.order) == BUILTIN_IDS
    assert snapshot.order == tuple(sorted(snapshot.order))
    assert snapshot.raw_digest == baseline.baseline_snapshot_digest()
    assert snapshot.raw_digest == EXPECTED_SNAPSHOT_DIGEST
    for extension_id, (version, digest, secret_digest) in EXPECTED_BASELINE.items():
        extension = snapshot.extensions[extension_id]
        assert extension.version == version
        assert extension.manifest_digest == digest
        assert extension.secret_declaration_digest == secret_digest
        assert extension.contract_version == "extension/v1"
        assert extension.envelope["id"] == extension_id
        assert extension.envelope["version"] == version
        assert extension.capabilities == tuple(extension.envelope["capabilities"])
        assert extension.secret_declaration_digest == baseline.secret_declaration_digest(
            extension.envelope
        )
    from app.services.integration.extension_consent_service import declared_secret_slots

    for extension in snapshot.extensions.values():
        assert baseline.declared_secret_slots(extension.envelope) == declared_secret_slots(
            SimpleNamespace(envelope=dict(extension.envelope))
        )
    catalog = load_verified_catalog(parse_catalog.catalog_path())
    assert catalog.baseline_snapshot_digest == snapshot.raw_digest
    assert catalog.baseline_snapshot_digest == EXPECTED_SNAPSHOT_DIGEST


def test_baseline_snapshot_loader_rejects_tampering_and_oversize(tmp_path: Path) -> None:
    document = loads_strict(baseline.baseline_snapshot_path().read_bytes())
    document["extensions"][0]["secret_declaration_digest"] = "0" * 64
    tampered = tmp_path / "snapshot.json"
    tampered.write_bytes(canonical_bytes(document) + b"\n")
    _expect_code(
        "catalog_baseline_invalid",
        lambda: baseline.load_baseline_snapshot(tampered),
    )
    missing = tmp_path / "missing.json"
    _expect_code(
        "catalog_baseline_invalid",
        lambda: baseline.load_baseline_snapshot(missing),
    )
    oversize = tmp_path / "oversize.json"
    oversize.write_bytes(b" " * (baseline.MAX_BASELINE_BYTES + 1))
    _expect_code(
        "catalog_baseline_invalid",
        lambda: baseline.load_baseline_snapshot(oversize),
    )
    _expect_code(
        "catalog_baseline_invalid",
        lambda: baseline.baseline_snapshot_digest(oversize),
    )


def test_asset_manifest_loader_rejects_oversize(tmp_path: Path) -> None:
    oversize = tmp_path / "manifest.json"
    oversize.write_bytes(b" " * (MAX_ASSET_MANIFEST_BYTES + 1))
    _expect_code(
        "catalog_asset_invalid",
        lambda: load_asset_manifest(oversize, verify_files=False),
    )


def _generator_module():
    spec = importlib.util.spec_from_file_location("generate_integration_catalog_for_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_generator_payload_is_deterministic_and_matches_committed_catalog() -> None:
    module = _generator_module()
    first, _, first_digests = module.build_signed_payload()
    second, _, second_digests = module.build_signed_payload()
    assert canonical_bytes(first) == canonical_bytes(second)
    assert first_digests == second_digests
    committed = loads_strict(parse_catalog.catalog_path().read_bytes())
    assert canonical_bytes(first) == canonical_bytes(committed["signed"])
    assert first["baselineSnapshotDigest"] == baseline.baseline_snapshot_digest()


def test_generator_check_fails_when_a_bundled_manifest_changes(tmp_path: Path, monkeypatch) -> None:
    module = _generator_module()
    copied = tmp_path / "builtin"
    shutil.copytree(BUILTIN_DIR, copied, ignore=shutil.ignore_patterns("__pycache__"))
    withings_manifest = copied / "withings" / "manifest.json"
    original = withings_manifest.read_bytes()
    changed = re.sub(rb'"version": "[^"]+"', b'"version": "99.0.0"', original, count=1)
    assert changed != original
    withings_manifest.write_bytes(changed)
    monkeypatch.setattr(module, "BUILTIN_DIR", copied)
    with pytest.raises(CatalogVerificationError):
        module._check_catalog(
            argparse.Namespace(catalog=parse_catalog.catalog_path(), sign_key_file=[])
        )
    assert baseline.load_baseline_snapshot().extensions["withings"].version == "1.0.0"


def test_generator_check_gate_passes_and_detects_mutated_artifact(tmp_path: Path) -> None:
    ok = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        cwd=str(BACKEND),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert ok.returncode == 0, ok.stderr
    assert "integration catalog: OK" in ok.stdout

    document = loads_strict(parse_catalog.catalog_path().read_bytes())
    document["signed"]["catalogVersion"] = "2026-12-19.99"
    mutated = tmp_path / "catalog.json"
    mutated.write_bytes(canonical_bytes(document) + b"\n")
    failed = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--catalog", str(mutated)],
        cwd=str(BACKEND),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert failed.returncode != 0
    assert "FAILED" in failed.stderr or "DRIFT" in failed.stderr

    garbage = tmp_path / "garbage.json"
    garbage.write_bytes(b"{not json")
    failed_garbage = subprocess.run(
        [sys.executable, str(SCRIPT), "--check", "--catalog", str(garbage)],
        cwd=str(BACKEND),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert failed_garbage.returncode != 0
