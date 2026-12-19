"""Ed25519 detached signatures, trust anchor and verification rules (ADR-0089 §1).

The trust anchor ships read-only beside this module (``trust-anchor.json``).
Its loader fails closed on missing/empty/unknown-schema anchors, non-Ed25519
keys, any private-key material, duplicate ``keyId`` values, malformed base64
or wrong-length/weak public keys. Production overrides exist only as explicit
caller arguments (never an environment switch); tests inject a synthetic
anchor, key and verification time.

Signatures are detached Ed25519 over ``canonical_bytes(signed)`` and encoded
as **base64url without padding** (43 chars for a 32-byte public key, 86 chars
for a 64-byte signature). The verifier accepts only that canonical unpadded
form; padded, non-canonical or wrong-length encodings are refused.

Verification rule: at least one signature from 1-2 entries (unique ``keyId``,
``alg`` exactly ``Ed25519``) must verify under a trusted key whose status is
``active`` or ``verify-only`` and whose validity window contains the
verification time. Signatures by unknown/expired/revoked keys are ignored; if
none verifies the refusal carries one of the typed codes below.
"""

from __future__ import annotations

import base64
import binascii
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, NoReturn

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from app.extensions.catalog.canonical import (
    CanonicalJSONError,
    canonical_bytes,
    loads_strict,
)

ALGORITHM = "Ed25519"
SIGNATURE_BYTES = 64
PUBLIC_KEY_BYTES = 32
MAX_SIGNATURES = 2
MAX_TRUST_ANCHOR_BYTES = 64 * 1024
MAX_ANCHOR_KEYS = 32
KEY_STATUSES = ("active", "verify-only", "revoked")
VERIFYING_STATUSES = ("active", "verify-only")
_KEY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
_RFC3339_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(Z|[+-]\d{2}:\d{2})$")
_B64URL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
_ERROR_MESSAGE_CAP = 200

ERROR_CODES = frozenset(
    {
        "catalog_asset_invalid",
        "catalog_baseline_invalid",
        "catalog_checksum_mismatch",
        "catalog_conflict",
        "catalog_device_invalid",
        "catalog_document_oversize",
        "catalog_entry_duplicate",
        "catalog_entry_mismatch",
        "catalog_key_expired",
        "catalog_key_revoked",
        "catalog_key_unknown",
        "catalog_manifest_digest_mismatch",
        "catalog_parse_error",
        "catalog_reference_invalid",
        "catalog_revocation_duplicate",
        "catalog_revocation_invalid",
        "catalog_schema_invalid",
        "catalog_signature_invalid",
        "catalog_signature_missing",
        "catalog_signing_key_invalid",
        "catalog_stale",
        "catalog_state_oversize",
        "catalog_trust_anchor_invalid",
        "catalog_trust_anchor_private_key",
        "catalog_unavailable",
        "catalog_unsupported_version",
    }
)


class CatalogVerificationError(ValueError):
    """Typed, bounded catalog refusal (``code`` + safe ``message``)."""

    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown catalog error code: {code!r}")
        self.code = code
        self.message = message[:_ERROR_MESSAGE_CAP]
        super().__init__(f"{code}: {self.message}")


def _fail(code: str, message: str) -> NoReturn:
    raise CatalogVerificationError(code, message)


@dataclass(frozen=True)
class AnchorKey:
    key_id: str
    alg: str
    public_key: Ed25519PublicKey
    public_key_bytes: bytes
    status: str
    not_before: datetime
    not_after: datetime | None

    def is_verifying_status(self) -> bool:
        return self.status in VERIFYING_STATUSES

    def in_window(self, now: datetime) -> bool:
        if now < self.not_before:
            return False
        return self.not_after is None or now <= self.not_after


@dataclass(frozen=True)
class TrustAnchor:
    keys: Mapping[str, AnchorKey]
    order: tuple[str, ...]

    def get(self, key_id: str) -> AnchorKey | None:
        return self.keys.get(key_id)


@dataclass(frozen=True)
class SignatureEntry:
    key_id: str
    alg: str
    signature: str
    signature_bytes: bytes


def trust_anchor_path() -> Path:
    """Default shipped trust anchor beside this module."""
    return Path(__file__).with_name("trust-anchor.json")


