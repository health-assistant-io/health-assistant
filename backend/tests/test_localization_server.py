"""Server-side localization: catalog parity, normalization and rendered chrome."""

from __future__ import annotations

import html as html_lib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.i18n import (
    SHIPPED_LOCALES,
    accept_language_locale,
    normalize_locale,
    placeholders,
    t,
)
from app.services.clinical import visit_summary_renderer
from app.services.clinical.visit_summary_service import CHANGE_ORDER, SECTION_ORDER

ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = ROOT / "backend" / "app" / "core" / "locales"


def _payload() -> dict[str, object]:
    return {
        "since": "2026-01-01",
        "generated_at": "2026-01-02T00:00:00+00:00",
        "narrative_version": "deterministic-v1",
        "section_order": list(SECTION_ORDER),
        "change_order": list(CHANGE_ORDER),
        "changes_since": {
            "observations": [
                {
                    "source_type": "observation",
                    "source_id": "00000000-0000-0000-0000-000000000001",
                    "source_origin": "synced",
                    "date": "2026-11-10",
                    "name": "Ferritin",
                    "value": 62.0,
                    "unit": "ng/mL",
                    "status": "High",
                }
            ],
            "examinations": [
                {
                    "source_type": "examination",
                    "source_id": "00000000-0000-0000-0000-000000000002",
                    "date": "2026-11-09",
                    "category": "Annual review",
                    "doctors": ["Dr. Ada Lovelace"],
                    "notes": "Note",
                }
            ],
            "documents": [
                {
                    "source_type": "document",
                    "source_id": "00000000-0000-0000-0000-000000000003",
                    "date": "2026-11-08",
                    "document_type": "document",
                    "status": "final",
                }
            ],
            "medications": [
                {
                    "source_type": "medication",
                    "source_id": "00000000-0000-0000-0000-000000000004",
                    "date": "2026-11-07",
                    "name": "Metformin",
                    "dose": "500 mg",
                    "status": "active",
                }
            ],
            "allergies": [
                {
                    "source_type": "allergy",
                    "source_id": "00000000-0000-0000-0000-000000000005",
                    "date": "2026-11-06",
                    "name": "Penicillin",
                    "category": "medication",
                    "criticality": "high",
                }
            ],
            "vaccines": [
                {
                    "source_type": "vaccine",
                    "source_id": "00000000-0000-0000-0000-000000000006",
                    "date": "2026-11-05",
                    "name": "Influenza",
                    "status": "completed",
                }
            ],
        },
        "active_conditions": [
            {
                "source_type": "clinical_event",
                "source_id": "00000000-0000-0000-0000-000000000007",
                "date": "2026-11-04",
                "title": "Type 2 diabetes",
                "status": "active",
            }
        ],
        "current_medications": [],
        "allergies": [],
        "vaccines": [],
        "out_of_range_results": [
            {
                "source_type": "observation",
                "source_id": "00000000-0000-0000-0000-000000000008",
                "source_origin": "examination",
                "date": "2026-11-11",
                "name": "Potassium",
                "value": 6.2,
                "unit": "mmol/L",
                "status": "High",
                "reference_range": {"low": 3.5, "high": 5.1, "unit": "mmol/L"},
            }
        ],
        "recent_visits": [],
        "open_questions": [],
        "has_data": True,
    }


def test_shipped_locales_match_frontend_and_settings():
    source = (ROOT / "frontend" / "src" / "lib" / "locales.ts").read_text(encoding="utf-8")
    match = re.search(r"export const SHIPPED_LOCALES = \[(.*?)\]", source, re.S)
    assert match is not None
    frontend_locales = re.findall(r"'([^']+)'", match.group(1))
    assert list(SHIPPED_LOCALES) == frontend_locales

    from app.core.settings_definitions import get_definition

    definition = get_definition("localization.language")
    assert definition is not None
    options = [option.value for option in definition.options or []]
    assert list(SHIPPED_LOCALES) == options


def test_every_catalog_matches_english_keys_and_placeholders():
    en = json.loads((LOCALES_DIR / "en.json").read_text(encoding="utf-8"))
    files = {path.stem for path in LOCALES_DIR.glob("*.json")}
    assert files == set(SHIPPED_LOCALES)
    for locale in SHIPPED_LOCALES:
        catalog = json.loads((LOCALES_DIR / f"{locale}.json").read_text(encoding="utf-8"))
        assert set(catalog) == set(en), locale
        for key, value in catalog.items():
            assert isinstance(value, str) and value.strip(), f"{locale}:{key}"
            assert placeholders(value) == placeholders(en[key]), f"{locale}:{key}"


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("fr-FR", "fr"),
        ("fr", "fr"),
        ("el-GR", "el"),
        ("es-419", "es"),
        ("de-AT", "de"),
        ("en-US", "en"),
        ("zh", "zh-Hans"),
        ("zh-Hans", "zh-Hans"),
        ("zh-Hans-CN", "zh-Hans"),
        ("zh-CN", "zh-Hans"),
        ("zh-Hant", "en"),
        ("zh-Hant-TW", "en"),
        ("pt-BR", "en"),
        ("not a locale!", "en"),
        ("", "en"),
        (None, "en"),
    ],
)
def test_normalize_locale_never_raises_and_clamps(tag, expected):
    assert normalize_locale(tag) == expected


