"""Docker packaging guards — runtime data paths must ship in the images.

2026-10 outage class: the Dockerfile COPY allowlist omitted ``backend/data``,
so production containers had no static app data — GET /setup/extension-catalog
returned empty race/ethnicity/language options, the anatomy figures were
absent and demo mode's sample PDF was missing. These guards pin the allowlist
so a path the app reads at runtime cannot silently drop out of the image
again. The catalog itself is the image-baked pack below, not a data copy.

The same file pins the image-baked seed bundle: the build fetches the pinned
tag through ``backend/scripts/vendor_seed_bundle.py``, verifies the baseline
lock and bakes the **derived** pack at ``/app/seed_bundle``. A wrong lock
fails the build; boot never fetches.
"""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent

RUNTIME_IMAGE_ALLOWLIST = (
    "docker/Dockerfile",
    "docker/Dockerfile.worker",
)

# Bundled extensions ship inside backend/app (the extension subsystem);
# the bridge SDK satellites under integrations/ are consumer packages the
# backend never imports — they stay out of the runtime image.
RUNTIME_COPY_PATHS = (
    "backend/app",
    "backend/alembic",
    "backend/alembic.ini",
    "backend/scripts",
    "backend/data",
    "contracts",
)

RUNTIME_DATA_FILES = (
    "backend/data/catalogs/languages.json",
    "backend/data/seed_repo/official-snapshot.json",
    "backend/data/anatomy_figures/man-front.webp",
    "backend/data/demo/sample_blood_panel.pdf",
)

# Files the extension registry / data-lifecycle read from /app/contracts at
# runtime. The image build failed production startup while every test passed
# from a checkout (2026-11-07).
RUNTIME_CONTRACT_FILES = (
    "contracts/extension-manifest.schema.json",
    "contracts/docs-tree.schema.json",
    "contracts/extension-charter.json",
    "contracts/data-model.lifecycle.txt",
)


def test_runtime_images_copy_backend_data():
    for dockerfile in RUNTIME_IMAGE_ALLOWLIST:
        content = (REPO_ROOT / dockerfile).read_text()
        runtime_stage = content.split("FROM base AS runtime", 1)[1]
        for path in RUNTIME_COPY_PATHS:
            assert f"COPY {path} " in runtime_stage, (
                f"{dockerfile} must COPY {path} into the runtime stage"
            )


def test_runtime_data_files_exist_in_repo():
    for rel in RUNTIME_DATA_FILES:
        assert (REPO_ROOT / rel).is_file(), f"runtime data file missing: {rel}"


def test_runtime_contract_files_exist_in_repo():
    for rel in RUNTIME_CONTRACT_FILES:
        assert (REPO_ROOT / rel).is_file(), f"runtime contract file missing: {rel}"


def _service_block(text: str, name: str) -> str:
    marker = f"\n  {name}:\n"
    start = text.index(marker)
    rest = text[start + len(marker) :]
    # Stop at the next top-level service (two-space indent + name + colon).
    for line in rest.splitlines():
        if line.startswith("  ") and not line.startswith("    ") and line.rstrip().endswith(":"):
            return rest[: rest.index(line)]
    return rest


def test_worker_services_mount_the_uploads_volume():
    """Local OCR/DICOM processors read the backend's document bytes.

    The worker is a separate container; without the shared uploads volume a
    local deployment cannot materialize a document and every OCR task fails.
    The cloud overlay removes the mount again for stateless object storage.
    """
    for compose in (
        "docker/docker-compose.prod.yml",
        "docker/docker-compose.standalone.yml",
        "docker/docker-compose.dev.yml",
    ):
        text = (REPO_ROOT / compose).read_text()
        worker = _service_block(text, "worker")
        assert "uploads:/app/uploads" in worker, f"{compose}: worker has no uploads volume"


def test_cloud_overlay_removes_the_uploads_volume():
    text = (REPO_ROOT / "docker/docker-compose.cloud.yml").read_text()
    assert "docker-compose.prod.yml" in text
    for service in ("backend", "worker"):
        block = _service_block(text, service)
        assert "volumes: !reset []" in block, (
            f"cloud overlay must reset the {service} uploads volume"
        )


def test_cloud_overlay_requires_profile_and_backend():
    """A cloud deployment cannot boot on empty interpolation defaults."""
    text = (REPO_ROOT / "docker/docker-compose.cloud.yml").read_text()
    for service in ("backend", "worker"):
        block = _service_block(text, service)
        assert "HA_CLOUD_PROFILE: ${HA_CLOUD_PROFILE:?" in block, (
            f"{service} must require HA_CLOUD_PROFILE"
        )
        assert "HA_OBJECT_STORAGE_BACKEND: ${HA_OBJECT_STORAGE_BACKEND:?" in block, (
            f"{service} must require HA_OBJECT_STORAGE_BACKEND"
        )
        assert 'HA_OBJECT_STORAGE_REQUIRED: "true"' in block