def parse_rfc3339_utc(value: Any) -> datetime:
    """Parse an RFC3339 timestamp with timezone to an aware UTC datetime."""
    if not isinstance(value, str) or not _RFC3339_RE.match(value):
        raise ValueError("not an RFC3339 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("not a valid RFC3339 timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("timestamp requires a timezone")
    return parsed.astimezone(UTC)


def normalize_timestamp(value: Any) -> str:
    """Normalize an RFC3339 timestamp to UTC seconds ``YYYY-MM-DDTHH:MM:SSZ``."""
    parsed = parse_rfc3339_utc(value)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def b64url_encode(raw: bytes) -> str:
    """Encode bytes as base64url without padding."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_b64url(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("empty base64url value")
    if "=" in value:
        raise ValueError("padding is not allowed")
    if any(char not in _B64URL_CHARS for char in value):
        raise ValueError("non-base64url character")
    padded = value + "=" * (-len(value) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError):
        raise ValueError("malformed base64url value") from None
    if b64url_encode(raw) != value:
        raise ValueError("non-canonical base64url value")
    return raw


def decode_signature(value: Any) -> bytes:
    """Decode a canonical unpadded base64url Ed25519 signature (64 bytes)."""
    if not isinstance(value, str):
        _fail("catalog_signature_invalid", "signature must be a string")
    try:
        raw = _decode_b64url(value)
    except ValueError:
        _fail("catalog_signature_invalid", "signature is not canonical base64url")
    if len(raw) != SIGNATURE_BYTES:
        _fail("catalog_signature_invalid", "signature must be 64 bytes")
    return raw


def decode_public_key(value: Any) -> bytes:
    """Decode a canonical unpadded base64url Ed25519 public key (32 bytes)."""
    if not isinstance(value, str):
        _fail("catalog_trust_anchor_invalid", "public key must be a string")
    try:
        raw = _decode_b64url(value)
    except ValueError:
        _fail("catalog_trust_anchor_invalid", "public key is not canonical base64url")
    if len(raw) != PUBLIC_KEY_BYTES:
        _fail("catalog_trust_anchor_invalid", "public key must be 32 bytes")
    if raw == b"\x00" * PUBLIC_KEY_BYTES:
        _fail("catalog_trust_anchor_invalid", "public key is weak")
    return raw


def _contains_private_material(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and key in {"d", "privateKey", "private_key", "seed"}:
                return True
            if _contains_private_material(item):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_private_material(item) for item in value)
    if isinstance(value, str):
        upper = value.upper()
        if "-----BEGIN" in upper or "PRIVATE KEY" in upper:
            return True
    return False


def parse_trust_anchor(document: Any) -> TrustAnchor:
    """Validate and freeze a parsed trust anchor (fails closed)."""
    if _contains_private_material(document):
        _fail("catalog_trust_anchor_private_key", "private-key material is not allowed")
    if not isinstance(document, Mapping):
        _fail("catalog_trust_anchor_invalid", "trust anchor must be an object")
    if set(document.keys()) != {"schemaVersion", "keys"}:
        _fail("catalog_trust_anchor_invalid", "trust anchor has an invalid shape")
    schema = document.get("schemaVersion")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != 1:
        _fail("catalog_trust_anchor_invalid", "unsupported trust anchor schemaVersion")
    raw_keys = document.get("keys")
    if not isinstance(raw_keys, list) or not raw_keys:
        _fail("catalog_trust_anchor_invalid", "trust anchor has no keys")
    if len(raw_keys) > MAX_ANCHOR_KEYS:
        _fail("catalog_trust_anchor_invalid", "trust anchor has too many keys")
    keys: dict[str, AnchorKey] = {}
    order: list[str] = []
    required = {"keyId", "alg", "publicKey", "status", "notBefore", "notAfter"}
    for index, raw_key in enumerate(raw_keys):
        where = f"keys[{index}]"
        if not isinstance(raw_key, Mapping) or set(raw_key.keys()) != required:
            _fail("catalog_trust_anchor_invalid", f"{where} has an invalid shape")
        if _contains_private_material(raw_key):
            _fail(
                "catalog_trust_anchor_private_key",
                f"{where} contains private-key material",
            )
        key_id = raw_key.get("keyId")
        if not isinstance(key_id, str) or not _KEY_ID_RE.match(key_id):
            _fail("catalog_trust_anchor_invalid", f"{where}.keyId has invalid grammar")
        if key_id in keys:
            _fail("catalog_trust_anchor_invalid", "duplicate keyId in trust anchor")
        alg = raw_key.get("alg")
        if alg != ALGORITHM:
            _fail("catalog_trust_anchor_invalid", f"{where}.alg must be Ed25519")
        raw_public = decode_public_key(raw_key.get("publicKey"))
        try:
            public_key = Ed25519PublicKey.from_public_bytes(raw_public)
        except Exception:
            _fail("catalog_trust_anchor_invalid", f"{where}.publicKey is malformed")
        status = raw_key.get("status")
        if status not in KEY_STATUSES:
            _fail("catalog_trust_anchor_invalid", f"{where}.status is invalid")
        try:
            not_before = parse_rfc3339_utc(raw_key.get("notBefore"))
        except ValueError:
            _fail("catalog_trust_anchor_invalid", f"{where}.notBefore is invalid")
        raw_not_after = raw_key.get("notAfter")
        if raw_not_after is None:
            not_after = None
        else:
            try:
                not_after = parse_rfc3339_utc(raw_not_after)
            except ValueError:
                _fail("catalog_trust_anchor_invalid", f"{where}.notAfter is invalid")
            if not_after < not_before:
                _fail(
                    "catalog_trust_anchor_invalid",
                    f"{where}.notAfter is before notBefore",
                )
        keys[key_id] = AnchorKey(
            key_id=key_id,
            alg=str(alg),
            public_key=public_key,
            public_key_bytes=raw_public,
            status=str(status),
            not_before=not_before,
            not_after=not_after,
        )
        order.append(key_id)
    return TrustAnchor(keys=MappingProxyType(keys), order=tuple(order))


def load_trust_anchor(path: str | Path | None = None) -> TrustAnchor:
    """Read and validate a trust anchor file (defaults to the shipped anchor)."""
    source = Path(path) if path is not None else trust_anchor_path()
    try:
        with source.open("rb") as handle:
            raw = handle.read(MAX_TRUST_ANCHOR_BYTES + 1)
    except OSError:
        _fail("catalog_trust_anchor_invalid", "trust anchor could not be read")
    if len(raw) > MAX_TRUST_ANCHOR_BYTES:
        _fail("catalog_trust_anchor_invalid", "trust anchor exceeds the size cap")
    if b"-----BEGIN" in raw.upper() or b"PRIVATE KEY" in raw.upper():
        _fail("catalog_trust_anchor_private_key", "PEM key material is not allowed")
    try:
        document = loads_strict(raw, max_bytes=MAX_TRUST_ANCHOR_BYTES)
    except CanonicalJSONError:
        _fail("catalog_trust_anchor_invalid", "trust anchor is not valid strict JSON")
    return parse_trust_anchor(document)


def load_private_signing_key(path: str | Path) -> Ed25519PrivateKey:
    """Load an Ed25519 private key from a PEM file or a raw 32-byte file.

    Only the generator/release job calls this; errors never echo key bytes.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError:
        _fail("catalog_signing_key_invalid", "signing key could not be read")
    if raw.startswith(b"-----BEGIN"):
        try:
            key = serialization.load_pem_private_key(raw, password=None)
        except Exception:
            _fail("catalog_signing_key_invalid", "PEM signing key is not readable")
        if not isinstance(key, Ed25519PrivateKey):
            _fail("catalog_signing_key_invalid", "signing key must be Ed25519")
        return key
    if len(raw) != 32:
        _fail("catalog_signing_key_invalid", "raw signing key must be 32 bytes")
    try:
        return Ed25519PrivateKey.from_private_bytes(raw)
    except Exception:
        _fail("catalog_signing_key_invalid", "raw signing key is not valid Ed25519")


def private_key_public_bytes(private_key: Ed25519PrivateKey) -> bytes:
    """Raw 32-byte public key for an Ed25519 private key."""
    return private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )


