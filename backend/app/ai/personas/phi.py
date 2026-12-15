"""Deterministic local PHI/PII detector for authored persona text (plan 87c §4.7).

This module is deliberately **local and deterministic**: no network call, no
provider SDK, no model, no prompt guard. It inspects the authored source text
(field by field) and returns a typed verdict. It never returns the matched
text, a snippet or the raw value — only the field name and category labels, so
a response, audit row or log can explain a block without echoing PHI.

Health's save policy (plan 87c §4.7):

* ``system`` / ``tenant`` authored text with any hit is refused:
  ``422 phi_detected`` and nothing is saved;
* ``user`` authored text with a hit requires ``phi_attestation=true``;
  without it the save is refused with ``422 phi_attestation_required``.

Detector coverage is shape-based (email, phone, MRN/national id, DOB/date near
a birth label, explicit person-name context, high-entropy tokens). It is not
NER and does not claim to be; the user attestation and human review cover the
remaining free-text names.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: Bump when a detector's semantics change (never when only the code is edited
#: cosmetically). Persisted in the typed response and the audit row.
DETECTOR_VERSION = "1"

#: Fields in a persona payload that are authored text and therefore scanned.
TEXT_FIELDS = ("name", "description", "prompt_template", "language_notes", "tags")

CATEGORY_EMAIL = "email"
CATEGORY_PHONE = "phone"
CATEGORY_MRN = "patient_identifier"
CATEGORY_NATIONAL_ID = "national_id"
CATEGORY_DOB = "date_of_birth"
CATEGORY_PERSON_NAME = "person_name"
CATEGORY_HIGH_ENTROPY = "high_entropy_token"

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
# E.164 / common separators. Requires at least 8 digits so a year or a short
# clinical value does not trip it.
_PHONE_RE = re.compile(r"(?<![\w.])\+?\d[\d \t().\-]{6,}\d(?![\w.])")
_MRN_RE = re.compile(
    r"\b(?:mrn|patient\s*(?:id|number|no)|chart\s*(?:#|no|number)|subject\s*id)\b"
    r"[^A-Za-z0-9]{0,12}([0-9][A-Za-z0-9\-]{2,})",
    re.IGNORECASE,
)
_SSN_RE = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_DOB_LABEL_RE = re.compile(
    r"\b(?:dob|date\s*of\s*birth|born|birth\s*date)\b[^0-9]{0,16}"
    r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4})",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_BIRTH_CONTEXT_RE = re.compile(r"\b(?:dob|born|birth\s*date|date\s*of\s*birth)\b", re.IGNORECASE)
_NAME_CONTEXT_RE = re.compile(
    r"\b(?:patient|pt|name)\b[^A-Za-z0-9]{0,8}"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})"
)
_HONORIFIC_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Prof)\.?\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?")
_HIGH_ENTROPY_RE = re.compile(r"\b(?:[A-Za-z0-9+/]{24,}|[a-fA-F0-9]{24,})\b")
_DIGIT_RUN_RE = re.compile(r"\b\d{9,11}\b")


def _luhn(value: str) -> bool:
    digits = [int(ch) for ch in value if ch.isdigit()]
    if len(digits) < 9:
        return False
    checksum = 0
    parity = len(digits) % 2
    for index, digit in enumerate(digits):
        if index % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        checksum += digit
    return checksum % 10 == 0


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def _high_entropy_token(text: str) -> bool:
    for match in _HIGH_ENTROPY_RE.finditer(text):
        token = match.group(0)
        # Hex/base64 blobs are high-entropy by construction; a long ordinary
        # word or underscore identifier is not.
        if _shannon_entropy(token) >= 3.0:
            return True
    return False


def _categories(text: str) -> set[str]:
    found: set[str] = set()
    if not text:
        return found
    if _EMAIL_RE.search(text):
        found.add(CATEGORY_EMAIL)
    if _PHONE_RE.search(text):
        # A bare ISO date has no spaces; the phone shape requires separators or
        # a leading plus, so avoid flagging a date as a phone.
        candidate = _PHONE_RE.search(text)
        if candidate and (
            candidate.group(0).startswith("+")
            or re.search(r"[ ()\-]", candidate.group(0))
        ):
            found.add(CATEGORY_PHONE)
    if _MRN_RE.search(text):
        found.add(CATEGORY_MRN)
    if _SSN_RE.search(text):
        found.add(CATEGORY_NATIONAL_ID)
    if _DOB_LABEL_RE.search(text):
        found.add(CATEGORY_DOB)
    if _BIRTH_CONTEXT_RE.search(text) and _ISO_DATE_RE.search(text):
        found.add(CATEGORY_DOB)
    if _NAME_CONTEXT_RE.search(text) or _HONORIFIC_RE.search(text):
        # Two capitalised tokens after a patient/name label, or an honorific.
        found.add(CATEGORY_PERSON_NAME)
    if _high_entropy_token(text):
        found.add(CATEGORY_HIGH_ENTROPY)
    for match in _DIGIT_RUN_RE.finditer(text):
        if _luhn(match.group(0)):
            found.add(CATEGORY_NATIONAL_ID)
            break
    return found


@dataclass(frozen=True)
class PhiVerdict:
    """Typed PHI/PII verdict — no matched text is ever exposed."""

    blocked: bool
    fields: tuple[dict[str, Any], ...] = ()
    detector_version: str = DETECTOR_VERSION
    content_hash: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "blocked": self.blocked,
            "fields": [dict(item) for item in self.fields],
            "detector_version": self.detector_version,
            "content_hash": self.content_hash,
        }

    @property
    def field_names(self) -> list[str]:
        return [str(item["field"]) for item in self.fields]


def _iter_fields(fields: Mapping[str, Any]) -> Iterable[tuple[str, str]]:
    for name, value in fields.items():
        if value is None:
            continue
        if isinstance(value, str):
            yield str(name), value
        elif isinstance(value, Mapping):
            for child_name, child_value in _iter_fields(value):
                yield f"{name}.{child_name}", child_value
        elif isinstance(value, (list, tuple)):
            for index, child_value in enumerate(value):
                if isinstance(child_value, str):
                    yield f"{name}[{index}]", child_value
                elif isinstance(child_value, Mapping):
                    for child_name, nested in _iter_fields(child_value):
                        yield f"{name}[{index}].{child_name}", nested


def _content_hash(fields: Mapping[str, Any]) -> str:
    canonical = json.dumps(fields, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def scan_fields(fields: Mapping[str, Any]) -> PhiVerdict:
    """Scan an authored-field mapping and return the typed verdict.

    ``fields`` keys are stable field labels (``prompt_template``,
    ``skill_variables.dose`` …); nested mappings/lists are walked so skill
    variables are covered without a second code path.
    """
    result: list[dict[str, Any]] = []
    for name, text in _iter_fields(fields):
        categories = _categories(text)
        if categories:
            result.append({"field": name, "categories": sorted(categories)})
    result.sort(key=lambda item: item["field"])
    return PhiVerdict(
        blocked=bool(result),
        fields=tuple(result),
        content_hash=_content_hash(fields),
    )


def scan_persona_payload(
    *,
    name: str = "",
    description: str = "",
    prompt_template: str = "",
    language_notes: str = "",
    locale_variants: Iterable[Mapping[str, Any]] = (),
    skill_variables: Mapping[str, Any] | None = None,
    tags: Iterable[Mapping[str, Any]] = (),
) -> PhiVerdict:
    """Scan every authored text field a persona save carries (plan 87c §4.7).

    Tag labels/icons are authored text and are scanned after normalization;
    image payloads are bounded/validated separately and cannot be scanned as
    text, so the media-attestation policy in ``PersonaService.check_phi``
    covers their content and metadata (plan 247 §1).
    """
    fields: dict[str, Any] = {
        "name": name,
        "description": description,
        "prompt_template": prompt_template,
        "language_notes": language_notes,
    }
    for variant in locale_variants:
        locale = str(variant.get("locale") or "?")
        fields[f"locales.{locale}.name"] = variant.get("name", "")
        fields[f"locales.{locale}.description"] = variant.get("description", "")
        fields[f"locales.{locale}.language_notes"] = variant.get("language_notes", "")
    for index, tag in enumerate(tags or ()):
        if not isinstance(tag, Mapping):
            continue
        label = tag.get("label")
        if isinstance(label, str) and label:
            fields[f"tags[{index}].label"] = label
        icon = tag.get("icon")
        if isinstance(icon, str) and icon:
            fields[f"tags[{index}].icon"] = icon
    if skill_variables:
        fields["skill_variables"] = skill_variables
    return scan_fields(fields)


def is_phi_free(verdict: PhiVerdict) -> bool:
    return not verdict.blocked


__all__ = [
    "DETECTOR_VERSION",
    "TEXT_FIELDS",
    "PhiVerdict",
    "is_phi_free",
    "scan_fields",
    "scan_persona_payload",
]
