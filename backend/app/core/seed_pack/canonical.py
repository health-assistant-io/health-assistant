"""The family seed-pack digest law (ADR-0078 §2; plan 80 §5.5).

One whole-pack digest over the canonical **full manifest** followed by
``\\0path\\0bytes`` for each item file in manifest order::

    hex = sha256(canonical_json(manifest) ||
                 for each item_file: b"\\0" + path + b"\\0" + bytes)

``canonical_json`` sorts keys recursively, uses compact separators and
emits UTF-8 without ASCII escaping — the same bytes the family core
(``dev/contracts/seed-repo/lib/canonical.mjs``) produces. ``pack_digest``
and ``derive_manifest`` return the **storage** form: bare 64-hex. The
``sha256:`` wire form belongs to the repository index, the baseline lock
and the admin view, never to the column or ``ParsedPack.digest``.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping


def canonical_json(value: object) -> str:
    """Canonical JSON bytes as text (sorted keys, compact, no ASCII escape).

    Python's ``sort_keys`` recurses through nested objects, matching the
    family core's recursive key sort. ``ensure_ascii=False`` keeps UTF-8
    characters raw instead of turning them into ``\\uXXXX`` escapes.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def pack_digest(manifest: Mapping[str, object], files: Mapping[str, str | bytes]) -> str:
    """The whole-pack digest as bare 64-hex.

    The **full** manifest participates (``license``, ``scope``, ``priority``,
    ``version`` included). Item files are consumed in ``manifest.item_files``
    order; a missing file is a programming error (validation runs first), so
    this raises ``KeyError`` rather than silently digesting a shorter input.
    """
    chunks: list[bytes] = [canonical_json(manifest).encode("utf-8")]
    item_files = manifest.get("item_files")
    for entry in item_files if isinstance(item_files, list) else []:
        path = entry["path"]
        raw = files[path]
        chunk = raw.encode("utf-8") if isinstance(raw, str) else raw
        chunks.extend((b"\0", path.encode("utf-8"), b"\0", chunk))
    return hashlib.sha256(b"".join(chunks)).hexdigest()


def derive_manifest(manifest: Mapping[str, object]) -> dict:
    """The default-catalog derivation: exactly ``scope`` and ``priority``.

    Returns a deep copy with ``scope = "system"`` and ``priority = 0``;
    every other field (including an absent ``role``) stays byte-identical.
    Changing anything else is a bug, not a policy choice (ADR-0078 §2).
    """
    derived = copy.deepcopy(dict(manifest))
    derived["scope"] = "system"
    derived["priority"] = 0
    return derived