def sign_detached(signed: Any, private_key: Ed25519PrivateKey) -> str:
    """Sign ``canonical_bytes(signed)`` and return the base64url signature."""
    try:
        payload = canonical_bytes(signed)
    except CanonicalJSONError:
        _fail("catalog_schema_invalid", "signed object is not canonical JSON")
    return b64url_encode(private_key.sign(payload))


def verify_detached(signed: Any, signature: str, public_key: Ed25519PublicKey) -> bool:
    """Verify a base64url detached signature over ``canonical_bytes(signed)``.

    Contract: returns ``False`` for a well-formed 64-byte base64url signature
    that does not verify (tampered payload, wrong key, bit-flipped signature).
    Raises a typed :class:`CatalogVerificationError` for malformed signature
    encodings (``catalog_signature_invalid``) or a non-canonical signed object
    (``catalog_schema_invalid``) — callers can distinguish malformed input from
    a cryptographic mismatch.
    """
    try:
        payload = canonical_bytes(signed)
    except CanonicalJSONError:
        _fail("catalog_schema_invalid", "signed object is not canonical JSON")
    raw_signature = decode_signature(signature)
    try:
        public_key.verify(raw_signature, payload)
    except InvalidSignature:
        return False
    return True


def make_signature_entry(
    signed: Any,
    key_id: str,
    private_key: Ed25519PrivateKey,
) -> dict[str, str]:
    """Build one envelope signature object for ``keyId``."""
    if not isinstance(key_id, str) or not _KEY_ID_RE.match(key_id):
        _fail("catalog_schema_invalid", "signing keyId has invalid grammar")
    return {
        "keyId": key_id,
        "alg": ALGORITHM,
        "signature": sign_detached(signed, private_key),
    }


