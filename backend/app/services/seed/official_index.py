"""The official seed-repository index and the app-shipped snapshot (plan 80 P2.4).

The public data repository publishes one root ``seed-repo.json`` (the family
contract at ``dev/contracts/seed-repo/schema/seed-repo.schema.json``): the
publisher, the pack list and each pack's **published** digest in wire form
(``sha256:<64 hex>``). Tags are git refs, not index fields.

The app ships a small **snapshot** of that index so the Sources page can offer
the official pack *before* any DB row exists and without a boot fetch. The
snapshot adds the resolved ``repository``, release ``tag`` and ``commit`` to
the index packs; the digest stays in wire form on disk and is normalized to the
bare storage form when it is mapped onto a source/version row.

While the snapshot is ``provisional`` (before the first immutable tag is
published) its digest is the **authoring bundle**, not a release-index digest
— the tile says so and is not installable. The committed snapshot now carries
the first published tag, so it is no longer provisional.

This module is deliberately network-free: it validates the JSON shapes and
writes/reads the snapshot. Discovery (``ls-remote`` + per-tag index fetch) lives
in :mod:`app.services.seed.discovery`; the release/CI writer is
``backend/scripts/sync_official_index.py``.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

INDEX_SCHEMA = 1
SNAPSHOT_CONTRACT = "seed-official-snapshot"
SNAPSHOT_SCHEMA = 1
SNAPSHOT_ENV = "HA_SEED_OFFICIAL_SNAPSHOT"

PACK_ROLES = frozenset({"catalog", "supplement", "overlay"})
LICENSES = frozenset({"Apache-2.0", "CC-BY-4.0", "CC-BY-SA-4.0", "CC0-1.0", "MIT"})

_ID_RE = re.compile(r"^[a-z][a-z0-9-]{2,63}$")
_PACK_PATH_RE = re.compile(r"^packs/[a-z][a-z0-9-]{1,63}/[a-z][a-z0-9-]{1,63}$")
_PUBLISHER_RE = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
_ITEM_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_TAG_RE = re.compile(r"^v\d{4}\.\d{2}\.\d{2}(?:\.\d+)?$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_WIRE_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_BARE_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class SeedIndexError(RuntimeError):
    """A typed index/snapshot refusal (nothing was written)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def normalize_digest(value: object) -> str:
    """Return the bare 64-hex storage form of ``value`` (``sha256:`` stripped)."""
    if not isinstance(value, str):
        raise SeedIndexError("INDEX_INVALID", "digest must be a string")
    bare = value.removeprefix("sha256:")
    if not _BARE_DIGEST_RE.fullmatch(bare):
        raise SeedIndexError("INDEX_INVALID", f"digest {value[:80]!r} is not sha256:<64 hex>")
    return bare


def wire_digest(value: object) -> str:
    """Return the ``sha256:``-prefixed wire form of ``value``."""
    return f"sha256:{normalize_digest(value)}"


def is_release_tag(value: object) -> bool:
    """Whether ``value`` is a ``vYYYY.MM.DD[.N]`` release tag."""
    return isinstance(value, str) and bool(_TAG_RE.fullmatch(value))


