"""Offline seed-bundle lock verification and the baked notice files (ADR-0078).

Pinned behaviors:

* ``--verify-lock --pack-dir`` verifies a real pack offline: both digests,
  every per-file sha and every manifest-pinned notice; a wrong digest, a
  tampered item file or a missing notice fails closed;
* the bake writes the derived manifest, the item bytes **and** each pinned
  notice byte-identically, and the fetch path refuses a digest mismatch;
* the fixture pack under ``tests/fixtures/seed_bundle`` is the CI offline
  pack (synthetic: manifest + two item files + one notice).
"""

from __future__ import annotations

import json
import shutil
import tarfile
from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "seed_bundle"
PACK = FIXTURES / "pack"
LOCK = FIXTURES / "seed_bundle.lock.json"


def _vendor():
    from scripts import vendor_seed_bundle

    return vendor_seed_bundle


def _copy_pack(tmp_path: Path) -> Path:
    target = tmp_path / "pack"
    shutil.copytree(PACK, target)
    return target


def _tarball(tmp_path: Path) -> Path:
    tarball = tmp_path / "pack.tar.gz"
    with tarfile.open(tarball, "w:gz") as archive:
        for path in sorted(PACK.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=str(path.relative_to(PACK)))
    return tarball


def test_verify_lock_verifies_the_fixture_pack_offline():
    vendor = _vendor()
    lock = vendor.verify_lock(LOCK, PACK)
    assert lock["pack"]["published_digest"].startswith("sha256:")
    assert "NOTICE" not in {entry["path"] for entry in lock["files"]}, (
        "notices never enter the digest file set"
    )


def test_verify_lock_fails_on_a_tampered_item_file(tmp_path):
    vendor = _vendor()
    pack = _copy_pack(tmp_path)
    (pack / "items" / "medications.json").write_text(
        '{"metadata":{"version":"1.0.0"},"items":[]}\n', encoding="utf-8"
    )
    with pytest.raises(vendor.VendorError) as excinfo:
        vendor.verify_lock(LOCK, pack)
    assert excinfo.value.code == "FILE_MISMATCH"


def test_verify_lock_fails_on_a_tampered_digest(tmp_path):
    vendor = _vendor()
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    lock["pack"]["derived_digest"] = "sha256:" + "0" * 64
    tampered_lock = tmp_path / "seed_bundle.lock.json"
    tampered_lock.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(vendor.VendorError) as excinfo:
        vendor.verify_lock(tampered_lock, PACK)
    assert excinfo.value.code == "DIGEST_MISMATCH"


def test_verify_lock_fails_on_a_missing_notice(tmp_path):
    vendor = _vendor()
    pack = _copy_pack(tmp_path)
    (pack / "NOTICE").unlink()
    with pytest.raises(vendor.VendorError) as excinfo:
        vendor.verify_lock(LOCK, pack)
    assert "NOTICES_INVALID" in str(excinfo.value)


def test_verify_lock_fails_on_a_tampered_notice(tmp_path):
    vendor = _vendor()
    pack = _copy_pack(tmp_path)
    (pack / "NOTICE").write_text("changed notice\n", encoding="utf-8")
    with pytest.raises(vendor.VendorError) as excinfo:
        vendor.verify_lock(LOCK, pack)
    assert "NOTICES_INVALID" in str(excinfo.value)


def test_fetch_bakes_manifest_items_and_every_pinned_notice(tmp_path):
    vendor = _vendor()
    dest = tmp_path / "baked"
    result = vendor.fetch_bundle(
        lock_path=LOCK,
        dest=dest,
        tarball=_tarball(tmp_path),
        cache_dir=tmp_path / "cache",
    )
    assert result["cache"] == "miss"

    manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["scope"] == "system" and manifest["priority"] == 0, (
        "the bake writes the derived manifest"
    )
    assert manifest["id"] == "neuronection-seed-bundle-fixture"

    pinned = {entry["path"] for entry in manifest["item_files"]}
    assert pinned == {"items/medications.json", "items/allergies.json"}
    for path in pinned:
        assert (dest / path).read_bytes() == (PACK / path).read_bytes()

    for entry in manifest["notices"]:
        assert (dest / entry["path"]).read_bytes() == (PACK / entry["path"]).read_bytes(), (
            "every pinned notice is baked byte-identically"
        )


def test_fetch_from_the_cache_still_carries_the_notices(tmp_path):
    vendor = _vendor()
    tarball = _tarball(tmp_path)
    cache = tmp_path / "cache"
    vendor.fetch_bundle(lock_path=LOCK, dest=tmp_path / "baked", tarball=tarball, cache_dir=cache)
    second = tmp_path / "baked2"
    result = vendor.fetch_bundle(lock_path=LOCK, dest=second, tarball=tarball, cache_dir=cache)
    assert result["cache"] == "hit"
    assert (second / "NOTICE").read_bytes() == (PACK / "NOTICE").read_bytes()


def test_fetch_refuses_a_digest_mismatch_on_the_build_path(tmp_path):
    vendor = _vendor()
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    lock["pack"]["published_digest"] = "sha256:" + "1" * 64
    tampered_lock = tmp_path / "seed_bundle.lock.json"
    tampered_lock.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(vendor.VendorError) as excinfo:
        vendor.fetch_bundle(
            lock_path=tampered_lock,
            dest=tmp_path / "baked",
            tarball=_tarball(tmp_path),
            cache_dir=tmp_path / "cache",
        )
    assert excinfo.value.code == "DIGEST_MISMATCH"
