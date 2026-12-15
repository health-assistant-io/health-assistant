#!/usr/bin/env python3
"""Vendor the image-baked default seed bundle from a pinned repository tag.

The app commits only ``backend/seed_bundle.lock.json`` (ADR-0078 §1, plan 80
§5.5.1); the pack is **not** in git. This tool is the one writer of that lock
and the one reader the image build uses:

* ``--pin`` writes the lock from a checked-out pack: the **published** digest
  (algorithm over the full manifest) and the **derived** digest
  (``derive_manifest`` = system scope, priority 0), plus every per-file
  ``sha256``. ``--repository/--ref/--commit`` pin provenance.
* ``--fetch --lock … --dest …`` fetches the pinned tag (or a hermetic
  tarball), verifies the commit, both digests and every per-file sha, then
  writes the **derived** manifest and the item bytes to ``--dest`` (the baked
  bundle).
* ``--verify-lock`` is the offline check: the lock is well formed and, when
  a pack directory is supplied, both digests and every file still match.
* A cache keyed by ``sha256(lock file)`` is **re-verified** on every hit — a
  tampered cache never becomes a trusted image.

Exit codes: 0 verified, 1 verification/provenance failure, 2 usage/IO.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.seed_pack.canonical import derive_manifest, pack_digest  # noqa: E402
from app.core.seed_pack.manifest import (  # noqa: E402
    MANIFEST_NAME,
    content_digest,
    load_notice_files,
    load_pack_dir,
    parse_pack,
)

LOCK_CONTRACT = "seed-bundle-lock"
LOCK_SCHEMA = 1
DEFAULT_REPOSITORY = "https://github.com/health-assistant-io/health-assistant-seeds.git"
DEFAULT_PACK_ID = "neuronection-health-core-catalog"
TAG_RE = re.compile(r"^v\d{4}\.\d{2}\.\d{2}(\.\d+)?$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
WIRE_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class VendorError(RuntimeError):
    """A typed refusal (usage or verification)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _wire(hex_digest: str) -> str:
    return f"sha256:{hex_digest}"


def _bare(value: str, *, field: str) -> str:
    match = WIRE_RE.match(value or "")
    if not match:
        if HEX64_RE.match(value or ""):
            return value
        raise VendorError("LOCK_INVALID", f"{field} must be sha256:<64 hex> (or bare)")
    return match.group(1)


def pack_path(pack_id: str) -> str:
    """``packs/<publisher>/<pack>`` from the pack id (publisher ``neuronection``)."""
    prefix = "neuronection-"
    name = pack_id[len(prefix) :] if pack_id.startswith(prefix) else pack_id
    return f"packs/neuronection/{name}"


def _load_pack_dir(pack_dir: Path):
    manifest, files, load_errors = load_pack_dir(pack_dir)
    if load_errors:
        raise VendorError("PACK_INVALID", "; ".join(str(e) for e in load_errors[:5]))
    parsed, errors = parse_pack(manifest, files)
    if errors or parsed is None:
        raise VendorError("PACK_INVALID", "; ".join(str(e) for e in errors[:5]))
    return parsed


def _file_entries(manifest: dict, files: dict[str, bytes]) -> list[dict]:
    entries = []
    for entry in manifest.get("item_files", []):
        path = entry["path"]
        raw = files[path]
        entries.append({"path": path, "sha256": content_digest(raw)})
    return entries


def pin_lock(
    *,
    pack_dir: Path,
    repository: str = DEFAULT_REPOSITORY,
    ref: str,
    commit: str,
    lock_path: Path,
    previous: dict | None = None,
    provisional: bool = False,
) -> dict:
    """Write the lock from a checked-out pack directory (published + derived)."""
    if not TAG_RE.match(ref):
        raise VendorError("REF_INVALID", f"{ref!r} is not vYYYY.MM.DD[.N]")
    if not COMMIT_RE.match(commit):
        raise VendorError("COMMIT_INVALID", f"{commit!r} is not a 40-hex commit")
    if not repository.startswith("https://"):
        raise VendorError("REPOSITORY_INVALID", "the repository must be an https URL")

    parsed = _load_pack_dir(pack_dir)
    manifest = parsed.manifest
    files = {path: (pack_dir / path).read_bytes() for path in parsed.files}
    published = pack_digest(manifest, files)
    derived_manifest = derive_manifest(manifest)
    derived = pack_digest(derived_manifest, files)
    lock = {
        "contract": LOCK_CONTRACT,
        "schema": LOCK_SCHEMA,
        "repository": repository,
        "ref": ref,
        "commit": commit,
        "pack": {
            "id": manifest.get("id"),
            "version": manifest.get("version"),
            "published_digest": _wire(published),
            "derived_digest": _wire(derived),
        },
        "files": _file_entries(manifest, files),
    }
    if previous is not None:
        lock["previous"] = previous
    if provisional:
        lock["provisional"] = True
    _write_lock(lock_path, lock)
    return lock