def parse_signature_entries(raw_signatures: Any) -> tuple[SignatureEntry, ...]:
    """Schema-check the envelope ``signatures`` list before any verification."""
    if raw_signatures is None:
        _fail("catalog_signature_missing", "catalog envelope has no signatures")
    if not isinstance(raw_signatures, list):
        _fail("catalog_signature_invalid", "signatures must be a list")
    if not raw_signatures:
        _fail("catalog_signature_missing", "catalog envelope has no signatures")
    if len(raw_signatures) > MAX_SIGNATURES:
        _fail("catalog_signature_invalid", "too many signatures")
    entries: list[SignatureEntry] = []
    seen: set[str] = set()
    expected = {"keyId", "alg", "signature"}
    for index, item in enumerate(raw_signatures):
        if not isinstance(item, Mapping) or set(item.keys()) != expected:
            _fail("catalog_signature_invalid", f"signatures[{index}] has an invalid shape")
        key_id = item.get("keyId")
        if not isinstance(key_id, str) or not _KEY_ID_RE.match(key_id):
            _fail("catalog_signature_invalid", f"signatures[{index}].keyId is invalid")
        if key_id in seen:
            _fail("catalog_signature_invalid", "duplicate signature keyId")
        seen.add(key_id)
        alg = item.get("alg")
        if alg != ALGORITHM:
            _fail("catalog_signature_invalid", f"signatures[{index}].alg must be Ed25519")
        raw_signature = item.get("signature")
        raw_bytes = decode_signature(raw_signature)
        entries.append(
            SignatureEntry(
                key_id=key_id,
                alg=str(alg),
                signature=str(raw_signature),
                signature_bytes=raw_bytes,
            )
        )
    return tuple(entries)


def verify_signatures(
    signed: Any,
    raw_signatures: Any,
    anchor: TrustAnchor,
    *,
    now: datetime | None = None,
) -> tuple[str, ...]:
    """Verify envelope signatures against ``anchor`` at ``now`` (UTC).

    Returns the verified signing key ids in envelope order. Raises a typed
    :class:`CatalogVerificationError` when no signature verifies.
    """
    entries = parse_signature_entries(raw_signatures)
    try:
        payload = canonical_bytes(signed)
    except CanonicalJSONError:
        _fail("catalog_schema_invalid", "signed object is not canonical JSON")
    if now is None:
        current = utc_now()
    else:
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            _fail(
                "catalog_schema_invalid",
                "verification time must be a timezone-aware datetime",
            )
        current = now.astimezone(UTC)
    verified: list[str] = []
    failures: list[str] = []
    for entry in entries:
        key = anchor.get(entry.key_id)
        if key is None:
            failures.append("catalog_key_unknown")
            continue
        if key.status == "revoked":
            failures.append("catalog_key_revoked")
            continue
        if not key.in_window(current):
            failures.append("catalog_key_expired")
            continue
        try:
            key.public_key.verify(entry.signature_bytes, payload)
        except InvalidSignature:
            failures.append("catalog_signature_invalid")
            continue
        except Exception:
            failures.append("catalog_signature_invalid")
            continue
        verified.append(entry.key_id)
    if verified:
        return tuple(verified)
    if "catalog_signature_invalid" in failures:
        _fail("catalog_signature_invalid", "no signature verified under a trusted key")
    if "catalog_key_revoked" in failures:
        _fail("catalog_key_revoked", "signing key is revoked")
    if "catalog_key_expired" in failures:
        _fail("catalog_key_expired", "signing key is outside its validity window")
    if "catalog_key_unknown" in failures:
        _fail("catalog_key_unknown", "signing key is not trusted")
    _fail("catalog_signature_invalid", "no signature verified under a trusted key")


def utc_now() -> datetime:
    """Injectable wall-clock default (kept as a function for tests)."""
    return datetime.fromtimestamp(time.time(), tz=UTC)


__all__ = [
    "ALGORITHM",
    "ERROR_CODES",
    "KEY_STATUSES",
    "MAX_SIGNATURES",
    "MAX_TRUST_ANCHOR_BYTES",
    "PUBLIC_KEY_BYTES",
    "SIGNATURE_BYTES",
    "VERIFYING_STATUSES",
    "AnchorKey",
    "CatalogVerificationError",
    "SignatureEntry",
    "TrustAnchor",
    "b64url_encode",
    "decode_public_key",
    "decode_signature",
    "load_private_signing_key",
    "load_trust_anchor",
    "make_signature_entry",
    "normalize_timestamp",
    "parse_rfc3339_utc",
    "parse_signature_entries",
    "parse_trust_anchor",
    "private_key_public_bytes",
    "sign_detached",
    "trust_anchor_path",
    "utc_now",
    "verify_detached",
    "verify_signatures",
]
