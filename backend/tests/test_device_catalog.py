"""Device catalog parser and bundled content (schemaVersion 1).

The shipped ``devices.json`` must parse with the shipped builtin integration
ids plus the documented planned integration ids, cover all categories, stay at
or above the curated model count, and reject malformed or unsafe input.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from app.extensions.catalog import (
    AVAILABILITIES,
    CATEGORIES,
    PLATFORMS,
    ROUTE_KINDS,
    ROUTE_STATUSES,
    CatalogError,
    catalog_path,
    load_device_catalog,
    parse_device_catalog,
)

BUILTIN_DIR = Path(__file__).resolve().parents[1] / "app" / "extensions" / "builtin"

#: Builtin integration ids come from the bundled manifests; planned ids are
#: documented in RANKING.md and named by planned cloud routes.
PLANNED_INTEGRATION_IDS = frozenset({"dexcom", "oura", "whoop", "google-health", "omron"})

REQUIRED_DEVICE_IDS = frozenset(
    {
        "apple-watch",
        "galaxy-watch",
        "garmin-watch",
        "pixel-watch",
        "fitbit-tracker",
        "huawei-watch",
        "huawei-band",
        "xiaomi-smart-band",
        "amazfit-band",
        "oura-ring",
        "whoop-strap",
        "ultrahuman-ring",
        "polar-watch",
        "withings-scanwatch",
        "withings-bpm-connect",
        "withings-bpm-core",
        "withings-body-plus",
        "withings-body-comp",
        "omron-evolv",
        "omron-m7",
        "dexcom-g6",
        "dexcom-g7",
        "dexcom-one",
        "freestyle-libre-2",
        "freestyle-libre-3",
        "renpho-scale",
        "eufy-scale",
        "tanita-scale",
        "masimo-mightysat",
        "wellue-o2ring",
        "withings-thermo",
        "withings-beamo",
    }
)


def _known_integration_ids() -> frozenset[str]:
    builtin = {
        json.loads(manifest.read_text(encoding="utf-8"))["id"]
        for manifest in sorted(BUILTIN_DIR.glob("*/manifest.json"))
    }
    assert {"withings"} <= builtin
    return frozenset(builtin) | PLANNED_INTEGRATION_IDS


def _device(**overrides: object) -> dict:
    device: dict = {
        "id": "demo-watch",
        "vendor": "acme",
        "model": "Demo Watch",
        "category": "wearables",
        "availability": "available",
        "routes": [{"platform": "android", "kind": "health_connect", "status": "via_relay"}],
    }
    device.update(overrides)
    return device


def _document(*devices: dict) -> dict:
    return {"schemaVersion": 1, "devices": list(devices) or [_device()]}


def _parse(document: dict, known: frozenset[str] = frozenset({"withings"})):
    return parse_device_catalog(document, known_integration_ids=known)


def test_valid_document_parses_and_is_frozen() -> None:
    route = {
        "platform": "android",
        "kind": "cloud",
        "integrationId": "withings",
        "status": "supported",
    }
    catalog = _parse(
        _document(
            _device(
                id="demo-scale",
                aliases=["Demo Scale", "DS-1"],
                routes=[route],
                companionApps={
                    "android": {
                        "packageId": "com.acme.demo",
                        "storeUrl": "https://play.google.com/store/apps/details?id=com.acme.demo",
                    }
                },
                icon="demo-scale",
                notes="Example note.",
            )
        )
    )
    device = catalog.get("demo-scale")
    assert catalog.order == ("demo-scale",)
    assert device.category == "wearables"
    assert device.aliases == ("Demo Scale", "DS-1")
    assert device.routes[0].integration_id == "withings"
    assert device.companion_apps["android"].package_id == "com.acme.demo"
    assert device.icon == "demo-scale"
    with pytest.raises(dataclasses.FrozenInstanceError):
        device.model = "Changed"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        device.routes[0].status = "planned"  # type: ignore[misc]
    with pytest.raises(TypeError):
        catalog.devices["other"] = device  # type: ignore[index]
    with pytest.raises(TypeError):
        device.companion_apps["ios"] = device.companion_apps["android"]  # type: ignore[index]


def test_rejects_duplicate_device_ids() -> None:
    with pytest.raises(CatalogError, match="duplicate device id"):
        _parse(_document(_device(id="same-id"), _device(id="same-id")))


@pytest.mark.parametrize("category", ["watches", "", "wearable"])
def test_rejects_bad_category(category: str) -> None:
    with pytest.raises(CatalogError, match="category"):
        _parse(_document(_device(category=category)))


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("platform", "windows", "platform"),
        ("kind", "bluetooth", "kind"),
        ("status", "beta", "status"),
    ],
)
def test_rejects_bad_route_enums(field: str, value: str, match: str) -> None:
    route = {"platform": "android", "kind": "health_connect", "status": "via_relay"}
    route[field] = value
    with pytest.raises(CatalogError, match=match):
        _parse(_document(_device(routes=[route])))


def test_rejects_bad_availability() -> None:
    with pytest.raises(CatalogError, match="availability"):
        _parse(_document(_device(availability="discontinued")))


def test_vocabularies_match_documented_sets() -> None:
    assert CATEGORIES == (
        "wearables",
        "rings_bands",
        "blood_pressure",
        "scales_body",
        "cgm_glucose",
        "oximetry_thermometry",
    )
    assert PLATFORMS == ("android", "ios")
    assert ROUTE_KINDS == ("health_connect", "cloud", "gadgetbridge", "apple_export", "healthkit")
    assert ROUTE_STATUSES == ("supported", "via_relay", "planned", "no_public_api")
    assert AVAILABILITIES == ("available", "planned")


def test_rejects_platform_kind_mismatch() -> None:
    with pytest.raises(CatalogError, match="only valid on android"):
        _parse(
            _document(
                _device(routes=[{"platform": "ios", "kind": "health_connect", "status": "planned"}])
            )
        )


@pytest.mark.parametrize(
    "store_url",
    [
        "http://play.google.com/store/apps/details?id=com.acme.demo",
        "https://user:pass@play.google.com/store/apps/details?id=com.acme.demo",
        "https://user@play.google.com/store/apps/details?id=com.acme.demo",
        "https:///store/apps/details?id=com.acme.demo",
        "https://play.google.com/" + "a" * 600,
    ],
)
def test_rejects_non_https_userinfo_and_oversized_urls(store_url: str) -> None:
    device = _device(
        companionApps={
            "android": {"packageId": "com.acme.demo", "storeUrl": store_url},
        }
    )
    with pytest.raises(CatalogError, match="storeUrl"):
        _parse(_document(device))


@pytest.mark.parametrize(
    "package_id",
    ["", "nodots", "com..example", "1com.example", "com.exa mple", "com.example."],
)
def test_rejects_malformed_package_id(package_id: str) -> None:
    device = _device(
        companionApps={
            "android": {
                "packageId": package_id,
                "storeUrl": "https://play.google.com/store/apps/details?id=com.acme.demo",
            }
        }
    )
    with pytest.raises(CatalogError, match="package id"):
        _parse(_document(device))


def test_ios_bundle_id_allows_hyphens() -> None:
    catalog = _parse(
        _document(
            _device(
                companionApps={
                    "ios": {
                        "packageId": "com.acme.demo-app",
                        "storeUrl": "https://apps.apple.com/app/id123456789",
                    }
                }
            )
        )
    )
    assert catalog.get("demo-watch").companion_apps["ios"].package_id == "com.acme.demo-app"


def test_rejects_unknown_integration_id_and_missing_cloud_integration() -> None:
    cloud_route = {
        "platform": "android",
        "kind": "cloud",
        "integrationId": "not-known",
        "status": "planned",
    }
    with pytest.raises(CatalogError, match="not a known integration id"):
        _parse(_document(_device(routes=[cloud_route])))
    missing = {"platform": "android", "kind": "cloud", "status": "planned"}
    with pytest.raises(CatalogError, match="integrationId is required"):
        _parse(_document(_device(routes=[missing])))


def test_no_public_api_cloud_route_omits_integration_id() -> None:
    route = {"platform": "android", "kind": "cloud", "status": "no_public_api"}
    catalog = _parse(_document(_device(routes=[route])))
    assert catalog.get("demo-watch").routes[0].integration_id is None
    with pytest.raises(CatalogError, match="integrationId must be absent"):
        _parse(
            _document(
                _device(
                    routes=[
                        {
                            "platform": "android",
                            "kind": "cloud",
                            "status": "no_public_api",
                            "integrationId": "withings",
                        }
                    ]
                )
            )
        )


def test_non_cloud_route_rejects_integration_id() -> None:
    route = {
        "platform": "android",
        "kind": "health_connect",
        "status": "via_relay",
        "integrationId": "withings",
    }
    with pytest.raises(CatalogError, match="only valid on cloud routes"):
        _parse(_document(_device(routes=[route])))


@pytest.mark.parametrize(
    "icon",
    [
        "https://cdn.example.com/icon.png",
        "icons/demo.png",
        "demo.icon",
        "Demo-Icon",
    ],
)
def test_rejects_external_or_non_slug_icon(icon: str) -> None:
    with pytest.raises(CatalogError, match="icon"):
        _parse(_document(_device(icon=icon)))


def test_rejects_empty_routes_and_duplicate_route() -> None:
    with pytest.raises(CatalogError, match="routes"):
        _parse(_document(_device(routes=[])))
    route = {"platform": "android", "kind": "health_connect", "status": "via_relay"}
    with pytest.raises(CatalogError, match="duplicate"):
        _parse(_document(_device(routes=[route, dict(route)])))


def test_rejects_bad_schema_version() -> None:
    with pytest.raises(CatalogError, match="schemaVersion"):
        _parse({"schemaVersion": 2, "devices": []})
    with pytest.raises(CatalogError, match="schemaVersion"):
        _parse({"schemaVersion": True, "devices": [_device()]})


def test_shipped_catalog_parses_and_covers_categories_and_required_models() -> None:
    known = _known_integration_ids()
    assert {"withings", "dexcom"} <= known
    catalog = load_device_catalog(catalog_path(), known_integration_ids=known)
    assert len(catalog.order) >= 28
    assert set(catalog.order) == {device.id for device in catalog.devices.values()}
    assert set(catalog.order) >= REQUIRED_DEVICE_IDS
    for category in CATEGORIES:
        devices = catalog.for_category(category)
        assert len(devices) >= 3, f"category {category!r} has too few entries"
        assert list(catalog.ids_for_category(category)) == [device.id for device in devices]
    for device in catalog.devices.values():
        if device.category == "wearables":
            assert device.routes
        if device.category == "cgm_glucose":
            assert any(route.kind == "cloud" for route in device.routes)


def test_shipped_catalog_flags_uncertain_claims() -> None:
    known = _known_integration_ids()
    catalog = load_device_catalog(catalog_path(), known_integration_ids=known)
    for device_id in (
        "huawei-watch",
        "huawei-band",
        "xiaomi-smart-band",
        "amazfit-band",
        "dexcom-g7",
        "ultrahuman-ring",
        "freestyle-libre-2",
        "freestyle-libre-3",
        "masimo-mightysat",
        "wellue-o2ring",
        "withings-beamo",
    ):
        notes = (catalog.get(device_id).notes or "").lower()
        assert "verify" in notes, f"{device_id} needs a verification note"
