"""Update discovery for a stored git seed source (plan 80 P2.6).

The repository index carries no tags — tags are git refs. A SYSTEM_ADMIN
*Check for updates* runs a guarded ``git ls-remote --tags`` against the
source's stored URL, keeps the ``vYYYY.MM.DD[.N]`` tags at or above the
current pin (bounded to the newest few), and fetches each candidate tag's
``seed-repo.json`` to read its pack version and **published** digest.

This module is the pure comparison/selection half; :mod:`sources_service`
owns the DB/audit orchestration and :mod:`transport` owns the network seam.
Nothing here runs at boot.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MAX_CANDIDATES = 5
"""How many candidate tags one check fetches (the plan's bounded listing)."""

MAX_TAG_LIST = 500
"""How many remote tag lines one check considers before truncating."""

_TAG_RE = re.compile(r"^v(\d{4})\.(\d{2})\.(\d{2})(?:\.(\d+))?$")
_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?(?:-[0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class ReleaseTag:
    """One remote ``vYYYY.MM.DD[.N]`` tag."""

    name: str
    sha: str
    version: str
    key: tuple[int, int, int, int]


def parse_release_tag(name: str, sha: str = "") -> ReleaseTag | None:
    """Parse a release tag name; ``None`` for any other ref."""
    match = _TAG_RE.fullmatch(name)
    if match is None:
        return None
    year, month, day, sequence = match.groups()
    return ReleaseTag(
        name=name,
        sha=sha,
        version=name.removeprefix("v"),
        key=(int(year), int(month), int(day), int(sequence or 0)),
    )


def release_tags(tags) -> list[ReleaseTag]:
    """Filter + parse the transport's raw tag list."""
    parsed = [parsed for raw in tags if (parsed := parse_release_tag(raw.name, raw.sha))]
    return parsed


def version_key(value: object) -> tuple[int, int, int, int] | None:
    """A comparable numeric key for a semver-ish version string (or ``None``)."""
    if not isinstance(value, str):
        return None
    match = _VERSION_RE.fullmatch(value)
    if match is None:
        return None
    parts = [int(part or 0) for part in match.groups()]
    return (parts[0], parts[1], parts[2], parts[3])


def compare_versions(left: object, right: object) -> int | None:
    """Compare two version strings by semver-ish components.

    Returns ``1`` when ``left`` is newer, ``-1`` when older, ``0`` when equal,
    and ``None`` when either side is not numeric (the caller then falls back to
    ``approved_at`` / tag date).
    """
    left_key = version_key(left)
    right_key = version_key(right)
    if left_key is None or right_key is None:
        return None
    if left_key > right_key:
        return 1
    if left_key < right_key:
        return -1
    return 0


def select_candidates(
    tags: list[ReleaseTag],
    *,
    current_ref: str | None,
    limit: int = MAX_CANDIDATES,
) -> list[ReleaseTag]:
    """The newest matching tags at or above the current pin (capped).

    An equal tag is included so a **same-version/different-digest** move is
    visible (the plan's advisory signal). With no current release pin, all
    matching tags are eligible. Newest first.
    """
    current = parse_release_tag(current_ref) if current_ref else None
    eligible = [tag for tag in tags if current is None or tag.key >= current.key]
    eligible.sort(key=lambda tag: tag.key, reverse=True)
    return eligible[: max(1, limit)]


def pack_version_for_tag(
    tag: ReleaseTag,
    index: dict[str, Any],
    *,
    pack_id: str | None = None,
    subpath: str | None = None,
) -> dict[str, Any] | None:
    """The index pack a candidate tag would pin, with both digest forms.

    The selected pack's ``version`` is authoritative when it is present; the
    tag date is only the ordering/ref label.
    """
    from app.services.seed.official_index import normalize_digest, select_pack, wire_digest

    pack = select_pack(index.get("packs") or [], pack_id=pack_id, subpath=subpath)
    if pack is None:
        return None
    return {
        **pack,
        "digest": normalize_digest(pack.get("digest")),
        "published_digest": wire_digest(pack.get("digest")),
    }


def is_behind(
    *,
    baseline_version: object,
    current_version: object,
    baseline_digest: object,
    current_digest: object,
    baseline_tag: str | None = None,
    current_approved_at: object = None,
) -> tuple[bool, str | None]:
    """The *source behind baseline* fact (semver first, timestamp fallback).

    Returns ``(behind, reason)`` where reason is ``newer_version``,
    ``same_version_digest_change`` or ``None``. The same-version/different-digest
    case is the plan's advisory signal even when no newer tag exists.
    """
    if current_version is None:
        return False, None
    comparison = compare_versions(baseline_version, current_version)
    if comparison is not None:
        if comparison > 0:
            return True, "newer_version"
        if comparison == 0 and baseline_digest != current_digest:
            return True, "same_version_digest_change"
        return False, None
    # Non-numeric versions: fall back to the approved timestamp vs the tag date.
    baseline_tag_fact = parse_release_tag(baseline_tag or "")
    if baseline_tag_fact is not None and current_approved_at is not None:
        try:
            approved = current_approved_at
            if isinstance(approved, str):
                from datetime import datetime

                approved = datetime.fromisoformat(approved.replace("Z", "+00:00"))
            if getattr(approved, "year", None) is not None:
                approved_key = (approved.year, approved.month, approved.day, 0)
                if baseline_tag_fact.key > approved_key:
                    return True, "newer_version"
        except Exception:  # pragma: no cover - defensive timestamp shape
            return False, None
    return False, None