def test_accept_language_falls_back_and_falls_back_to_english_for_missing_keys():
    assert accept_language_locale("zh-CN,zh;q=0.9,en;q=0.8") == "zh-Hans"
    assert accept_language_locale("garbage!!") == "en"
    assert accept_language_locale(None) == "en"
    assert t("do.not.exist", "fr") == "do.not.exist"
    assert t("summary.title", "pt-BR") == "Visit summary"
    assert t("share.error.locked", "de", minutes=15) == (
        "Zu viele falsche Codes. Dieser Link ist für 15 Minuten gesperrt."
    )


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en", "10 December 2026"),
        ("el", "10 Δεκεμβρίου 2026"),
        ("es", "10 de diciembre de 2026"),
        ("de", "10. Dezember 2026"),
        ("fr", "10 décembre 2026"),
        ("hu", "2026. december 10."),
        ("ro", "10 decembrie 2026"),
        ("zh-Hans", "2026年12月10日"),
    ],
)
def test_human_date_localizes_month_and_order(locale, expected):
    assert visit_summary_renderer._human_date("2026-12-10", locale) == expected


@pytest.mark.parametrize("locale", SHIPPED_LOCALES)
def test_each_locale_renders_its_own_chrome(locale):
    payload = _payload()
    html = visit_summary_renderer.render_summary_html(payload, locale=locale)
    assert f'<html lang="{locale}">' in html
    assert t("summary.title", locale) in html
    assert t(
        "summary.changes_since",
        locale,
        since=visit_summary_renderer._human_date("2026-01-01", locale),
    ) in html
    for key in SECTION_ORDER:
        if key != "changes_since":
            assert t(f"section.{key}", locale) in html
    for key in CHANGE_ORDER:
        assert t(f"change.{key}", locale) in html
    assert t("provenance.synced", locale) in html
    assert (
        t(
            "provenance.examination",
            locale,
            date=visit_summary_renderer._human_date("2026-11-11", locale),
        )
        in html
    )
    assert t("empty.current_medications", locale) in html
    assert t("summary.empty.no_records", locale) not in html

    snapshot = visit_summary_renderer.render_share_snapshot(
        payload,
        expires_at="2026-12-10",
        patient_name="Maria Owner",
        locale=locale,
    )
    assert f'<html lang="{locale}">' in snapshot
    assert f"{t('summary.title', locale)} — Maria Owner" in snapshot
    assert (
        t(
            "share.expires",
            locale,
            date=visit_summary_renderer._human_date("2026-12-10", locale),
        )
        in snapshot
    )
    assert t("share.footer", locale) in snapshot


def test_unknown_locale_renders_english_and_default_is_unchanged():
    payload = _payload()
    default_html = visit_summary_renderer.render_summary_html(payload)
    assert default_html == visit_summary_renderer.render_summary_html(payload, locale="en")
    assert "Active conditions" in default_html
    assert "From your synced readings" in default_html
    assert "From an examination on 11 November 2026" in default_html
    assert "None recorded." in default_html
    assert "deterministic projection (no generated narrative)" in default_html

    unknown = visit_summary_renderer.render_summary_html(payload, locale="pt-BR")
    assert '<html lang="en">' in unknown
    assert "Visit summary" in unknown
    assert unknown == default_html


def test_empty_summary_localizes_empty_state():
    payload = {
        "since": "2026-01-01",
        "generated_at": "2026-01-02T00:00:00+00:00",
        "narrative_version": "deterministic-v1",
        "section_order": list(SECTION_ORDER),
        "change_order": list(CHANGE_ORDER),
        "changes_since": {key: [] for key in CHANGE_ORDER},
        "active_conditions": [],
        "current_medications": [],
        "allergies": [],
        "vaccines": [],
        "out_of_range_results": [],
        "recent_visits": [],
        "open_questions": [],
        "has_data": False,
    }
    for locale in SHIPPED_LOCALES:
        html = visit_summary_renderer.render_summary_html(payload, locale=locale)
        assert html_lib.escape(t("summary.empty.no_records", locale)) in html
        assert f'<html lang="{locale}">' in html


def test_share_prompt_page_localizes_locked_error():
    from app.api import public_share

    page = public_share._prompt_page(
        digits=6,
        error=t("share.error.locked", "fr", minutes=15),
        nonce="nonce",
        locale="fr",
    )
    assert '<html lang="fr">' in page
    assert "Saisissez le code à 6 chiffres" in page
    assert "Trop de codes incorrects" in page


def _has_cjk_font() -> bool:
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return False
    result = subprocess.run(
        [fc_list, ":lang=zh", "family"], capture_output=True, text=True, check=False
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def test_zh_hans_pdf_embeds_a_cjk_font(tmp_path):
    """Skip when the test host has no CJK font or no pdffonts binary."""
    pytest.importorskip("weasyprint")
    if not _has_cjk_font():
        pytest.skip("no CJK font installed (fc-list :lang=zh is empty)")
    pdffonts = shutil.which("pdffonts")
    if not pdffonts:
        pytest.skip("pdffonts (poppler-utils) is not installed")

    pdf = visit_summary_renderer.render_summary_pdf(_payload(), locale="zh-Hans")
    assert pdf.startswith(b"%PDF")
    path = tmp_path / "zh-hans.pdf"
    path.write_bytes(pdf)
    fonts = subprocess.run([pdffonts, str(path)], capture_output=True, text=True, check=False)
    assert fonts.returncode == 0, fonts.stderr
    assert re.search(r"(CJK|WenQuanYi|Droid Sans Fallback|Noto)", fonts.stdout), fonts.stdout

    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        text = subprocess.run(
            [pdftotext, str(path), "-"], capture_output=True, text=True, check=False
        )
        if text.returncode == 0:
            assert "就诊摘要" in text.stdout
