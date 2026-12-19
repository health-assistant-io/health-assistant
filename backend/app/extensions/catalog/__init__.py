"""Validated device catalog (schemaVersion 1) bundled with core."""

from app.extensions.catalog.device_catalog import (
    AVAILABILITIES,
    CATEGORIES,
    CONTRACT,
    PLATFORMS,
    ROUTE_KINDS,
    ROUTE_STATUSES,
    SCHEMA_VERSION,
    CatalogError,
    CompanionApp,
    Device,
    DeviceCatalog,
    Route,
    catalog_path,
    load_device_catalog,
    parse_device_catalog,
)

__all__ = [
    "AVAILABILITIES",
    "CATEGORIES",
    "CONTRACT",
    "PLATFORMS",
    "ROUTE_KINDS",
    "ROUTE_STATUSES",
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