def _write_lock(path: Path, lock: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lock, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def load_lock(path: Path) -> dict:
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VendorError("LOCK_UNREADABLE", f"{path}: {exc}") from exc
    validate_lock(lock)
    return lock


def validate_lock(lock: dict) -> None:
    """Shape + representation checks; no pack bytes needed (offline)."""
    if lock.get("contract") != LOCK_CONTRACT or lock.get("schema") != LOCK_SCHEMA:
        raise VendorError("LOCK_INVALID", "not a seed-bundle-lock v1")
    if lock.get("provisional"):
        raise VendorError("LOCK_PROVISIONAL", "the lock is provisional (P1 publication pending)")
    if not str(lock.get("repository", "")).startswith("https://"):
        raise VendorError("LOCK_INVALID", "repository must be an https URL")
    ref = lock.get("ref")
    if not isinstance(ref, str) or not TAG_RE.match(ref):
        raise VendorError("LOCK_INVALID", "ref must be vYYYY.MM.DD[.N]")
    if not isinstance(lock.get("commit"), str) or not COMMIT_RE.match(lock["commit"]):
        raise VendorError("LOCK_INVALID", "commit must be a 40-hex sha")
    pack = lock.get("pack")
    if not isinstance(pack, dict) or not pack.get("id") or not pack.get("version"):
        raise VendorError("LOCK_INVALID", "pack id/version are required")
    for field in ("published_digest", "derived_digest"):
        _bare(pack.get(field), field=field)
    files = lock.get("files")
    if not isinstance(files, list) or not files:
        raise VendorError("LOCK_INVALID", "files must be a non-empty list")
    seen: set[str] = set()
    for entry in files:
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str) or path.startswith("/") or ".." in path.split("/"):
            raise VendorError("LOCK_INVALID", f"unsafe file path {path!r}")
        if path in seen:
            raise VendorError("LOCK_INVALID", f"duplicate file path {path!r}")
        seen.add(path)
        if not isinstance(entry.get("sha256"), str) or not HEX64_RE.match(entry["sha256"]):
            raise VendorError("LOCK_INVALID", f"per-file sha for {path!r} must be bare 64-hex")
    previous = lock.get("previous")
    if previous is not None:
        validate_previous(previous)


def validate_previous(previous: dict) -> None:
    if not isinstance(previous, dict):
        raise VendorError("LOCK_INVALID", "previous must be an object")
    _bare(previous.get("published_digest"), field="previous.published_digest")
    _bare(previous.get("derived_digest"), field="previous.derived_digest")
    files = previous.get("files")
    if not isinstance(files, list) or not files:
        raise VendorError("LOCK_INVALID", "previous.files must be a non-empty list")


