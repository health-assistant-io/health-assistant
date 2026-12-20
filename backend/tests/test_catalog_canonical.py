"""Canonical JSON and strict parser vectors for the signed catalog (ADR-0089 §1.2)."""

from __future__ import annotations

import pytest

from app.extensions.catalog.canonical import (
    MAX_DOCUMENT_BYTES,
    MAX_NODES,
    MAX_SAFE_INTEGER,
    MAX_STRING_LENGTH,
    CanonicalJSONError,
    canonical_bytes,
    canonical_json,
    loads_strict,
)


def test_canonical_fixed_vector() -> None:
    value = {
        "c": [True, None, -9007199254740991],
        "a": 'é\n"<&',
        "b": 1,
    }
    assert canonical_bytes(value) == (
        b'{"a":"\xc3\xa9\\n\\"<&","b":1,"c":[true,null,-9007199254740991]}'
    )


def test_keys_sort_by_unicode_code_point_recursively() -> None:
    assert canonical_json({"z": 1, "Z": 2, "é": 3, "a": {"β": 1, "a": 2}}) == (
        '{"Z":2,"a":{"a":2,"β":1},"z":1,"é":3}'
    )


def test_escapes_are_json_only_no_html_escaping() -> None:
    value = {
        "quote": '"',
        "backslash": "\\",
        "newline": "\n\t\r\b\f",
        "control": "\x00\x01\x1f",
        "html": "<script>&</script>",
        "slash": "/",
    }
    rendered = canonical_json(value)
    assert '"html":"<script>&</script>"' in rendered
    assert '"slash":"/"' in rendered
    assert '"quote":"\\""' in rendered
    assert '"backslash":"\\\\"' in rendered
    assert '"newline":"\\n\\t\\r\\b\\f"' in rendered
    assert '"control":"\\u0000\\u0001\\u001f"' in rendered


def test_compact_separators_and_array_order_preserved() -> None:
    assert canonical_bytes({"b": [3, 1, 2], "a": []}) == b'{"a":[],"b":[3,1,2]}'


def test_integer_safe_boundaries_accepted_and_negative_zero_normalized() -> None:
    assert canonical_bytes(MAX_SAFE_INTEGER) == b"9007199254740991"
    assert canonical_bytes(-MAX_SAFE_INTEGER) == b"-9007199254740991"
    assert canonical_bytes(-0) == b"0"
    assert loads_strict("-0") == 0
    assert canonical_bytes({"n": -1}) == b'{"n":-1}'


@pytest.mark.parametrize("value", [MAX_SAFE_INTEGER + 1, -(MAX_SAFE_INTEGER + 1), 2**80])
def test_out_of_range_integers_rejected(value: int) -> None:
    with pytest.raises(CanonicalJSONError):
        canonical_bytes(value)
    with pytest.raises(CanonicalJSONError):
        loads_strict(str(value))


@pytest.mark.parametrize(
    "value",
    [0.0, 1.0, -0.0, 1.5, 1e2, 1e-3, float("nan"), float("inf"), float("-inf")],
)
def test_floats_and_non_finite_rejected_in_values(value: float) -> None:
    with pytest.raises(CanonicalJSONError):
        canonical_bytes({"value": value})


@pytest.mark.parametrize(
    "text",
    [
        '{"a": 1.0}',
        '{"a": 1e2}',
        '{"a": -0.0}',
        '{"a": 0.5}',
        '{"a": NaN}',
        '{"a": Infinity}',
        '{"a": -Infinity}',
    ],
)
def test_loads_strict_rejects_floats_and_non_finite_constants(text: str) -> None:
    with pytest.raises(CanonicalJSONError):
        loads_strict(text)


@pytest.mark.parametrize(
    "text",
    [
        '{"a":1,"a":2}',
        '{"a":{"b":1,"b":2}}',
        '{"a":1,"b":2,"a":3}',
    ],
)
def test_loads_strict_rejects_duplicate_keys(text: str) -> None:
    with pytest.raises(CanonicalJSONError):
        loads_strict(text)


def test_loads_strict_rejects_lone_surrogates_but_accepts_pairs() -> None:
    with pytest.raises(CanonicalJSONError):
        loads_strict('"\\ud800"')
    with pytest.raises(CanonicalJSONError):
        canonical_bytes({"x": "\ud800"})
    assert loads_strict('"\\ud83d\\ude00"') == "😀"
    assert canonical_bytes("😀") == b'"' + "😀".encode() + b'"'


def test_non_string_keys_and_unsupported_types_rejected() -> None:
    with pytest.raises(CanonicalJSONError):
        canonical_bytes({1: "a"})
    with pytest.raises(CanonicalJSONError):
        canonical_bytes({"a": (1, 2)})
    with pytest.raises(CanonicalJSONError):
        canonical_bytes({"a": {1, 2}})
    with pytest.raises(CanonicalJSONError):
        canonical_bytes({"a": object()})


def test_whitespace_is_ignored_at_parse_and_canonical_output_is_fixed() -> None:
    parsed = loads_strict(' { "b" : [ 1 , 2 ] , "a" : "x" } \n')
    assert canonical_bytes(parsed) == b'{"a":"x","b":[1,2]}'


def test_strict_parse_caps_depth_nodes_and_string_length() -> None:
    value: object = 1
    for _ in range(31):
        value = [value]
    assert canonical_bytes(loads_strict(canonical_bytes(value))) == canonical_bytes(value)
    too_deep: object = 1
    for _ in range(32):
        too_deep = [too_deep]
    with pytest.raises(CanonicalJSONError):
        loads_strict(canonical_bytes(too_deep))
    with pytest.raises(CanonicalJSONError):
        loads_strict(canonical_bytes(list(range(MAX_NODES + 1))))
    with pytest.raises(CanonicalJSONError):
        loads_strict(canonical_bytes("x" * (MAX_STRING_LENGTH + 1)))
    with pytest.raises(CanonicalJSONError):
        loads_strict(canonical_bytes({"k" * (MAX_STRING_LENGTH + 1): 1}))


def test_strict_parse_document_caps_utf8_and_bom() -> None:
    with pytest.raises(CanonicalJSONError):
        loads_strict(b"{" + b" " * MAX_DOCUMENT_BYTES + b"}")
    with pytest.raises(CanonicalJSONError):
        loads_strict(b"\xff")
    with pytest.raises(CanonicalJSONError):
        loads_strict(b'\xef\xbb\xbf{"a":1}')
    with pytest.raises(CanonicalJSONError):
        loads_strict(b"{not json")
    with pytest.raises(CanonicalJSONError):
        loads_strict(123)
