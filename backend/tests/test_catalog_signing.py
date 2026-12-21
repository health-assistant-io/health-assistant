"""Ed25519 signing, trust anchor and verification refusals (ADR-0089 §1)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.extensions.catalog import signing
from app.extensions.catalog.signing import (
    ERROR_CODES,
    CatalogVerificationError,
    b64url_encode,
    decode_signature,
    load_private_signing_key,
    load_trust_anchor,
    make_signature_entry,
    parse_trust_anchor,
    sign_detached,
    verify_detached,
    verify_signatures,
)

NOW = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)


def _key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def _public_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64url_encode(raw)


def _key_doc(
    key_id: str,
    key: Ed25519PrivateKey,
    *,
    status: str = "active",
    not_before: str = "2026-12-01T00:00:00Z",
    not_after: str | None = None,
) -> dict:
    return {
        "keyId": key_id,
        "alg": "Ed25519",
        "publicKey": _public_b64(key),
        "status": status,
        "notBefore": not_before,
        "notAfter": not_after,
    }


def _anchor(*keys: dict) -> signing.TrustAnchor:
    return parse_trust_anchor({"schemaVersion": 1, "keys": list(keys)})


def _signed() -> dict:
    return {"b": [1, 2], "a": {"x": "é"}}


def _sig_entry(key_id: str, key: Ed25519PrivateKey, signed: dict) -> dict:
    return make_signature_entry(signed, key_id, key)


def _expect_code(code: str, fn) -> None:
    with pytest.raises(CatalogVerificationError) as exc_info:
        fn()
    assert exc_info.value.code == code


def test_sign_and_verify_detached_roundtrip_and_tamper() -> None:
    key = _key()
    signed = _signed()
    signature = sign_detached(signed, key)
    assert len(signature) == 86
    assert "=" not in signature
    assert verify_detached(signed, signature, key.public_key()) is True
    assert (
        verify_detached({"a": {"x": "changed"}, "b": [1, 2]}, signature, key.public_key()) is False
    )
    other = _key()
    assert verify_detached(signed, signature, other.public_key()) is False


def test_verify_detached_malformed_input_raises_typed_while_mismatch_returns_false() -> None:
    key = _key()
    signed = _signed()
    signature = sign_detached(signed, key)
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_detached(signed, signature[:-1] + "=", key.public_key()),
    )
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_detached(signed, "not-a-signature", key.public_key()),
    )
    _expect_code(
        "catalog_schema_invalid",
        lambda: verify_detached({"bad": object()}, signature, key.public_key()),
    )
    assert verify_detached({"other": 1}, signature, key.public_key()) is False


def test_signature_encoding_is_strict_unpadded_base64url() -> None:
    key = _key()
    signature = sign_detached(_signed(), key)
    assert len(decode_signature(signature)) == 64
    _expect_code("catalog_signature_invalid", lambda: decode_signature(signature + "="))
    _expect_code("catalog_signature_invalid", lambda: decode_signature(signature[:-1]))
    _expect_code("catalog_signature_invalid", lambda: decode_signature(signature + "A"))
    _expect_code("catalog_signature_invalid", lambda: decode_signature("!" * 86))


def test_verify_signatures_passes_for_active_and_verify_only_keys() -> None:
    active = _key()
    verify_only = _key()
    signed = _signed()
    anchor = _anchor(
        _key_doc("key-active", active, status="active"),
        _key_doc("key-verify", verify_only, status="verify-only"),
    )
    single = [_sig_entry("key-active", active, signed)]
    assert verify_signatures(signed, single, anchor, now=NOW) == ("key-active",)
    dual = [
        _sig_entry("key-verify", verify_only, signed),
        _sig_entry("key-active", active, signed),
    ]
    assert verify_signatures(signed, dual, anchor, now=NOW) == (
        "key-verify",
        "key-active",
    )


def test_verify_signatures_rejects_tampered_payload_and_signature() -> None:
    key = _key()
    signed = _signed()
    anchor = _anchor(_key_doc("key-a", key))
    entry = _sig_entry("key-a", key, signed)
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures({"a": {"x": "tampered"}, "b": [1, 2]}, [entry], anchor, now=NOW),
    )
    bad_entry = dict(entry)
    bad_entry["signature"] = ("A" if entry["signature"][0] != "A" else "B") + entry["signature"][1:]
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures(signed, [bad_entry], anchor, now=NOW),
    )


def test_unknown_key_refused() -> None:
    key = _key()
    anchor = _anchor(_key_doc("key-a", key))
    entry = _sig_entry("key-missing", _key(), _signed())
    _expect_code(
        "catalog_key_unknown",
        lambda: verify_signatures(_signed(), [entry], anchor, now=NOW),
    )


def test_expired_and_not_yet_valid_keys_refused() -> None:
    key = _key()
    signed = _signed()
    expired_anchor = _anchor(
        _key_doc(
            "key-expired",
            key,
            not_before="2026-01-01T00:00:00Z",
            not_after="2026-12-18T00:00:00Z",
        )
    )
    _expect_code(
        "catalog_key_expired",
        lambda: verify_signatures(
            signed, [_sig_entry("key-expired", key, signed)], expired_anchor, now=NOW
        ),
    )
    early_anchor = _anchor(_key_doc("key-early", key, not_before="2026-12-20T00:00:00Z"))
    _expect_code(
        "catalog_key_expired",
        lambda: verify_signatures(
            signed, [_sig_entry("key-early", key, signed)], early_anchor, now=NOW
        ),
    )
    inside = _anchor(
        _key_doc(
            "key-window",
            key,
            not_before="2026-12-19T00:00:00Z",
            not_after="2026-12-19T23:59:59Z",
        )
    )
    assert verify_signatures(signed, [_sig_entry("key-window", key, signed)], inside, now=NOW) == (
        "key-window",
    )


def test_revoked_key_and_dual_sign_rotation_rule() -> None:
    revoked_key = _key()
    active_key = _key()
    signed = _signed()
    revoked_doc = _key_doc("key-old", revoked_key, status="revoked")
    active_doc = _key_doc("key-new", active_key, status="active")
    anchor = _anchor(revoked_doc, active_doc)
    only_revoked = [_sig_entry("key-old", revoked_key, signed)]
    _expect_code(
        "catalog_key_revoked",
        lambda: verify_signatures(signed, only_revoked, anchor, now=NOW),
    )
    both = [
        _sig_entry("key-old", revoked_key, signed),
        _sig_entry("key-new", active_key, signed),
    ]
    assert verify_signatures(signed, both, anchor, now=NOW) == ("key-new",)


@pytest.mark.parametrize("alg", ["none", "RSA", "ed25519", ""])
def test_non_ed25519_alg_refused(alg: str) -> None:
    key = _key()
    signed = _signed()
    anchor = _anchor(_key_doc("key-a", key))
    entry = _sig_entry("key-a", key, signed)
    entry["alg"] = alg
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures(signed, [entry], anchor, now=NOW),
    )


def test_signature_list_shape_rules() -> None:
    key = _key()
    signed = _signed()
    anchor = _anchor(_key_doc("key-a", key))
    entry = _sig_entry("key-a", key, signed)
    _expect_code(
        "catalog_signature_missing",
        lambda: verify_signatures(signed, [], anchor, now=NOW),
    )
    _expect_code(
        "catalog_signature_missing",
        lambda: verify_signatures(signed, None, anchor, now=NOW),
    )
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures(signed, [entry] * 3, anchor, now=NOW),
    )
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures(signed, [entry, dict(entry)], anchor, now=NOW),
    )
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures(signed, [{**entry, "extra": 1}], anchor, now=NOW),
    )
    _expect_code(
        "catalog_signature_invalid",
        lambda: verify_signatures(
            signed, [{**entry, "signature": entry["signature"][:-1] + "="}], anchor, now=NOW
        ),
    )


def test_trust_anchor_loader_fails_closed(tmp_path: Path) -> None:
    key = _key()
    good = {"schemaVersion": 1, "keys": [_key_doc("key-a", key)]}
    good_path = tmp_path / "anchor.json"
    good_path.write_text(json.dumps(good), encoding="utf-8")
    loaded = load_trust_anchor(good_path)
    assert loaded.order == ("key-a",)
    assert loaded.get("key-a").status == "active"

    _expect_code(
        "catalog_trust_anchor_invalid",
        lambda: load_trust_anchor(tmp_path / "missing.json"),
    )

    def _bad(document: object) -> None:
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        _expect_code("catalog_trust_anchor_invalid", lambda: load_trust_anchor(path))

    _bad({"schemaVersion": 2, "keys": [_key_doc("key-a", key)]})
    _bad({"schemaVersion": 1, "keys": []})
    _bad({"schemaVersion": 1, "keys": [_key_doc("key-a", key)], "extra": 1})
    _bad({"schemaVersion": 1, "keys": [_key_doc("key-a", key), _key_doc("key-a", key)]})
    _bad({"schemaVersion": 1, "keys": [{**_key_doc("key-a", key), "alg": "RSA"}]})
    _bad({"schemaVersion": 1, "keys": [{**_key_doc("key-a", key), "status": "retired"}]})
    _bad({"schemaVersion": 1, "keys": [{**_key_doc("key-a", key), "keyId": "A"}]})
    _bad(
        {
            "schemaVersion": 1,
            "keys": [
                {
                    **_key_doc("key-a", key),
                    "notBefore": "2026-12-20T00:00:00Z",
                    "notAfter": "2026-12-19T00:00:00Z",
                }
            ],
        }
    )
    _bad(
        {
            "schemaVersion": 1,
            "keys": [{**_key_doc("key-a", key), "notBefore": "not-a-time"}],
        }
    )
    for bad_public in (
        "",
        "AAAA",
        "A" * 42,
        "A" * 44,
        "A" * 43 + "=",
        "!" * 43,
        b64url_encode(b"\x00" * 32),
    ):
        _bad(
            {
                "schemaVersion": 1,
                "keys": [{**_key_doc("key-a", key), "publicKey": bad_public}],
            }
        )


def test_trust_anchor_rejects_private_key_material(tmp_path: Path) -> None:
    key = _key()
    doc_with_d = {
        "schemaVersion": 1,
        "keys": [{**_key_doc("key-a", key), "d": "secret"}],
    }
    _expect_code(
        "catalog_trust_anchor_private_key",
        lambda: parse_trust_anchor(doc_with_d),
    )
    doc_with_pem = {
        "schemaVersion": 1,
        "keys": [
            {
                **_key_doc("key-a", key),
                "publicKey": "-----BEGIN PRIVATE KEY-----\nmaterial\n",
            }
        ],
    }
    _expect_code(
        "catalog_trust_anchor_private_key",
        lambda: parse_trust_anchor(doc_with_pem),
    )
    pem_path = tmp_path / "private.pem"
    pem_path.write_text(
        "-----BEGIN PRIVATE KEY-----\nmaterial\n-----END PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    _expect_code(
        "catalog_trust_anchor_private_key",
        lambda: load_trust_anchor(pem_path),
    )


def test_verify_signatures_rejects_non_aware_time() -> None:
    key = _key()
    signed = _signed()
    anchor = _anchor(_key_doc("key-a", key))
    entry = [_sig_entry("key-a", key, signed)]
    _expect_code(
        "catalog_schema_invalid",
        lambda: verify_signatures(signed, entry, anchor, now="2026-12-19T12:00:00Z"),
    )
    _expect_code(
        "catalog_schema_invalid",
        lambda: verify_signatures(signed, entry, anchor, now=datetime(2026, 12, 19, 12, 0, 0)),
    )
    _expect_code(
        "catalog_schema_invalid",
        lambda: verify_signatures(signed, entry, anchor, now=12345),
    )


@pytest.mark.parametrize(
    "code",
    [
        "catalog_unavailable",
        "catalog_entry_mismatch",
        "catalog_stale",
        "catalog_conflict",
        "catalog_state_oversize",
    ],
)
def test_adr_error_codes_are_closed_and_messages_are_bounded(code: str) -> None:
    assert code in ERROR_CODES
    error = CatalogVerificationError(code, "x" * 500)
    assert error.code == code
    assert len(error.message) == 200
    assert error.message in str(error)


def test_shipped_trust_anchor_loads_and_is_ed25519() -> None:
    anchor = load_trust_anchor()
    assert anchor.order
    for key_id in anchor.order:
        key = anchor.get(key_id)
        assert key is not None
        assert key.alg == "Ed25519"
        assert key.status in ("active", "verify-only", "revoked")
    assert all(key_id in anchor.keys for key_id in anchor.order)


def test_private_signing_key_loader_supports_pem_and_raw(tmp_path: Path) -> None:
    key = _key()
    pem_path = tmp_path / "key.pem"
    pem_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    raw_path = tmp_path / "key.raw"
    raw_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    assert sign_detached(_signed(), load_private_signing_key(pem_path)) == sign_detached(
        _signed(), load_private_signing_key(raw_path)
    )
    bad_path = tmp_path / "bad.key"
    bad_path.write_bytes(b"short")
    _expect_code(
        "catalog_signing_key_invalid",
        lambda: load_private_signing_key(bad_path),
    )
    _expect_code(
        "catalog_signing_key_invalid",
        lambda: load_private_signing_key(tmp_path / "missing.key"),
    )
