"""One HTML renderer and one PDF path for the deterministic visit summary.

Both entry points consume the **same** payload dictionary assembled by
:func:`app.services.clinical.visit_summary_service.build_visit_summary`; the
PDF is WeasyPrint's rendering of :func:`render_summary_html`, so the screen
and the printed artifact cannot diverge.

The artifact never prints an internal id or a document filename: provenance is
date + origin in words, exactly as the preview promises. Source ids stay in
the payload for the app's `RecordDetailSheet` and its tests.

PDF library: `WeasyPrint <https://weasyprint.org/>`_ — BSD-3-Clause. It is
imported lazily so the HTML path works without the PDF runtime.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html
from typing import Any

from app.core.errors import PayloadTooLargeError, RenderTimeoutError
from app.services.clinical.visit_summary_service import (
    CHANGE_ORDER,
    CHANGE_TITLES,
    SECTION_ORDER,
    SECTION_TITLES,
)

MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 10 * 1024 * 1024
PDF_RENDER_TIMEOUT_SECONDS = 15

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
.status { color: #b91c1c; font-weight: bold; }
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _human_date(value: Any) -> str | None:
    if not value:
        return None
    raw = str(value)
    try:
        parsed = dt.date.fromisoformat(raw[:10])
    except ValueError:
        return raw
    return f"{parsed.day} {parsed.strftime('%B %Y')}"


def _deny_url_fetcher(url: str, *args: Any, **kwargs: Any) -> None:
    """Never fetch an external font, stylesheet or image for a PHI artifact."""
    raise ValueError(f"External asset blocked in visit summary: {url}")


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


def _provenance(item: dict[str, Any]) -> str:
    """Date + origin in words — never an id, a filename or a token."""
    date = _human_date(item.get("date"))
    source_type = item.get("source_type")
    if source_type == "observation":
        if item.get("source_origin") == "examination":
            return f"From an examination on {date}" if date else "From an examination"
        return f"From your synced readings · {date}" if date else "From your synced readings"
    if source_type == "examination":
        return f"From an examination on {date}" if date else "From an examination"
    if source_type == "document":
        document_type = item.get("document_type") or "document"
        return f"From a {document_type} added on {date}" if date else f"From a {document_type}"
    if source_type == "medication":
        return f"From your medication record · {date}" if date else "From your medication record"
    if source_type == "allergy":
        return f"From your allergy record · {date}" if date else "From your allergy record"
    if source_type == "vaccine":
        return f"From your vaccine record · {date}" if date else "From your vaccine record"
    if source_type == "clinical_event":
        return f"From your record · {date}" if date else "From your record"
    return f"Updated {date}" if date else ""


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
            details.append(f"outside {range_text}")
    elif source_type == "examination":
        title = str(item.get("category") or "Examination")
        if item.get("doctors"):
            details.append(", ".join(str(name) for name in item["doctors"]))
        if item.get("notes"):
            details.append(str(item["notes"]))
    elif source_type == "document":
        title = str(item.get("document_type") or "Document")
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

    provenance = _provenance(item)
    if provenance:
        details.append(provenance)
    return f'<li><span class="item-title">{_esc(title)}</span> — {_esc(" · ".join(details))}</li>'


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
    since = _esc(_human_date(payload.get("since")) or payload.get("since"))
    generated_at = _esc(_human_date(payload.get("generated_at")) or payload.get("generated_at"))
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
    rendered = "".join(parts)
    if len(rendered.encode("utf-8")) > MAX_HTML_BYTES:
        raise PayloadTooLargeError("Visit summary HTML exceeds the size cap")
    return rendered


def render_summary_pdf(payload: dict[str, Any]) -> bytes:
    """Render the same HTML/PDF artifact with WeasyPrint (BSD-3-Clause)."""
    from weasyprint import HTML

    rendered = HTML(
        string=render_summary_html(payload),
        url_fetcher=_deny_url_fetcher,
    ).write_pdf()
    if len(rendered) > MAX_PDF_BYTES:
        raise PayloadTooLargeError("Visit summary PDF exceeds the size cap")
    return rendered


async def render_summary_pdf_bounded(
    payload: dict[str, Any], *, timeout: float = PDF_RENDER_TIMEOUT_SECONDS
) -> bytes:
    """Render the PDF off the event loop with a hard wall-clock timeout."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(render_summary_pdf, payload), timeout=timeout
        )
    except TimeoutError as exc:
        raise RenderTimeoutError("Visit summary PDF render timed out") from exc


def render_share_snapshot(
    payload: dict[str, Any],
    *,
    expires_at: dt.datetime | dt.date | str,
    patient_name: str | None = None,
    locale: str = "en",
) -> str:
    """The frozen public-page HTML stored on a share link at creation.

    Built once from the same payload that feeds the screen and the PDF, so a
    later record change cannot alter the page (Q1: the link is a snapshot).
    The wrapper adds only the expiry sentence and the fixed footer; every
    record value is escaped by :func:`render_summary_html`.
    """
    summary = render_summary_html(payload)
    title = "Visit summary"
    if patient_name:
        title = f"Visit summary — {patient_name}"
    escaped_title = _esc(title)
    summary = summary.replace("<h1>Visit summary</h1>", f"<h1>{escaped_title}</h1>", 1)
    summary = summary.replace(
        '<html lang="en">', f'<html lang="{_esc(locale)}">', 1
    )
    expiry = _human_date(expires_at) or str(expires_at)
    banner = (
        '<p class="share-expiry">This link expires on '
        f"{_esc(expiry)}. It shows the summary as it was when it was created."
        "</p>"
    )
    footer = (
        '<footer class="share-footer">Shared from Health Assistant. '
        "Not medical advice.</footer>"
    )
    extra_css = (
        ".share-expiry { border: 1px solid #d1d5db; border-radius: 4pt; "
        "padding: 8pt 10pt; margin: 0 0 14pt; font-size: 9.5pt; }"
        ".share-footer { color: #6b7280; font-size: 9pt; margin-top: 20pt; "
        "border-top: 1px solid #d1d5db; padding-top: 8pt; }"
    )
    return summary.replace(
        "</style>", extra_css + "</style>", 1
    ).replace("<body>", "<body>" + banner, 1).replace(
        "</body>", footer + "</body>", 1
    )


__all__ = [
    "MAX_HTML_BYTES",
    "MAX_PDF_BYTES",
    "PDF_RENDER_TIMEOUT_SECONDS",
    "render_share_snapshot",
    "render_summary_html",
    "render_summary_pdf",
    "render_summary_pdf_bounded",
]
