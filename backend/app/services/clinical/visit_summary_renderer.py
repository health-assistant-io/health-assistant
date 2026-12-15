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
import re
from typing import Any

from app.core.errors import PayloadTooLargeError, RenderTimeoutError
from app.core.i18n import normalize_locale, t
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
body { font-family: "DejaVu Sans", "Noto Sans CJK SC", "Noto Sans", Arial, sans-serif;
       color: #1f2937; font-size: 11pt;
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


def _human_date(value: Any, locale: str = "en") -> str | None:
    if not value:
        return None
    raw = str(value)
    try:
        parsed = dt.date.fromisoformat(raw[:10])
    except ValueError:
        return raw
    resolved = normalize_locale(locale)
    month = t(f"date.month.{parsed.month}", resolved)
    return t(
        "date.format",
        resolved,
        day=parsed.day,
        month=month,
        year=parsed.year,
    )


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


def _status_text(value: Any, locale: str) -> str:
    raw = str(value)
    if normalize_locale(locale) == "en":
        return raw
    token = re.sub(r"[^a-z0-9]+", "-", raw.strip().lower()).strip("-")
    if not token:
        return raw
    key = f"status.{token}"
    translated = t(key, locale)
    return raw if translated == key else translated


def _with_date(base: str, date: str | None) -> str:
    return f"{base} · {date}" if date else base


def _provenance(item: dict[str, Any], locale: str = "en") -> str:
    """Date + origin in words — never an id, a filename or a token."""
    date = _human_date(item.get("date"), locale)
    source_type = item.get("source_type")
    if source_type == "observation":
        if item.get("source_origin") == "examination":
            return (
                t("provenance.examination", locale, date=date)
                if date
                else t("provenance.examination_no_date", locale)
            )
        return _with_date(t("provenance.synced", locale), date)
    if source_type == "examination":
        return (
            t("provenance.examination", locale, date=date)
            if date
            else t("provenance.examination_no_date", locale)
        )
    if source_type == "document":
        raw_type = item.get("document_type")
        if not raw_type or raw_type == "document":
            document_type = t("provenance.document_type_default", locale)
        else:
            document_type = str(raw_type)
        if date:
            return t(
                "provenance.document_with_date",
                locale,
                document_type=document_type,
                date=date,
            )
        return t("provenance.document_no_date", locale, document_type=document_type)
    if source_type == "medication":
        return _with_date(t("provenance.medication_record", locale), date)
    if source_type == "allergy":
        return _with_date(t("provenance.allergy_record", locale), date)
    if source_type == "vaccine":
        return _with_date(t("provenance.vaccine_record", locale), date)
    if source_type == "clinical_event":
        return _with_date(t("provenance.record", locale), date)
    return t("provenance.updated", locale, date=date) if date else ""


def _item_line(item: dict[str, Any], locale: str = "en") -> str:
    source_type = item.get("source_type")
    title: str
    details: list[str] = []

    if source_type == "observation":
        value = item.get("value")
        unit = item.get("unit")
        title = str(item.get("name") or t("item.observation", locale))
        if value is not None:
            details.append(f"{value} {unit or ''}".strip())
        if item.get("status"):
            details.append(_status_text(item["status"], locale))
        range_text = _range_text(item)
        if range_text:
            details.append(t("detail.outside", locale, range=range_text))
    elif source_type == "examination":
        title = str(item.get("category") or t("item.examination", locale))
        if item.get("doctors"):
            details.append(", ".join(str(name) for name in item["doctors"]))
        if item.get("notes"):
            details.append(str(item["notes"]))
    elif source_type == "document":
        raw_type = item.get("document_type")
        if raw_type == "document":
            raw_type = None
        title = str(raw_type or t("item.document", locale))
        if item.get("status"):
            details.append(_status_text(item["status"], locale))
    elif source_type == "medication":
        title = str(item.get("name") or t("item.medication", locale))
        if item.get("dose"):
            details.append(t("detail.dose", locale, value=item["dose"]))
        if item.get("frequency"):
            details.append(str(item["frequency"]))
        if item.get("status"):
            details.append(_status_text(item["status"], locale))
    elif source_type == "allergy":
        title = str(item.get("name") or t("item.allergy", locale))
        if item.get("category"):
            details.append(_status_text(item["category"], locale))
        if item.get("criticality"):
            details.append(
                t(
                    "detail.criticality",
                    locale,
                    value=_status_text(item["criticality"], locale),
                )
            )
    elif source_type == "vaccine":
        title = str(item.get("name") or t("item.vaccine", locale))
        if item.get("dose_number"):
            details.append(t("detail.dose", locale, value=item["dose_number"]))
        if item.get("status"):
            details.append(_status_text(item["status"], locale))
    elif source_type == "clinical_event":
        title = str(item.get("title") or t("item.condition", locale))
        if item.get("status"):
            details.append(_status_text(item["status"], locale))
    else:
        title = str(item.get("title") or source_type or t("item.record", locale))

    provenance = _provenance(item, locale)
    if provenance:
        details.append(provenance)
    return f'<li><span class="item-title">{_esc(title)}</span> — {_esc(" · ".join(details))}</li>'


def _section_html(key: str, value: Any, since: str, locale: str) -> str:
    if key == "changes_since":
        return _changes_html(value, since, locale)
    parts = [f"<section><h2>{_esc(t(f'section.{key}', locale))}</h2>"]
    if not value:
        parts.append(f'<p class="empty">{_esc(t(f"empty.{key}", locale))}</p>')
    else:
        parts.append("<ul>")
        parts.extend(_item_line(item, locale) for item in value)
        parts.append("</ul>")
    parts.append("</section>")
    return "".join(parts)


def _changes_html(changes: dict[str, Any], since: str, locale: str) -> str:
    heading = t("summary.changes_since", locale, since=since)
    parts = [f"<section><h2>{_esc(heading)}</h2>"]
    if not any(changes.get(key) for key in CHANGE_ORDER):
        parts.append(f'<p class="empty">{_esc(t("empty.changes", locale))}</p>')
    for key in CHANGE_ORDER:
        items = changes.get(key) or []
        if not items:
            continue
        parts.append(f"<h3>{_esc(t(f'change.{key}', locale))}</h3><ul>")
        parts.extend(_item_line(item, locale) for item in items)
        parts.append("</ul>")
    parts.append("</section>")
    return "".join(parts)


def render_summary_html(payload: dict[str, Any], locale: str = "en") -> str:
    """Render the payload as a self-contained HTML document."""
    loc = normalize_locale(locale)
    since_raw = _human_date(payload.get("since"), loc) or payload.get("since") or ""
    generated_raw = (
        _human_date(payload.get("generated_at"), loc) or payload.get("generated_at") or ""
    )
    title = _esc(t("summary.title", loc))
    meta = _esc(t("summary.meta", loc, since=since_raw, generated_at=generated_raw))
    parts = [
        f'<!doctype html><html lang="{_esc(loc)}"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{title}</title>",
        f"<style>{_CSS}</style></head><body>",
        f"<h1>{title}</h1>",
        f'<p class="meta">{meta}</p>',
    ]
    if not payload.get("has_data"):
        parts.append(
            f'<p class="empty-state">{_esc(t("summary.empty.no_records", loc))}</p>'
        )
        parts.append("</body></html>")
        return "".join(parts)
    for key in SECTION_ORDER:
        parts.append(_section_html(key, payload.get(key), since_raw, loc))
    parts.append("</body></html>")
    rendered = "".join(parts)
    if len(rendered.encode("utf-8")) > MAX_HTML_BYTES:
        raise PayloadTooLargeError("Visit summary HTML exceeds the size cap")
    return rendered


def render_summary_pdf(payload: dict[str, Any], locale: str = "en") -> bytes:
    """Render the same HTML/PDF artifact with WeasyPrint (BSD-3-Clause)."""
    from weasyprint import HTML

    rendered = HTML(
        string=render_summary_html(payload, locale=locale),
        url_fetcher=_deny_url_fetcher,
    ).write_pdf()
    if len(rendered) > MAX_PDF_BYTES:
        raise PayloadTooLargeError("Visit summary PDF exceeds the size cap")
    return rendered


async def render_summary_pdf_bounded(
    payload: dict[str, Any], *, locale: str = "en", timeout: float = PDF_RENDER_TIMEOUT_SECONDS
) -> bytes:
    """Render the PDF off the event loop with a hard wall-clock timeout."""
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(render_summary_pdf, payload, locale), timeout=timeout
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
    loc = normalize_locale(locale)
    summary = render_summary_html(payload, locale=loc)
    base_title = t("summary.title", loc)
    title = base_title
    if patient_name:
        title = f"{base_title} — {patient_name}"
    escaped_title = _esc(title)
    summary = summary.replace(
        f"<h1>{_esc(base_title)}</h1>", f"<h1>{escaped_title}</h1>", 1
    )
    expiry = _human_date(expires_at, loc) or str(expires_at)
    banner = (
        f'<p class="share-expiry">'
        f'{_esc(t("share.expires", loc, date=expiry))}</p>'
    )
    footer = f'<footer class="share-footer">{_esc(t("share.footer", loc))}</footer>'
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
    "CHANGE_TITLES",
    "MAX_HTML_BYTES",
    "MAX_PDF_BYTES",
    "PDF_RENDER_TIMEOUT_SECONDS",
    "SECTION_TITLES",
    "render_share_snapshot",
    "render_summary_html",
    "render_summary_pdf",
    "render_summary_pdf_bounded",
]
