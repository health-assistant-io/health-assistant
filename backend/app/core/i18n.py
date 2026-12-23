"""Small server-side catalog for the eight shipped locales.

The catalog is JSON under :mod:`app.core.locales` with one file per locale,
keyed by the canonical locale tag (``zh-Hans`` included).  ``en`` is the source
of truth; every other locale must carry exactly the same keys and the same
``{placeholder}`` set.  Unknown locales and unknown keys fall back to English
and then to the key itself — this module never raises on user input.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

SHIPPED_LOCALES: tuple[str, ...] = ("en", "el", "es", "de", "fr", "hu", "ro", "zh-Hans")

_LOCALES_DIR = Path(__file__).with_name("locales")
_LOCALE_TAG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@lru_cache(maxsize=len(SHIPPED_LOCALES))
def _load_catalog(locale: str) -> dict[str, Any]:
    path = _LOCALES_DIR / f"{locale}.json"
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Locale catalog {path} is not a JSON object")
    return data


def catalog(locale: str) -> dict[str, Any]:
    """Return the loaded catalog for one canonical locale."""
    return _load_catalog(normalize_locale(locale))


def normalize_locale(tag: str | None) -> str:
    """Clamp a BCP-47 tag onto :data:`SHIPPED_LOCALES`; never raises.

    ``fr-FR`` → ``fr``, ``el-GR`` → ``el``, ``zh`` / ``zh-Hans*`` / ``zh-CN`` →
    ``zh-Hans``, ``zh-Hant*`` → ``en`` and anything unknown → ``en``.
    """
    if not isinstance(tag, str):
        return "en"
    raw = tag.strip()
    if not raw:
        return "en"
    # Tolerate a whole Accept-Language value rather than only one tag.
    raw = raw.split(",", 1)[0].split(";", 1)[0].strip().replace("_", "-")
    if not raw or not _LOCALE_TAG_RE.match(raw):
        return "en"
    parts = raw.split("-")
    language = parts[0].lower()
    subtags = [part.lower() for part in parts[1:]]
    if language == "zh":
        if not subtags:
            return "zh-Hans"
        if subtags[0].startswith("hans") or subtags[0] == "cn":
            return "zh-Hans"
        return "en"
    for candidate in SHIPPED_LOCALES:
        if candidate == language:
            return candidate
    return "en"


def accept_language_locale(value: str | None) -> str:
    """Clamp the first tag of an ``Accept-Language`` header; never raises."""
    if not isinstance(value, str):
        return "en"
    tag = value.split(",", 1)[0].split(";", 1)[0].strip()
    if not tag or not _LOCALE_TAG_RE.match(tag):
        return "en"
    return normalize_locale(tag)


def t(key: str, locale: str | None, **params: Any) -> str:
    """Look up ``key`` for ``locale``, falling back to English then the key."""
    resolved = normalize_locale(locale)
    template = _load_catalog(resolved).get(key)
    if not isinstance(template, str) or not template:
        template = _load_catalog("en").get(key)
    if not isinstance(template, str) or not template:
        return key
    if not params:
        return template
    try:
        return template.format(**params)
    except (KeyError, IndexError, ValueError):
        return template


def placeholders(value: str) -> set[str]:
    """The placeholder names used by one catalog string."""
    return set(_PLACEHOLDER_RE.findall(value))


__all__ = [
    "SHIPPED_LOCALES",
    "accept_language_locale",
    "catalog",
    "normalize_locale",
    "placeholders",
    "t",
]