def _require(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise SeedIndexError(code, message)


def _expect_object(value: object, code: str, label: str) -> dict[str, Any]:
    _require(isinstance(value, dict), code, f"{label} must be a JSON object")
    return value  # type: ignore[return-value]


def _validate_pack(pack: object, *, index: int, publisher: str | None = None) -> None:
    where = f"packs[{index}]"
    entry = _expect_object(pack, "INDEX_PACK_INVALID", where)
    pack_id = entry.get("id")
    _require(
        isinstance(pack_id, str) and bool(_ID_RE.fullmatch(pack_id)),
        "INDEX_PACK_INVALID",
        f"{where}.id must be a kebab-case pack id",
    )
    path = entry.get("path")
    _require(
        isinstance(path, str) and bool(_PACK_PATH_RE.fullmatch(path)),
        "INDEX_PACK_INVALID",
        f"{where}.path must be packs/<publisher>/<pack>",
    )
    if publisher is not None and isinstance(path, str):
        path_publisher = path.split("/")[1]
        _require(
            path_publisher == publisher,
            "INDEX_PUBLISHER_INVALID",
            f"{where}.path publisher {path_publisher!r} != publisher.id {publisher!r}",
        )
    _require(
        entry.get("manifest") == f"{path}/manifest.json",
        "INDEX_PACK_INVALID",
        f"{where}.manifest must be {path}/manifest.json",
    )
    item_types = entry.get("itemTypes")
    _require(
        isinstance(item_types, list)
        and bool(item_types)
        and all(isinstance(item, str) and _ITEM_TYPE_RE.fullmatch(item) for item in item_types),
        "INDEX_PACK_INVALID",
        f"{where}.itemTypes must be a non-empty array of format names",
    )
    _require(
        entry.get("license") in LICENSES,
        "INDEX_PACK_INVALID",
        f"{where}.license is not in the allowlist",
    )
    _require(
        entry.get("version") is not None
        and isinstance(entry.get("version"), str)
        and bool(_SEMVER_RE.fullmatch(entry["version"])),
        "INDEX_PACK_INVALID",
        f"{where}.version must be semver",
    )
    _require(
        entry.get("role") is None or entry.get("role") in PACK_ROLES,
        "INDEX_PACK_INVALID",
        f"{where}.role must be catalog|supplement|overlay",
    )
    try:
        normalize_digest(entry.get("digest"))
    except SeedIndexError as exc:
        raise SeedIndexError("INDEX_PACK_INVALID", f"{where}.{exc}") from exc


def parse_repo_index(payload: object) -> dict[str, Any]:
    """Validate a root ``seed-repo.json`` object and return it unchanged."""
    index = _expect_object(payload, "INDEX_INVALID", "seed-repo.json")
    _require(
        index.get("schemaVersion") == INDEX_SCHEMA,
        "INDEX_SCHEMA_UNSUPPORTED",
        f"schemaVersion must be {INDEX_SCHEMA}",
    )
    _require(
        index.get("kind") in {"seed-repo", "career-seed-repo"},
        "INDEX_KIND_UNKNOWN",
        "kind must be seed-repo or career-seed-repo",
    )
    publisher = _expect_object(index.get("publisher"), "INDEX_PUBLISHER_INVALID", "publisher")
    publisher_id = publisher.get("id")
    _require(
        isinstance(publisher_id, str) and bool(_PUBLISHER_RE.fullmatch(publisher_id)),
        "INDEX_PUBLISHER_INVALID",
        "publisher.id must be kebab-case",
    )
    _require(
        isinstance(publisher.get("name"), str) and bool(publisher["name"]),
        "INDEX_PUBLISHER_INVALID",
        "publisher.name is required",
    )
    homepage = publisher.get("homepage")
    _require(
        homepage is None or (isinstance(homepage, str) and homepage.startswith("https://")),
        "INDEX_PUBLISHER_INVALID",
        "publisher.homepage must be https",
    )
    packs = index.get("packs")
    _require(
        isinstance(packs, list) and bool(packs) and len(packs) <= 200,
        "INDEX_INVALID",
        "packs must be a non-empty array (max 200)",
    )
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for position, pack in enumerate(packs):
        _validate_pack(pack, index=position, publisher=publisher_id)
        pack_id = pack["id"]
        path = pack["path"]
        _require(pack_id not in seen_ids, "INDEX_DUPLICATE_PACK", f"duplicate pack id {pack_id!r}")
        _require(path not in seen_paths, "INDEX_DUPLICATE_PACK", f"duplicate pack path {path!r}")
        seen_ids.add(pack_id)
        seen_paths.add(path)
    return index


def load_repo_index(path: str | Path) -> dict[str, Any]:
    """Load + validate an index file or a repository root holding one."""
    resolved = Path(path)
    if resolved.is_dir():
        resolved = resolved / "seed-repo.json"
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SeedIndexError("INDEX_MISSING", f"{resolved} does not exist") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise SeedIndexError("INDEX_INVALID", f"{resolved} is not readable JSON: {exc}") from exc
    return parse_repo_index(payload)


def build_snapshot(
    index: dict[str, Any],
    *,
    repository: str,
    tag: str,
    commit: str,
    provisional: bool = False,
) -> dict[str, Any]:
    """Build the deterministic snapshot from a validated index + its git pins."""
    parse_repo_index(index)
    _require(
        isinstance(repository, str) and repository.startswith("https://"),
        "SNAPSHOT_INVALID",
        "repository must be an https URL",
    )
    _require(is_release_tag(tag), "SNAPSHOT_INVALID", "tag must be vYYYY.MM.DD[.N]")
    _require(
        isinstance(commit, str) and bool(_COMMIT_RE.fullmatch(commit)),
        "SNAPSHOT_INVALID",
        "commit must be a 40-hex sha",
    )
    packs = []
    for pack in sorted(index["packs"], key=lambda entry: entry["id"]):
        entry = {
            key: pack[key]
            for key in (
                "id",
                "path",
                "manifest",
                "itemTypes",
                "license",
                "role",
                "version",
                "digest",
            )
            if key in pack
        }
        packs.append(entry)
    snapshot: dict[str, Any] = {
        "contract": SNAPSHOT_CONTRACT,
        "schema": SNAPSHOT_SCHEMA,
        "repository": repository,
        "tag": tag,
        "commit": commit,
        "packs": packs,
    }
    if provisional:
        snapshot["provisional"] = True
    return snapshot


def validate_snapshot(payload: object) -> dict[str, Any]:
    """Validate an app-shipped official snapshot object and return it unchanged."""
    snapshot = _expect_object(payload, "SNAPSHOT_INVALID", "official snapshot")
    _require(
        snapshot.get("contract") == SNAPSHOT_CONTRACT,
        "SNAPSHOT_INVALID",
        f"contract must be {SNAPSHOT_CONTRACT}",
    )
    _require(
        snapshot.get("schema") == SNAPSHOT_SCHEMA,
        "SNAPSHOT_INVALID",
        f"schema must be {SNAPSHOT_SCHEMA}",
    )
    _require(
        isinstance(snapshot.get("repository"), str)
        and snapshot["repository"].startswith("https://"),
        "SNAPSHOT_INVALID",
        "repository must be an https URL",
    )
    _require(is_release_tag(snapshot.get("tag")), "SNAPSHOT_INVALID", "tag must be vYYYY.MM.DD[.N]")
    _require(
        isinstance(snapshot.get("commit"), str) and bool(_COMMIT_RE.fullmatch(snapshot["commit"])),
        "SNAPSHOT_INVALID",
        "commit must be a 40-hex sha",
    )
    _require(
        snapshot.get("provisional") is None or isinstance(snapshot["provisional"], bool),
        "SNAPSHOT_INVALID",
        "provisional must be a boolean when present",
    )
    packs = snapshot.get("packs")
    _require(
        isinstance(packs, list) and bool(packs) and len(packs) <= 200,
        "SNAPSHOT_INVALID",
        "packs must be a non-empty array (max 200)",
    )
    seen_ids: set[str] = set()
    seen_paths: set[str] = set()
    for position, pack in enumerate(packs):
        _validate_pack(pack, index=position)
        pack_id = pack["id"]
        path = pack["path"]
        _require(pack_id not in seen_ids, "SNAPSHOT_INVALID", f"duplicate pack id {pack_id!r}")
        _require(path not in seen_paths, "SNAPSHOT_INVALID", f"duplicate pack path {path!r}")
        seen_ids.add(pack_id)
        seen_paths.add(path)
    return snapshot


def snapshot_path() -> Path:
    """The committed snapshot path (``HA_SEED_OFFICIAL_SNAPSHOT`` overrides)."""
    override = os.environ.get(SNAPSHOT_ENV)
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "data" / "seed_repo" / "official-snapshot.json"


def load_official_snapshot(path: str | Path | None = None) -> dict[str, Any] | None:
    """Load the app-shipped snapshot, or ``None`` when the file is absent.

    A present-but-invalid snapshot is a typed refusal: the tile must not show
    fabricated data. Nothing here fetches.
    """
    resolved = Path(path) if path is not None else snapshot_path()
    try:
        payload = json.loads(resolved.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise SeedIndexError("SNAPSHOT_INVALID", f"{resolved} is not readable JSON: {exc}") from exc
    return validate_snapshot(payload)


def select_pack(
    packs: list[dict[str, Any]],
    *,
    pack_id: str | None = None,
    subpath: str | None = None,
) -> dict[str, Any] | None:
    """Pick the pack a source points at (id, then path, then the catalog)."""
    for pack in packs:
        if pack_id and pack.get("id") == pack_id:
            return pack
    for pack in packs:
        if subpath and pack.get("path") == subpath:
            return pack
    for pack in packs:
        if (pack.get("role") or "catalog") == "catalog":
            return pack
    return packs[0] if packs else None


def snapshot_tile() -> dict[str, Any] | None:
    """The synthetic *available* default tile from the shipped snapshot.

    Returns ``None`` when no snapshot ships (or it is invalid): the Sources
    page then simply has no synthetic tile. No DB row and no boot write are
    created — the snapshot is file data read on request.
    """
    try:
        snapshot = load_official_snapshot()
    except SeedIndexError:
        return None
    if snapshot is None:
        return None
    pack = select_pack(snapshot["packs"])
    if pack is None:
        return None
    provisional = bool(snapshot.get("provisional"))
    return {
        "id": None,
        "tenant_id": None,
        "kind": "default",
        "uri": snapshot["repository"],
        "ref_spec": snapshot["tag"],
        "subpath": pack.get("path"),
        "priority": 0,
        "scope": "system",
        "enabled": False,
        "auth_secret_ref": None,
        "current_version_id": None,
        "last_check_at": None,
        "last_error": None,
        "created_at": None,
        "updated_at": None,
        "synthetic": True,
        "available": True,
        "snapshot": True,
        "provisional": provisional,
        # The snapshot is discovery-only: install-default reads the image's
        # baked bundle, never the snapshot, so this tile must not offer Install
        # (a provisional snapshot would additionally point at the authoring
        # bundle, not a published tag).
        "installable": False,
        "install_endpoint": None,
        "pack_id": pack.get("id"),
        "pack_version": pack.get("version"),
        "digest": normalize_digest(pack.get("digest")),
        "published_digest": wire_digest(pack.get("digest")),
        "pack_role": pack.get("role", "catalog"),
        "commit": snapshot["commit"],
        "tag": snapshot["tag"],
        "notices": [],
        "third_party": [],
        "versions": [],
    }
