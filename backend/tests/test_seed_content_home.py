"""The one catalog authoring home (plan 80 P2.3).

Pins the resolver precedence every reader shares:

1. ``HA_SEEDS_DIR`` — a pack directory or a legacy loose ``*.json`` tree;
2. ``HA_SEED_BUNDLE_DIR`` when it holds a manifest;
3. a dev-only sibling checkout of the seeds repository;
4. a typed, actionable error naming both settings.

Also pins that an explicit ``HA_SEEDS_DIR`` is development-only and that pack
homes load through the same validator as loose trees.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.seed_pack.bundled import (
    SeedContentHomeError,
    load_bundled_pack,
    seed_content_home,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PACK = FIXTURES / "seed_bundle" / "pack"
CATALOG = FIXTURES / "seed_catalog"


def _clear_homes(monkeypatch) -> None:
    """Clear both catalog-home environment variables."""
    monkeypatch.delenv("HA_SEEDS_DIR", raising=False)
    monkeypatch.delenv("HA_SEED_BUNDLE_DIR", raising=False)


def _make_pack(root: Path) -> Path:
    pack = root / "pack"
    (pack / "items").mkdir(parents=True)
    (pack / "manifest.json").write_text(
        json.dumps(
            {
                "id": "fixture-pack",
                "schema_version": "1.0",
                "version": "1.0.0",
                "license": "MIT",
                "scope": "system",
                "priority": 0,
                "item_files": [],
            }
        ),
        encoding="utf-8",
    )
    return pack


def _make_loose(root: Path) -> Path:
    loose = root / "loose"
    loose.mkdir(parents=True)
    (loose / "medications.json").write_text(
        '{"metadata": {"version": "1.0.0"}, "items": []}', encoding="utf-8"
    )
    return loose


def test_explicit_pack_dir_wins(monkeypatch, tmp_path):
    pack = _make_pack(tmp_path)
    monkeypatch.setenv("HA_SEEDS_DIR", str(pack))
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(PACK))
    home = seed_content_home()
    assert (home.kind, home.source, home.path) == ("pack", "HA_SEEDS_DIR", pack.resolve())


def test_explicit_loose_dir_is_accepted(monkeypatch, tmp_path):
    loose = _make_loose(tmp_path)
    monkeypatch.setenv("HA_SEEDS_DIR", str(loose))
    home = seed_content_home()
    assert (home.kind, home.path) == ("loose", loose.resolve())


def test_invalid_explicit_dir_is_a_typed_error(monkeypatch, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("HA_SEEDS_DIR", str(empty))
    with pytest.raises(SeedContentHomeError, match="HA_SEEDS_DIR"):
        seed_content_home()


def test_explicit_home_is_refused_in_production(monkeypatch, tmp_path):
    pack = _make_pack(tmp_path)
    monkeypatch.setenv("HA_SEEDS_DIR", str(pack))
    monkeypatch.setenv("HA_APP_ENV", "production")
    with pytest.raises(SeedContentHomeError, match="development-only"):
        seed_content_home()


def test_bundle_dir_is_second_precedence(monkeypatch):
    _clear_homes(monkeypatch)
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(PACK))
    home = seed_content_home(allow_sibling=False)
    assert (home.kind, home.source) == ("pack", "HA_SEED_BUNDLE_DIR")


def test_bundle_without_a_manifest_is_skipped(monkeypatch, tmp_path):
    _clear_homes(monkeypatch)
    not_a_pack = tmp_path / "bundle"
    not_a_pack.mkdir()
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(not_a_pack))
    with pytest.raises(SeedContentHomeError, match="HA_SEEDS_DIR"):
        seed_content_home(allow_sibling=False)


def test_sibling_checkout_is_third_precedence(monkeypatch, tmp_path):
    _clear_homes(monkeypatch)
    sibling = _make_pack(tmp_path)
    monkeypatch.setattr(
        "app.core.seed_pack.bundled._sibling_candidates", lambda repo_root=None: [sibling]
    )
    home = seed_content_home()
    assert (home.kind, home.source) == ("pack", "sibling checkout")


def test_bundle_wins_over_the_sibling(monkeypatch, tmp_path):
    _clear_homes(monkeypatch)
    sibling = _make_pack(tmp_path / "sibling")
    monkeypatch.setattr(
        "app.core.seed_pack.bundled._sibling_candidates", lambda repo_root=None: [sibling]
    )
    monkeypatch.setenv("HA_SEED_BUNDLE_DIR", str(PACK))
    home = seed_content_home()
    assert home.source == "HA_SEED_BUNDLE_DIR"


def test_no_home_names_both_settings(monkeypatch):
    _clear_homes(monkeypatch)
    with pytest.raises(SeedContentHomeError) as excinfo:
        seed_content_home(allow_sibling=False)
    message = str(excinfo.value)
    assert "HA_SEEDS_DIR" in message
    assert "HA_SEED_BUNDLE_DIR" in message


def test_pack_home_loads_through_the_validator():
    parsed = load_bundled_pack(PACK)
    assert parsed.stage_items("medications")
    assert {item["seed_key"] for item in parsed.stage_items("medications")} == {
        "medication:fixture-a",
        "medication:fixture-b",
    }


def test_loose_fixture_is_the_test_home():
    """The conftest pins HA_SEEDS_DIR at the frozen catalog fixture."""
    home = seed_content_home()
    assert home.kind == "loose"
    assert home.path == CATALOG.resolve()


@pytest.mark.asyncio
async def test_seed_catalog_from_a_pack_fixture_home_writes_rows():
    """Demo/CLI seeding consumes the resolved home, not a module-owned path.

    The tiny pack fixture carries only medications + allergies; those stages
    write their rows and every other stage is an empty no-op.
    """
    from app.core.database import AsyncSessionLocal
    from app.services.seed.service import SeedService

    async with AsyncSessionLocal() as session:
        stats = await SeedService(seeds_dir=PACK).seed_catalog(session, include_figures=False)
        await session.rollback()

    medications = stats["medications"]
    assert medications["errors"] == 0, medications
    assert medications["added"] + medications["unchanged"] >= 2, medications


def test_sample_pdf_moved_to_the_demo_asset_dir():
    demo_pdf = Path(__file__).resolve().parents[1] / "data" / "demo" / "sample_blood_panel.pdf"
    assert demo_pdf.is_file()
    assert not (Path(__file__).resolve().parents[1] / "data" / "seeds").exists()
