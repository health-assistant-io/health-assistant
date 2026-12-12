"""One HTML renderer and one PDF path for the deterministic visit summary.

Both entry points consume the **same** payload dictionary assembled by
:func:`app.services.clinical.visit_summary_service.build_visit_summary`; the
PDF is WeasyPrint's rendering of :func:`render_summary_html`, so the screen
and the printed artifact cannot diverge.

PDF library: `WeasyPrint <https://weasyprint.org/>`_ — BSD-3-Clause. It is
imported lazily so the HTML path works without the PDF runtime.
"""

from __future__ import annotations

import html
from typing import Any

from app.services.clinical.visit_summary_service import (
    CHANGE_ORDER,
    CHANGE_TITLES,
    SECTION_ORDER,
    SECTION_TITLES,
)

_CSS = """
@page { size: A4; margin: 18mm 16mm; }
body { font-family: "DejaVu Sans", Arial, sans-serif; color: #1f2937; font-size: 11pt;
       line-height: 1.45; }
h1 { font-size: 20pt; margin: 0 0 4pt; }
h2 { font-size: 14pt; margin: 18pt 0 6pt; border-bottom: 1px solid #d1d5db;
     padding-bottom: 3pt; }
h3 { font-size: 11pt; margin: 10pt 0 4pt; color: #374151; }
p { margin: 4pt 0; }
.meta { color: #6b7280; font-size: 9pt; margin-bottom: 14pt; }
.empty { color: #6b7280; font-style: italic; }
.empty-state { border: 1px solid #d1d5db; border-radius: 4pt; padding: 12pt;
               margin: 18pt 0; color: #374151; }
ul { margin: 0 0 6pt 16pt; padding: 0; }
li { margin: 0 0 4pt; }
.item-title { font-weight: bold; }
.source { color: #6b7280; font-size: 8pt; margin-left: 4pt; }
.status { color: #b91c1c; font-weight: bold; }
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _source(item: dict[str, Any]) -> str:
    return (
        f' data-source-type="{_esc(item.get("source_type"))}"'
        f' data-source-id="{_esc(item.get("source_id"))}"'
    )


def _source_label(item: dict[str, Any]) -> str:
    return (
        '<span class="source">source: '
        f"{_esc(item.get('source_type'))} {_esc(item.get('source_id'))}</span>"
    )


def _range_text(item: dict[str, Any]) -> str | None:
    reference_range = item.get("reference_range")
    if not isinstance(reference_range, dict):
        return None
    low = reference_range.get("low")
    high = reference_range.get("high")
    if low is None and high is None:
        return reference_range.get("text")
    unit = reference_range.get("unit") or item.get("unit") or ""
    if low is not None and high is not None:
        return f"{low}\u2013{high} {unit}".strip()
    if low is not None:
        return f"≥ {low} {unit}".strip()
    return f"≤ {high} {unit}".strip()


def _item_line(item: dict[str, Any]) -> str:
    source_type = item.get("source_type")
    title: str
    details: list[str] = []

    if source_type == "observation":
        value = item.get("value")
        unit = item.get("unit")
        title = str(item.get("name") or "Observation")
        if value is not None:
            details.append(f"{value} {unit or ''}".strip())
        if item.get("status"):
            details.append(str(item["status"]))
        range_text = _range_text(item)
        if range_text:
            details.append(f"reference range {range_text}")
    elif source_type == "examination":
        title = str(item.get("category") or "Examination")
        if item.get("doctors"):
            details.append("Clinician: " + ", ".join(str(name) for name in item["doctors"]))
        if item.get("notes"):
            details.append(str(item["notes"]))
    elif source_type == "document":
        title = str(item.get("filename") or "Document")
        if item.get("status"):
            details.append(str(item["status"]))
    elif source_type == "medication":
        title = str(item.get("name") or "Medication")
        if item.get("dose"):
            details.append(f"dose {item['dose']}")
        if item.get("frequency"):
            details.append(str(item["frequency"]))
        if item.get("status"):
            details.append(str(item["status"]))
    elif source_type == "allergy":
        title = str(item.get("name") or "Allergy")
        if item.get("category"):
            details.append(str(item["category"]))
        if item.get("criticality"):
            details.append(f"criticality {item['criticality']}")
    elif source_type == "vaccine":
        title = str(item.get("name") or "Vaccine")
        if item.get("dose_number"):
            details.append(f"dose {item['dose_number']}")
        if item.get("status"):
            details.append(str(item["status"]))
    elif source_type == "clinical_event":
        title = str(item.get("title") or "Condition")
        if item.get("status"):
            details.append(str(item["status"]))
    else:
        title = str(item.get("title") or source_type or "Record")

    if item.get("date"):
        details.insert(0, str(item["date"]))
    return (
        f'<li{_source(item)}><span class="item-title">{_esc(title)}</span>'
        f" — {_esc(' · '.join(details))}{_source_label(item)}</li>"
    )


def _section_html(key: str, value: Any, since: str) -> str:
    if key == "changes_since":
        return _changes_html(value, since)
    parts = [f"<section><h2>{_esc(SECTION_TITLES[key])}</h2>"]
    if not value:
        parts.append('<p class="empty">None recorded.</p>')
    else:
        parts.append("<ul>")
        parts.extend(_item_line(item) for item in value)
        parts.append("</ul>")
    parts.append("</section>")
    return "".join(parts)


def _changes_html(changes: dict[str, Any], since: str) -> str:
    parts = [f"<section><h2>Changes since {_esc(since)}</h2>"]
    if not any(changes.get(key) for key in CHANGE_ORDER):
        parts.append('<p class="empty">No changes in this period.</p>')
    for key in CHANGE_ORDER:
        items = changes.get(key) or []
        if not items:
            continue
        parts.append(f"<h3>{_esc(CHANGE_TITLES[key])}</h3><ul>")
        parts.extend(_item_line(item) for item in items)
        parts.append("</ul>")
    parts.append("</section>")
    return "".join(parts)


def render_summary_html(payload: dict[str, Any]) -> str:
    """Render the payload as a self-contained HTML document."""
    since = _esc(payload.get("since"))
    generated_at = _esc(payload.get("generated_at"))
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>Visit summary</title>",
        f"<style>{_CSS}</style></head><body>",
        "<h1>Visit summary</h1>",
        f'<p class="meta">Since {since} · generated {generated_at} · '
        f"deterministic projection (no generated narrative)</p>",
    ]
    if not payload.get("has_data"):
        parts.append(
            '<p class="empty-state">No records were found in this patient\'s '
            "history for the selected period.</p>"
        )
        parts.append("</body></html>")
        return "".join(parts)
    for key in SECTION_ORDER:
        parts.append(_section_html(key, payload.get(key), since))
    parts.append("</body></html>")
    return "".join(parts)


def render_summary_pdf(payload: dict[str, Any]) -> bytes:
    """Render the same HTML/PDF artifact with WeasyPrint (BSD-3-Clause)."""
    from weasyprint import HTML

    return HTML(string=render_summary_html(payload)).write_pdf()


__all__ = ["render_summary_html", "render_summary_pdf"]