def verify_pack_against_lock(pack_dir: Path, lock: dict) -> dict:
    """Recompute both digests + every per-file sha against the lock.

    Manifest-pinned notices are verified too: a missing or amended licence
    file fails the fetch/bake path instead of shipping the pack unattributed.
    Notice bytes stay out of ``files``/``pack_digest`` (the digest law covers
    the manifest plus item files only) and ride in the returned ``notices``.
    """
    manifest, files, load_errors = load_pack_dir(pack_dir)
    if load_errors:
        raise VendorError("PACK_INVALID", "; ".join(str(e) for e in load_errors[:5]))
    notices, notice_errors = load_notice_files(pack_dir, manifest)
    if notice_errors:
        raise VendorError("NOTICE_INVALID", "; ".join(str(error) for error in notice_errors[:5]))
    pinned = {entry["path"]: entry["sha256"] for entry in lock["files"]}
    if set(pinned) != set(files):
        raise VendorError("FILE_MISMATCH", "the pack file set differs from the lock")
    for path, raw in files.items():
        if pinned[path] != content_digest(raw):
            raise VendorError("FILE_MISMATCH", f"{path} does not match the lock sha")
    parsed, errors = parse_pack(manifest, files)
    if errors or parsed is None:
        raise VendorError("PACK_INVALID", "; ".join(str(e) for e in errors[:5]))
    published = pack_digest(manifest, files)
    derived_manifest = derive_manifest(manifest)
    derived = pack_digest(derived_manifest, files)
    expected_published = _bare(lock["pack"]["published_digest"], field="published_digest")
    expected_derived = _bare(lock["pack"]["derived_digest"], field="derived_digest")
    if published != expected_published:
        raise VendorError(
            "DIGEST_MISMATCH",
            f"published digest is {published[:12]}…, lock pins {expected_published[:12]}…",
        )
    if derived != expected_derived:
        raise VendorError(
            "DIGEST_MISMATCH",
            f"derived digest is {derived[:12]}…, lock pins {expected_derived[:12]}…",
        )
    return {
        "manifest": manifest,
        "derived_manifest": derived_manifest,
        "files": files,
        "notices": notices,
        "published": published,
        "derived": derived,
    }


def verify_lock(lock_path: Path, pack_dir: Path | None = None) -> dict:
    lock = load_lock(lock_path)
    if pack_dir is not None:
        verify_pack_against_lock(pack_dir, lock)
    return lock


def _run_git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise VendorError("GIT_FAILED", (result.stderr or result.stdout).strip()[:400])
    return result.stdout.strip()


def _checkout_repository(lock: dict, work: Path, repository: str | None = None) -> Path:
    repo = work / "repo"
    _run_git(
        [
            "clone",
            "--quiet",
            "--depth",
            "1",
            "--branch",
            lock["ref"],
            repository or lock["repository"],
            str(repo),
        ],
        work,
    )
    commit = _run_git(["rev-parse", "HEAD"], repo)
    if commit != lock["commit"]:
        raise VendorError(
            "COMMIT_MISMATCH",
            f"tag {lock['ref']} resolves to {commit}, lock pins {lock['commit']}",
        )
    return repo / pack_path(lock["pack"]["id"])


