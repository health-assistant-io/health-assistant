"""Validated, ranked device catalog for Health Assistant (schemaVersion 1).

``devices.json`` lists the wearable and home-medical device models the product
points users at, ranked within each category. Each device declares its
connection routes per platform (Health Connect relay, vendor cloud connector,
Gadgetbridge fallback, Apple Health export or HealthKit) and a status per
route. Status lives on the route, never on the device: one model can be
relay-supported on Android and cloud-planned on iOS.

The parser is pure: it validates and freezes a decoded JSON document and raises
:class:`CatalogError` on any structural or referential problem, so a malformed
catalog fails at startup rather than at render time. Adding a route kind,
status, category or availability requires a new ``schemaVersion``.

Route status meaning:

``supported``
    A shipped connector/route path works today (for example the bundled
    Withings cloud connector for its mapped measure categories).
``via_relay``
    Data reaches Health Assistant through the platform relay (Health Connect
    on Android, Apple Health / HealthKit on iOS) written by the vendor's
    companion app; the host already reads that record type from the relay.
``planned``
    The route is designed and listed but not usable yet (a future connector,
    the future iOS app, or unverified companion-app support).
``no_public_api``
    No public patient-facing API exists for the route.

Cloud routes name the integration module they rely on via ``integrationId``;
the id must exist in the caller's ``known_integration_ids`` (shipped or
planned modules). A cloud route with status ``no_public_api`` carries no
``integrationId`` (there is nothing to connect yet). Non-cloud routes never
carry one. Icons are bundled asset keys (slugs), never URLs.

Allowed status per route kind (incoherent pairs are rejected):

``health_connect``
    ``via_relay`` (platform relay from the vendor app) or ``planned``.
``cloud``
    ``supported`` (shipped connector), ``planned`` (future connector) or
    ``no_public_api`` (no public patient-facing API; only on cloud).
``gadgetbridge``
    ``planned`` only: Gadgetbridge model support and its export path are not
    shipped/verified yet, so the route cannot claim a working relay.
``apple_export``
    ``planned`` only: Apple Health export import is not shipped yet.
``healthkit``
    ``planned`` only: the iOS app does not exist yet.

The parser is strict about shape: unexpected keys are rejected at every object
level (top-level, device, route and companion-app entries) so a typo or a
future field fails at startup instead of being silently ignored; adding a
field or enum value requires a new ``schemaVersion``. Aliases must be unique
within a device and the top-level ``updated`` field must be an ISO date
(``YYYY-MM-DD``). A document holds at most 200 devices and each device at most
8 routes (ADR-0089 §6). The bundled ``PLANNED_INTEGRATION_IDS`` names the planned
integration module ids referenced by planned cloud routes so consumers can
pass ``builtin ids | PLANNED_INTEGRATION_IDS`` as ``known_integration_ids``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

SCHEMA_VERSION = 1
CONTRACT = "device-catalog"

CATEGORIES = (
    "wearables",
    "rings_bands",
    "blood_pressure",
    "scales_body",
    "cgm_glucose",
    "oximetry_thermometry",
)
PLATFORMS = ("android", "ios")
ROUTE_KINDS = ("health_connect", "cloud", "gadgetbridge", "apple_export", "healthkit")
ROUTE_STATUSES = ("supported", "via_relay", "planned", "no_public_api")
AVAILABILITIES = ("available", "planned")

ROUTE_STATUSES_BY_KIND: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "health_connect": ("via_relay", "planned"),
        "cloud": ("supported", "planned", "no_public_api"),
        "gadgetbridge": ("planned",),
        "apple_export": ("planned",),
        "healthkit": ("planned",),
    }
)

#: Planned integration module ids referenced by planned cloud routes before
#: the connector ships (planned ids are not bundled manifests yet). Consumers
#: (catalog endpoint, bridge, tests) pass
#: ``builtin manifest ids | PLANNED_INTEGRATION_IDS`` as
#: ``known_integration_ids`` so the shipped catalog validates without
#: pretending the connectors exist.
PLANNED_INTEGRATION_IDS: frozenset[str] = frozenset(
    {"dexcom", "oura", "whoop", "google-health", "omron"}
)

_PLATFORM_ONLY_KINDS = {
    "health_connect": "android",
    "gadgetbridge": "android",
    "apple_export": "ios",
    "healthkit": "ios",
}
_DOCUMENT_KEYS = frozenset({"schemaVersion", "updated", "devices"})
_DEVICE_KEYS = frozenset(
    {
        "id",
        "vendor",
        "model",
        "category",
        "aliases",
        "availability",
        "routes",
        "companionApps",
        "icon",
        "notes",
    }
)
_ROUTE_KEYS = frozenset({"platform", "kind", "status", "integrationId"})
_COMPANION_APP_KEYS = frozenset({"packageId", "storeUrl"})

MAX_DEVICES = 200
MAX_ROUTES = 8
MAX_ID_CHARS = 64
MAX_VENDOR_CHARS = 80
MAX_MODEL_CHARS = 120
MAX_ALIAS_CHARS = 80
MAX_ALIASES = 12
MAX_NOTES_CHARS = 2000
MAX_URL_CHARS = 512
MAX_PACKAGE_ID_CHARS = 255

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ANDROID_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
_IOS_BUNDLE_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_PACKAGE_ID_RE = {
    "android": _ANDROID_PACKAGE_RE,
    "ios": _IOS_BUNDLE_RE,
}


class CatalogError(ValueError):
    """The device catalog document is structurally invalid — fail at startup."""


@dataclass(frozen=True)
class Route:
    platform: str
    kind: str
    status: str
    integration_id: str | None = None


@dataclass(frozen=True)
class CompanionApp:
    platform: str
    package_id: str
    store_url: str


@dataclass(frozen=True)
class Device:
    id: str
    vendor: str
    model: str
    category: str
    availability: str
    routes: tuple[Route, ...]
    aliases: tuple[str, ...] = ()
    companion_apps: Mapping[str, CompanionApp] = field(default_factory=dict)
    icon: str | None = None
    notes: str | None = None

    def route(self, platform: str, kind: str) -> Route | None:
        for route in self.routes:
            if route.platform == platform and route.kind == kind:
                return route
        return None


@dataclass(frozen=True)
class DeviceCatalog:
    devices: Mapping[str, Device]
    order: tuple[str, ...]

    def get(self, device_id: str) -> Device:
        try:
            return self.devices[device_id]
        except KeyError as exc:
            raise CatalogError(f"unknown device {device_id!r}") from exc

    def for_category(self, category: str) -> tuple[Device, ...]:
        if category not in CATEGORIES:
            raise CatalogError(f"unknown category {category!r}")
        return tuple(
            self.devices[device_id]
            for device_id in self.order
            if self.devices[device_id].category == category
        )

    def ids_for_category(self, category: str) -> tuple[str, ...]:
        return tuple(device.id for device in self.for_category(category))


def _reject_unknown_keys(row: Mapping[str, Any], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(str(key) for key in row if key not in allowed)
    if unknown:
        raise CatalogError(f"{where} has unexpected key(s): {', '.join(unknown)}")


def _require_str(row: Mapping[str, Any], key: str, where: str, *, max_chars: int) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where}.{key} must be a non-empty string")
    if len(value) > max_chars:
        raise CatalogError(f"{where}.{key} is longer than {max_chars} characters")
    if value != value.strip():
        raise CatalogError(f"{where}.{key} must not have leading or trailing whitespace")
    return value


def _slug(value: Any, where: str, *, max_chars: int) -> str:
    if not isinstance(value, str) or not value:
        raise CatalogError(f"{where} must be a non-empty slug")
    if len(value) > max_chars:
        raise CatalogError(f"{where} is longer than {max_chars} characters")
    if not _SLUG_RE.match(value):
        raise CatalogError(f"{where} must be a lowercase slug ([a-z0-9-])")
    return value


def _https_url(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where} must be a non-empty string")
    if len(value) > MAX_URL_CHARS:
        raise CatalogError(f"{where} is longer than {MAX_URL_CHARS} characters")
    if any(char.isspace() for char in value):
        raise CatalogError(f"{where} must not contain whitespace")
    parsed = urlsplit(value)
    if parsed.scheme != "https":
        raise CatalogError(f"{where} must use https")
    if (
        not parsed.netloc
        or "@" in parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise CatalogError(f"{where} must not carry userinfo or an empty host")
    if not parsed.hostname:
        raise CatalogError(f"{where} must include a host")
    return value


def _package_id(value: Any, platform: str, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_PACKAGE_ID_CHARS:
        raise CatalogError(f"{where} must be a bounded non-empty package id")
    if not _PACKAGE_ID_RE[platform].match(value):
        raise CatalogError(f"{where} {value!r} is not a valid {platform} package id")
    return value


def _string_list(value: Any, where: str, *, max_items: int, max_chars: int) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise CatalogError(f"{where} must be a list of strings")
    if len(value) > max_items:
        raise CatalogError(f"{where} has more than {max_items} entries")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip() or len(item) > max_chars:
            raise CatalogError(f"{where}[{index}] must be a bounded non-empty string")
        if item != item.strip():
            raise CatalogError(f"{where}[{index}] must not have surrounding whitespace")
        items.append(item)
    if len(set(items)) != len(items):
        raise CatalogError(f"{where} contains duplicate entries")
    return tuple(items)


def _parse_route(raw: Any, where: str, known_integration_ids: frozenset[str]) -> Route:
    if not isinstance(raw, Mapping):
        raise CatalogError(f"{where} must be an object")
    _reject_unknown_keys(raw, _ROUTE_KEYS, where)
    platform = _require_str(raw, "platform", where, max_chars=16)
    if platform not in PLATFORMS:
        raise CatalogError(f"{where}.platform {platform!r} is not in {list(PLATFORMS)}")
    kind = _require_str(raw, "kind", where, max_chars=32)
    if kind not in ROUTE_KINDS:
        raise CatalogError(f"{where}.kind {kind!r} is not in {list(ROUTE_KINDS)}")
    expected_platform = _PLATFORM_ONLY_KINDS.get(kind)
    if expected_platform is not None and platform != expected_platform:
        raise CatalogError(f"{where}.kind {kind!r} is only valid on {expected_platform}")
    status = _require_str(raw, "status", where, max_chars=32)
    if status not in ROUTE_STATUSES:
        raise CatalogError(f"{where}.status {status!r} is not in {list(ROUTE_STATUSES)}")
    allowed_statuses = ROUTE_STATUSES_BY_KIND[kind]
    if status not in allowed_statuses:
        raise CatalogError(
            f"{where}.status {status!r} is not valid for {kind} routes "
            f"(allowed: {list(allowed_statuses)})"
        )
    integration_id = raw.get("integrationId")
    if kind == "cloud":
        if status == "no_public_api":
            if integration_id is not None:
                raise CatalogError(
                    f"{where}.integrationId must be absent for a no_public_api cloud route"
                )
        else:
            if not isinstance(integration_id, str) or not integration_id.strip():
                raise CatalogError(f"{where}.integrationId is required for cloud routes")
            if len(integration_id) > MAX_ID_CHARS or not _SLUG_RE.match(integration_id):
                raise CatalogError(f"{where}.integrationId must be a lowercase slug")
            if integration_id not in known_integration_ids:
                raise CatalogError(
                    f"{where}.integrationId {integration_id!r} is not a known integration id"
                )
    elif integration_id is not None:
        raise CatalogError(f"{where}.integrationId is only valid on cloud routes")
    return Route(platform=platform, kind=kind, status=status, integration_id=integration_id)


def _parse_companion_apps(raw: Any, where: str) -> Mapping[str, CompanionApp]:
    if raw is None:
        return MappingProxyType({})
    if not isinstance(raw, Mapping):
        raise CatalogError(f"{where}.companionApps must be an object keyed by platform")
    apps: dict[str, CompanionApp] = {}
    for platform, app_raw in raw.items():
        if platform not in PLATFORMS:
            raise CatalogError(f"{where}.companionApps has unknown platform {platform!r}")
        app_where = f"{where}.companionApps.{platform}"
        if not isinstance(app_raw, Mapping):
            raise CatalogError(f"{app_where} must be an object")
        _reject_unknown_keys(app_raw, _COMPANION_APP_KEYS, app_where)
        package_id = _package_id(app_raw.get("packageId"), platform, f"{app_where}.packageId")
        store_url = _https_url(app_raw.get("storeUrl"), f"{app_where}.storeUrl")
        apps[platform] = CompanionApp(
            platform=platform,
            package_id=package_id,
            store_url=store_url,
        )
    return MappingProxyType(apps)


def _parse_device(raw: Any, where: str, known_integration_ids: frozenset[str]) -> Device:
    if not isinstance(raw, Mapping):
        raise CatalogError(f"{where} must be an object")
    _reject_unknown_keys(raw, _DEVICE_KEYS, where)
    device_id = _slug(raw.get("id"), f"{where}.id", max_chars=MAX_ID_CHARS)
    vendor = _slug(raw.get("vendor"), f"{where}.vendor", max_chars=MAX_VENDOR_CHARS)
    model = _require_str(raw, "model", where, max_chars=MAX_MODEL_CHARS)
    category = _require_str(raw, "category", where, max_chars=32)
    if category not in CATEGORIES:
        raise CatalogError(f"{where}.category {category!r} is not in {list(CATEGORIES)}")
    availability = _require_str(raw, "availability", where, max_chars=16)
    if availability not in AVAILABILITIES:
        raise CatalogError(
            f"{where}.availability {availability!r} is not in {list(AVAILABILITIES)}"
        )

    routes_raw = raw.get("routes")
    if not isinstance(routes_raw, list) or not routes_raw:
        raise CatalogError(f"{where}.routes must be a non-empty list")
    if len(routes_raw) > MAX_ROUTES:
        raise CatalogError(f"{where}.routes has more than {MAX_ROUTES} entries")
    routes: list[Route] = []
    seen_routes: set[tuple[str, str]] = set()
    for index, route_raw in enumerate(routes_raw):
        route = _parse_route(route_raw, f"{where}.routes[{index}]", known_integration_ids)
        key = (route.platform, route.kind)
        if key in seen_routes:
            raise CatalogError(f"{where}.routes has duplicate {route.platform}/{route.kind} route")
        seen_routes.add(key)
        routes.append(route)

    aliases = _string_list(
        raw.get("aliases"), f"{where}.aliases", max_items=MAX_ALIASES, max_chars=MAX_ALIAS_CHARS
    )
    companion_apps = _parse_companion_apps(raw.get("companionApps"), where)
    icon_raw = raw.get("icon")
    icon = None
    if icon_raw is not None:
        icon = _slug(icon_raw, f"{where}.icon", max_chars=MAX_ID_CHARS)
    notes_raw = raw.get("notes")
    notes = None
    if notes_raw is not None:
        if not isinstance(notes_raw, str) or not notes_raw.strip():
            raise CatalogError(f"{where}.notes must be a non-empty string when present")
        if len(notes_raw) > MAX_NOTES_CHARS:
            raise CatalogError(f"{where}.notes is longer than {MAX_NOTES_CHARS} characters")
        if notes_raw != notes_raw.strip():
            raise CatalogError(f"{where}.notes must not have leading or trailing whitespace")
        notes = notes_raw
    return Device(
        id=device_id,
        vendor=vendor,
        model=model,
        category=category,
        availability=availability,
        routes=tuple(routes),
        aliases=aliases,
        companion_apps=companion_apps,
        icon=icon,
        notes=notes,
    )


def parse_device_catalog(
    document: Mapping[str, Any], *, known_integration_ids: Iterable[str]
) -> DeviceCatalog:
    """Validate and freeze a device catalog document (raises :class:`CatalogError`)."""
    if not isinstance(document, Mapping):
        raise CatalogError("device catalog must be an object")
    _reject_unknown_keys(document, _DOCUMENT_KEYS, "device catalog")
    schema = document.get("schemaVersion")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != SCHEMA_VERSION:
        raise CatalogError(f"unsupported schemaVersion {schema!r}")
    updated = document.get("updated")
    if not isinstance(updated, str) or not _ISO_DATE_RE.match(updated):
        raise CatalogError(f"updated must be an ISO date (YYYY-MM-DD), got {updated!r}")
    try:
        date.fromisoformat(updated)
    except ValueError as exc:
        raise CatalogError(f"updated must be a valid calendar date, got {updated!r}") from exc
    known = frozenset(known_integration_ids)
    raw_devices = document.get("devices")
    if not isinstance(raw_devices, list) or not raw_devices:
        raise CatalogError("devices must be a non-empty list")
    if len(raw_devices) > MAX_DEVICES:
        raise CatalogError(f"devices has more than {MAX_DEVICES} entries")

    devices: dict[str, Device] = {}
    order: list[str] = []
    for index, raw_device in enumerate(raw_devices):
        where = f"devices[{index}]"
        device = _parse_device(raw_device, where, known)
        if device.id in devices:
            raise CatalogError(f"duplicate device id {device.id!r}")
        devices[device.id] = device
        order.append(device.id)
    return DeviceCatalog(devices=MappingProxyType(devices), order=tuple(order))


def catalog_path() -> Path:
    """Default device catalog beside this module."""
    return Path(__file__).with_name("devices.json")


def load_device_catalog(path: str | Path, *, known_integration_ids: Iterable[str]) -> DeviceCatalog:
    """Read and validate a device catalog JSON file (raises :class:`CatalogError`)."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise CatalogError(f"device catalog could not be read: {path}") from exc
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CatalogError(f"device catalog is not valid JSON: {exc}") from exc
    return parse_device_catalog(document, known_integration_ids=known_integration_ids)


__all__ = [
    "AVAILABILITIES",
    "CATEGORIES",
    "CONTRACT",
    "PLANNED_INTEGRATION_IDS",
    "PLATFORMS",
    "ROUTE_KINDS",
    "ROUTE_STATUSES",
    "ROUTE_STATUSES_BY_KIND",
    "SCHEMA_VERSION",
    "CatalogError",
    "CompanionApp",
    "Device",
    "DeviceCatalog",
    "Route",
    "catalog_path",
    "load_device_catalog",
    "parse_device_catalog",
]
