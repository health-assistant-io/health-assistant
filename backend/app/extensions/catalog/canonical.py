"""Deterministic canonical JSON for the signed integration catalog (ADR-0089 §1.2).

One helper is the single canonicalizer used by the generator, the signer, the
verifier and the response-Etag derivations:

* object keys sort recursively by Unicode code point; arrays keep order;
* compact separators ``","`` / ``":"``, UTF-8, ``ensure_ascii=False``;
* only objects, arrays, strings, booleans, ``null`` and integers within the
  safe range ``|n| <= 2**53 - 1``; floats (including integral floats), ``NaN``
  and ``Infinity`` are refused, and out-of-range integers are refused rather
  than rounded;
* lone surrogates and non-string object keys are refused; escaping follows
  JSON with no HTML escaping.

:func:`loads_strict` is the companion strict JSON reader for untrusted catalog
bytes: it rejects duplicate keys, floats and non-standard constants, and
enforces the ADR-0089 §5 parse caps (512 KiB document, depth 32, 4096 nodes,
64 KiB strings).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

MAX_SAFE_INTEGER = 9_007_199_254_740_991
MAX_DOCUMENT_BYTES = 512 * 1024
MAX_DEPTH = 32
MAX_NODES = 4096
MAX_STRING_LENGTH = 64 * 1024


class CanonicalJSONError(ValueError):
    """The value or document is not acceptable canonical-JSON input."""


def _check_text(value: str) -> None:
    for char in value:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            raise CanonicalJSONError("lone surrogates are not allowed")


def _normalize(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
            raise CanonicalJSONError("integer outside the safe range")
        return value
    if isinstance(value, float):
        raise CanonicalJSONError("floats are not allowed")
    if isinstance(value, str):
        _check_text(value)
        return value
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if isinstance(value, Mapping):
        keys: list[str] = []
        for key in value:
            if not isinstance(key, str):
                raise CanonicalJSONError("object keys must be strings")
            _check_text(key)
            keys.append(key)
        keys.sort()
        return {key: _normalize(value[key]) for key in keys}
    raise CanonicalJSONError("unsupported JSON value type")


def canonical_json(value: Any) -> str:
    """Render ``value`` to the canonical JSON text (raises :class:`CanonicalJSONError`)."""
    try:
        normalized = _normalize(value)
    except RecursionError:
        raise CanonicalJSONError("nesting exceeds the supported depth") from None
    return json.dumps(
        normalized,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_bytes(value: Any) -> bytes:
    """Render ``value`` to canonical JSON UTF-8 bytes."""
    return canonical_json(value).encode("utf-8")


def _reject_float(_token: str) -> Any:
    raise CanonicalJSONError("floats are not allowed")


def _reject_constant(_token: str) -> Any:
    raise CanonicalJSONError("NaN/Infinity are not allowed")


def _parse_int(token: str) -> int:
    if len(token) > 20:
        raise CanonicalJSONError("integer outside the safe range")
    value = int(token)
    if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
        raise CanonicalJSONError("integer outside the safe range")
    return value


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CanonicalJSONError("duplicate object keys are not allowed")
        result[key] = value
    return result


def _check_text_capped(value: str) -> None:
    if len(value) > MAX_STRING_LENGTH:
        raise CanonicalJSONError("string exceeds the length cap")
    _check_text(value)


def _walk(document: Any) -> None:
    stack: list[tuple[Any, int]] = [(document, 1)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            raise CanonicalJSONError("document exceeds the node cap")
        if depth > MAX_DEPTH:
            raise CanonicalJSONError("document exceeds the depth cap")
        if isinstance(value, str):
            _check_text_capped(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                if not isinstance(key, str):
                    raise CanonicalJSONError("object keys must be strings")
                _check_text_capped(key)
                stack.append((item, depth + 1))
        elif isinstance(value, list):
            for item in value:
                stack.append((item, depth + 1))
        elif value is None or isinstance(value, bool):
            continue
        elif isinstance(value, int):
            if not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
                raise CanonicalJSONError("integer outside the safe range")
        else:
            raise CanonicalJSONError("unsupported JSON value type")


def loads_strict(
    data: bytes | bytearray | memoryview | str,
    *,
    max_bytes: int = MAX_DOCUMENT_BYTES,
) -> Any:
    """Parse untrusted JSON strictly, enforcing duplicate-key, number and size caps.

    Raises :class:`CanonicalJSONError` with a bounded message — never copies
    raw document bytes into the error.
    """
    if isinstance(data, str):
        _check_text(data)
        raw = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray, memoryview)):
        raw = bytes(data)
    else:
        raise CanonicalJSONError("document must be bytes or text")
    if len(raw) > max_bytes:
        raise CanonicalJSONError("document exceeds the size cap")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise CanonicalJSONError("UTF-8 BOM is not allowed")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise CanonicalJSONError("document is not valid UTF-8") from None
    try:
        document = json.loads(
            text,
            object_pairs_hook=_pairs,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
            parse_int=_parse_int,
        )
    except CanonicalJSONError:
        raise
    except (json.JSONDecodeError, RecursionError):
        raise CanonicalJSONError("document is not valid JSON") from None
    _walk(document)
    return document


__all__ = [
    "MAX_DEPTH",
    "MAX_DOCUMENT_BYTES",
    "MAX_NODES",
    "MAX_SAFE_INTEGER",
    "MAX_STRING_LENGTH",
    "CanonicalJSONError",
    "canonical_bytes",
    "canonical_json",
    "loads_strict",
]
