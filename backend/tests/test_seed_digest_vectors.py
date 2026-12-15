"""JS↔Python digest/derivation vectors (ADR-0078 §2; plan 80 P2.0).

``contracts/seed-repo.vectors.json`` is a synthetic vector — a CC0 manifest
and one item file, no product content — whose digest and derivations were
computed by the family core algorithm (``dev/contracts/seed-repo/lib``). The
cross-product vector table stays in the family dev repo
(``dev/contracts/seed-repo/fixtures/vectors.json``) and is not vendored here:
the app pins the port, not another product's pack. These tests are that pin:
the Python implementation must reproduce the same whole-pack digest and the
same derivation the family core (``lib/manifest.mjs``) produces.
"""

import json
import re
from pathlib import Path

from app.core.seed_pack import canonical_json, derive_manifest, pack_digest

REPO_ROOT = Path(__file__).resolve().parents[2]
VECTORS = REPO_ROOT / "contracts" / "seed-repo.vectors.json"
BARE_HEX = re.compile(r"^[0-9a-f]{64}$")


def _vectors() -> dict:
    return json.loads(VECTORS.read_text(encoding="utf-8"))


def test_digest_vectors_match_the_family_core():
    vectors = _vectors()
    assert vectors["contract"] == "seed-repo-vectors"
    assert vectors["digest"], "the vector table carries at least one digest case"

    for case in vectors["digest"]:
        files = {entry["path"]: entry["content"] for entry in case["files"]}
        digest = pack_digest(case["manifest"], files)
        assert digest == case["sha256"], case["name"]
        assert BARE_HEX.match(digest), f"{case['name']}: storage form must be bare 64-hex"
        assert not digest.startswith("sha256:"), case["name"]


def test_digest_is_bare_64_hex_not_careers_wire_value():
    """The port returns the storage form — career's prefixed return value
    would overflow the ``String(64)`` column and fail the cache guard."""
    vectors = _vectors()
    case = vectors["digest"][0]
    files = {entry["path"]: entry["content"] for entry in case["files"]}
    digest = pack_digest(case["manifest"], files)
    assert len(digest) == 64
    assert digest == case["sha256"]


def test_derive_vectors_match_the_family_core():
    for case in _vectors()["derive"]:
        assert derive_manifest(case["manifest"]) == case["expected"], case["name"]


def test_derive_changes_exactly_scope_and_priority():
    for case in _vectors()["derive"]:
        original = case["manifest"]
        derived = derive_manifest(original)
        assert set(derived) == set(original)
        for key, value in original.items():
            if key in ("scope", "priority"):
                continue
            assert derived[key] == value, f"{case['name']}: {key} must stay byte-identical"
        assert derived["scope"] == "system"
        assert derived["priority"] == 0


def test_derive_does_not_default_an_absent_role():
    manifest = {
        "id": "neuronection-example",
        "schema_version": "1.0",
        "version": "1.0.0",
        "license": "CC-BY-4.0",
        "scope": "tenant",
        "priority": 500,
        "item_files": [{"path": "items/skills/skills.json", "sha256": "0" * 64}],
    }
    derived = derive_manifest(manifest)
    assert "role" not in derived
    assert manifest["scope"] == "tenant" and manifest["priority"] == 500


def test_canonical_json_sorts_recursively_and_emits_utf8():
    value = {"b": {"z": 1, "a": "é"}, "a": [3, 2]}
    assert canonical_json(value) == '{"a":[3,2],"b":{"a":"é","z":1}}'


def test_digest_covers_the_full_manifest():
    """A human-facing field change moves the digest: the law digests the
    whole manifest, not just the content-addressed pins."""
    vectors = _vectors()
    case = vectors["digest"][0]
    files = {entry["path"]: entry["content"] for entry in case["files"]}
    baseline = pack_digest(case["manifest"], files)
    changed = dict(case["manifest"], description="a different description")
    assert pack_digest(changed, files) != baseline