def test_backup_sidecar_is_database_only_under_object_storage():
    text = (REPO_ROOT / "docker/docker-compose.prod.yml").read_text()
    backup = _service_block(text, "backup")
    assert "pg_dump" in backup
    assert "HA_OBJECT_STORAGE_BACKEND" in backup, "backup must see the deployed backend"
    assert "tar czf /backups/uploads-" in backup
    assert "skipping the uploads volume" in backup


def test_worker_and_backend_images_install_both_provider_extras():
    for dockerfile in ("docker/Dockerfile", "docker/Dockerfile.worker"):
        text = (REPO_ROOT / dockerfile).read_text()
        assert "--extra object-storage-s3" in text, f"{dockerfile}: missing S3 extra"
        assert "--extra object-storage-azure" in text, f"{dockerfile}: missing Azure extra"


# --- image-baked seed bundle ------------------------------------------------


def test_runtime_images_bake_the_seed_bundle_without_a_boot_fetch():
    for dockerfile in RUNTIME_IMAGE_ALLOWLIST:
        text = (REPO_ROOT / dockerfile).read_text()
        runtime_stage = text.split("FROM base AS runtime", 1)[1]
        assert "COPY --from=seedbundle /seed_bundle" in runtime_stage
        assert "HA_SEED_BUNDLE_DIR=/app/seed_bundle" in runtime_stage
        build_stage = text.split("FROM base AS seedbundle", 1)[1].split("FROM base AS runtime", 1)[
            0
        ]
        assert "vendor_seed_bundle.py --fetch" in build_stage
        assert "SEED_PACK_TARBALL" in build_stage
        assert "seed_bundle.lock.json" in build_stage
        # ``seed_pack.manifest`` imports the coding-system registry (P2.7
        # moved the data to the sibling module); the vendor script imports it
        # while fetching, so the build fails without this COPY.
        assert (
            "COPY backend/app/core/coding_systems.py "
            "/build/backend/app/core/coding_systems.py" in build_stage
        )


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _make_seed_repository(root: Path, *, digest_salt: str = "") -> tuple[Path, str]:
    repo = root / "repo"
    pack = repo / "packs" / "neuronection" / "health-core-catalog"
    (pack / "items").mkdir(parents=True)
    item = json.dumps(
        {
            "metadata": {"version": "1.0.0", "license": "CC-BY-4.0"},
            "items": [
                {
                    "seed_key": "medication:bundle-test",
                    "name": f"Bundle Test{digest_salt}",
                }
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    (pack / "items" / "medications.json").write_bytes(item)
    manifest = {
        "id": "neuronection-health-core-catalog",
        "schema_version": "1.0",
        "version": "1.0.0",
        "license": "CC-BY-4.0",
        "scope": "system",
        "priority": 100,
        "item_files": [
            {
                "path": "items/medications.json",
                "sha256": hashlib.sha256(item).hexdigest(),
            }
        ],
    }
    (pack / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (repo / "seed-repo.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "kind": "seeds",
                "publisher": "neuronection",
                "packs": [
                    {
                        "id": manifest["id"],
                        "path": "packs/neuronection/health-core-catalog",
                        "version": manifest["version"],
                        "license": manifest["license"],
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.email", "seed-test@example.invalid")
    _git(repo, "config", "user.name", "Seed Test")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "fixture pack")
    _git(repo, "tag", "-a", "v2026.12.03.1", "-m", "fixture")
    commit = _git(repo, "rev-parse", "HEAD")
    return repo, commit


def _vendor():
    from scripts import vendor_seed_bundle

    return vendor_seed_bundle


def test_vendor_pin_fetch_verify_and_hermetic_tarball(tmp_path):
    vendor = _vendor()
    repo, commit = _make_seed_repository(tmp_path)
    pack = repo / "packs" / "neuronection" / "health-core-catalog"
    lock_path = tmp_path / "seed_bundle.lock.json"

    lock = vendor.pin_lock(
        pack_dir=pack,
        ref="v2026.12.03.1",
        commit=commit,
        lock_path=lock_path,
    )
    assert lock["pack"]["published_digest"].startswith("sha256:")
    assert lock["pack"]["published_digest"] != lock["pack"]["derived_digest"]
    assert (
        lock["files"][0]["sha256"]
        == hashlib.sha256((pack / "items" / "medications.json").read_bytes()).hexdigest()
    )

    vendor.verify_lock(lock_path, pack)

    dest = tmp_path / "baked"
    result = vendor.fetch_bundle(
        lock_path=lock_path,
        dest=dest,
        cache_dir=tmp_path / "cache",
        repository_override=repo.as_uri(),
    )
    assert result["cache"] == "miss"
    baked = json.loads((dest / "manifest.json").read_text())
    assert baked["scope"] == "system" and baked["priority"] == 0
    assert baked["version"] == "1.0.0"
    assert (dest / "items" / "medications.json").read_bytes() == (
        pack / "items" / "medications.json"
    ).read_bytes()

    # Second run: cache hit, re-verified, still bakes.
    dest2 = tmp_path / "baked2"
    again = vendor.fetch_bundle(lock_path=lock_path, dest=dest2, cache_dir=tmp_path / "cache")
    assert again["cache"] == "hit"

    # A tampered cache is refused on the next hit (never trusted).
    cached = tmp_path / "cache" / vendor._cache_key(lock_path) / "pack"
    tampered = json.loads((cached / "items" / "medications.json").read_text())
    tampered["items"][0]["name"] = "Tampered"
    (cached / "items" / "medications.json").write_text(json.dumps(tampered))
    with pytest.raises(vendor.VendorError) as tampered_error:
        vendor.fetch_bundle(
            lock_path=lock_path, dest=tmp_path / "baked3", cache_dir=tmp_path / "cache"
        )
    assert tampered_error.value.code == "FILE_MISMATCH"

    # Hermetic tarball path: same pack, no network.
    tarball = tmp_path / "pack.tar.gz"
    subprocess.run(
        ["tar", "-czf", str(tarball), "-C", str(repo), "packs"],
        check=True,
        capture_output=True,
    )
    hermetic = vendor.fetch_bundle(
        lock_path=lock_path,
        dest=tmp_path / "baked4",
        tarball=tarball,
        cache_dir=tmp_path / "cache2",
    )
    assert hermetic["cache"] == "miss"


def test_vendor_wrong_lock_fails_verification_and_fetch(tmp_path):
    vendor = _vendor()
    repo, commit = _make_seed_repository(tmp_path / "src")
    pack = repo / "packs" / "neuronection" / "health-core-catalog"
    lock_path = tmp_path / "seed_bundle.lock.json"
    vendor.pin_lock(pack_dir=pack, ref="v2026.12.03.1", commit=commit, lock_path=lock_path)

    lock = json.loads(lock_path.read_text())
    lock["pack"]["derived_digest"] = "sha256:" + "0" * 64
    lock_path.write_text(json.dumps(lock))
    with pytest.raises(vendor.VendorError) as wrong_digest:
        vendor.verify_lock(lock_path, pack)
    assert wrong_digest.value.code == "DIGEST_MISMATCH"

    with pytest.raises(vendor.VendorError) as fetch_fails:
        vendor.fetch_bundle(
            lock_path=lock_path,
            dest=tmp_path / "baked",
            cache_dir=tmp_path / "cache",
            repository_override=repo.as_uri(),
        )
    assert fetch_fails.value.code == "DIGEST_MISMATCH"


def test_vendor_commit_mismatch_fails_closed(tmp_path):
    vendor = _vendor()
    repo, commit = _make_seed_repository(tmp_path / "src")
    pack = repo / "packs" / "neuronection" / "health-core-catalog"
    lock_path = tmp_path / "seed_bundle.lock.json"
    vendor.pin_lock(pack_dir=pack, ref="v2026.12.03.1", commit=commit, lock_path=lock_path)
    lock = json.loads(lock_path.read_text())
    lock["commit"] = "0" * 40
    lock_path.write_text(json.dumps(lock))
    with pytest.raises(vendor.VendorError) as mismatch:
        vendor.fetch_bundle(
            lock_path=lock_path,
            dest=tmp_path / "baked",
            cache_dir=tmp_path / "cache",
            repository_override=repo.as_uri(),
        )
    assert mismatch.value.code == "COMMIT_MISMATCH"


def test_vendor_provisional_lock_is_not_fetchable(tmp_path):
    vendor = _vendor()
    repo, commit = _make_seed_repository(tmp_path / "src")
    pack = repo / "packs" / "neuronection" / "health-core-catalog"
    lock_path = tmp_path / "seed_bundle.lock.json"
    vendor.pin_lock(
        pack_dir=pack,
        ref="v2026.12.03.1",
        commit=commit,
        lock_path=lock_path,
        provisional=True,
    )
    with pytest.raises(vendor.VendorError) as provisional:
        vendor.verify_lock(lock_path)
    assert provisional.value.code == "LOCK_PROVISIONAL"
