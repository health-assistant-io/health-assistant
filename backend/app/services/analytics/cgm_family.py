"""Pure CGM-family policy shared by analytics queries and catalog responses.

The family is a closed vocabulary over the definition's LOINC code and slug —
never matched on display names, aliases, or other free-text fields. No
database, request, or patient context is involved.
"""

from __future__ import annotations

CGM_REPORT_ID = "cgm"
CGM_FAMILY_CODES = frozenset({"2339-0", "2345-7"})
CGM_FAMILY_SLUGS = frozenset({"glucose", "blood-glucose", "glucose-fasting", "continuous-glucose"})

PRIMARY_CGM_CODES = ("2339-0",)
PRIMARY_CGM_SLUGS = ("glucose", "blood-glucose")
FALLBACK_CGM_CODES = ("2345-7",)
FALLBACK_CGM_SLUGS = ("glucose-fasting",)


def normalize_code(code: object) -> str | None:
    """Return a stripped code string, or ``None`` for missing/non-text input."""
    if not isinstance(code, str):
        return None
    text = code.strip()
    return text or None


def normalize_slug(slug: object) -> str | None:
    """Normalize a slug to lowercase kebab-case, or ``None`` when absent."""
    if not isinstance(slug, str):
        return None
    text = slug.strip().lower().replace("_", "-")
    return text or None


def is_cgm_family(code: object, slug: object) -> bool:
    """Return True when the closed code or normalized slug is CGM-family."""
    return normalize_code(code) in CGM_FAMILY_CODES or normalize_slug(slug) in CGM_FAMILY_SLUGS


def available_reports_for(code: object, slug: object) -> list[str]:
    """Server-computed report identifiers available for a definition."""
    return [CGM_REPORT_ID] if is_cgm_family(code, slug) else []