def _safe_extract_tarball(tarball: Path, dest: Path) -> Path:
    """Extract a repo/pack tarball, refusing path escapes; return its root."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    if tarfile.is_tarfile(tarball):
        with tarfile.open(tarball) as archive:
            for member in archive.getmembers():
                target = (dest / member.name).resolve()
                if root not in target.parents and target != root:
                    raise VendorError("ARCHIVE_UNSAFE", f"archive path escapes: {member.name}")
                if member.issym() or member.islnk():
                    raise VendorError("ARCHIVE_UNSAFE", f"archive link refused: {member.name}")
            archive.extractall(dest, filter="data")
    else:
        raise VendorError("ARCHIVE_INVALID", f"{tarball} is not a tar archive")
    children = [path for path in dest.iterdir() if path.is_dir()]
    if len(children) == 1 and (
        (children[0] / "packs").is_dir() or (children[0] / "seed-repo.json").is_file()
    ):
        return children[0]
    return dest


def _locate_pack(root: Path, lock: dict) -> Path:
    direct = root / MANIFEST_NAME
    if direct.is_file():
        return root
    candidate = root / pack_path(lock["pack"]["id"])
    if (candidate / MANIFEST_NAME).is_file():
        return candidate
    raise VendorError("PACK_NOT_FOUND", f"no pack found under {root}")


def _cache_dir(lock_path: Path, cache_dir: Path | None) -> Path:
    if cache_dir is not None:
        return cache_dir
    local = BACKEND / ".cache" / "seed_bundle"
    return local


def _cache_key(lock_path: Path) -> str:
    return hashlib.sha256(lock_path.read_bytes()).hexdigest()


def _write_baked_bundle(dest: Path, verified: dict) -> None:
    """Write the **derived** manifest, raw item bytes and pinned notices.

    The image redistributes the pack's content, so every manifest-pinned
    notice (``NOTICE``, ``THIRD-PARTY-NOTICES``, …) is written verbatim next
    to the items. They are not item files and do not affect either digest.
    """
    dest.mkdir(parents=True, exist_ok=True)
    (dest / MANIFEST_NAME).write_text(
        json.dumps(verified["derived_manifest"], indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    for path, raw in verified["files"].items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    for path, raw in (verified.get("notices") or {}).items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)


def fetch_bundle(
    *,
    lock_path: Path,
    dest: Path,
    tarball: Path | None = None,
    cache_dir: Path | None = None,
    keep_cache: bool = True,
    repository_override: str | None = None,
) -> dict:
    """Fetch (or unpack) the pinned pack, verify it, bake the derived bundle."""
    lock = load_lock(lock_path)
    cache = _cache_dir(lock_path, cache_dir)
    key = _cache_key(lock_path)
    cached_pack = cache / key / "pack"

    if cached_pack.is_dir():
        # A cache hit is re-verified: a tampered cache never becomes an image.
        verified = verify_pack_against_lock(cached_pack, lock)
        _write_baked_bundle(dest, verified)
        return {
            "cache": "hit",
            "published": verified["published"],
            "derived": verified["derived"],
            "files": len(verified["files"]),
        }

    with tempfile.TemporaryDirectory(prefix="seed-bundle-") as tmp:
        work = Path(tmp)
        if tarball is not None:
            root = _safe_extract_tarball(tarball, work / "unpacked")
            pack_dir = _locate_pack(root, lock)
        else:
            pack_dir = _checkout_repository(lock, work, repository_override)
        verified = verify_pack_against_lock(pack_dir, lock)
        if keep_cache:
            cached_pack.parent.mkdir(parents=True, exist_ok=True)
            if cached_pack.exists():
                shutil.rmtree(cached_pack)
            shutil.copytree(pack_dir, cached_pack)
            verified = verify_pack_against_lock(cached_pack, lock)
    _write_baked_bundle(dest, verified)
    return {
        "cache": "miss",
        "published": verified["published"],
        "derived": verified["derived"],
        "files": len(verified["files"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vendor the image-baked seed bundle")
    parser.add_argument("--pin", action="store_true", help="write the lock from --pack-dir")
    parser.add_argument("--fetch", action="store_true", help="fetch/verify and bake the bundle")
    parser.add_argument("--verify-lock", action="store_true", help="offline lock verification")
    parser.add_argument("--pack-dir", type=Path, default=None, help="pack directory (--pin/verify)")
    parser.add_argument("--lock", type=Path, default=BACKEND / "seed_bundle.lock.json")
    parser.add_argument("--dest", type=Path, default=None, help="bake destination")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY)
    parser.add_argument("--ref", default=None)
    parser.add_argument("--commit", default=None)
    parser.add_argument("--previous", type=Path, default=None, help="previous lock block JSON")
    parser.add_argument("--pack-tarball", type=Path, default=None, help="hermetic pack tarball")
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--provisional", action="store_true", help="mark the lock provisional")
    args = parser.parse_args(argv)

    try:
        if args.pin:
            if args.pack_dir is None or args.ref is None or args.commit is None:
                raise VendorError("USAGE", "--pin needs --pack-dir --ref --commit")
            previous = (
                json.loads(args.previous.read_text(encoding="utf-8"))
                if args.previous is not None
                else None
            )
            lock = pin_lock(
                pack_dir=args.pack_dir,
                repository=args.repository,
                ref=args.ref,
                commit=args.commit,
                lock_path=args.lock,
                previous=previous,
                provisional=args.provisional,
            )
            print(
                f"seed bundle: pinned {lock['pack']['id']}@{lock['ref']} "
                f"({lock['pack']['derived_digest'][:19]}…)"
            )
            return 0
        if args.fetch:
            if args.dest is None:
                raise VendorError("USAGE", "--fetch needs --dest")
            result = fetch_bundle(
                lock_path=args.lock,
                dest=args.dest,
                tarball=args.pack_tarball,
                cache_dir=args.cache_dir,
            )
            print(
                f"seed bundle: baked {result['files']} item files to {args.dest} "
                f"(cache {result['cache']}, derived {result['derived'][:12]}…)"
            )
            return 0
        if args.verify_lock:
            verify_lock(args.lock, args.pack_dir)
            print(f"seed bundle: lock OK ({args.lock})")
            return 0
        raise VendorError("USAGE", "choose --pin, --fetch or --verify-lock")
    except VendorError as exc:
        print(f"seed bundle: FAIL — {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"seed bundle: error — {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
