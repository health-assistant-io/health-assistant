"""Frozen inventory of the bridge's served API surface.

``BRIDGE_ROUTES`` is the declarative descriptor table behind the derived
``_ROUTES`` dispatch list, feature flags, read permissions, feature vocabulary
and surface flags. These tests pin the exact ``(METHOD, pattern)`` set —
adding or removing a route without updating the frozen list fails CI — prove
the metadata maps derive from the descriptors with no dropped entries, and
verify every entry resolves to a handler with the uniform route-handler
signature ``(integration, request, **named-groups)``.
"""

from inspect import signature

import pytest

from app.core.authz.permissions import Permission
from app.extensions.builtin.health_assistant_bridge.provider import (
    _ROUTE_FEATURE_FLAGS,
    _ROUTES,
    BRIDGE_FEATURES,
    BRIDGE_ROUTES,
    BRIDGE_SURFACE_FLAGS,
    PATIENT_SCOPED_READ_PERMISSIONS,
    BridgeRoute,
    HealthAssistantBridgeProvider,
    _validate_bridge_routes,
)

FROZEN_ROUTES: set[tuple[str, str]] = {
    ("DELETE", "^ai/sessions/(?P<session_id>[^/]+)$"),
    ("DELETE", "^allergies/(?P<allergy_id>[^/]+)$"),
    ("DELETE", "^clinical-events/(?P<event_id>[^/]+)$"),
    ("DELETE", "^doctors/(?P<doctor_id>[^/]+)$"),
    ("DELETE", "^documents/(?P<doc_id>[^/]+)$"),
    ("DELETE", "^examinations/(?P<exam_id>[^/]+)$"),
    ("DELETE", "^grants/(?P<grant_id>[^/]+)$"),
    ("DELETE", "^medications/(?P<medication_id>[^/]+)$"),
    ("DELETE", "^notifications/register-device/(?P<device_id>[^/]+)$"),
    ("DELETE", "^notifications/triggers/(?P<trigger_id>[^/]+)$"),
    ("DELETE", "^share-links/(?P<link_id>[^/]+)$"),
    ("DELETE", "^vaccines/(?P<vaccine_id>[^/]+)$"),
    ("GET", "^ai/sessions/(?P<session_id>[^/]+)/messages$"),
    ("GET", "^clinical-events/(?P<event_id>[^/]+)$"),
    ("GET", "^documents/(?P<doc_id>[^/]+)$"),
    ("GET", "^documents/(?P<doc_id>[^/]+)/content$"),
    ("GET", "^documents/(?P<doc_id>[^/]+)/extract/status$"),
    ("GET", "^documents/(?P<doc_id>[^/]+)/preview$"),
    ("GET", "^documents/(?P<doc_id>[^/]+)/text$"),
    ("GET", "^examinations/(?P<exam_id>[^/]+)$"),
    ("GET", "^examinations/(?P<exam_id>[^/]+)/documents$"),
    ("GET", "^examinations/(?P<exam_id>[^/]+)/logs$"),
    ("GET", "^examinations/(?P<exam_id>[^/]+)/status$"),
    ("GET", "ai/sessions"),
    ("GET", "allergies"),
    ("GET", "analytics/cgm"),
    ("GET", "biomarkers"),
    ("GET", "catalog"),
    ("GET", "changes"),
    ("GET", "clinical-events"),
    ("GET", "devices"),
    ("GET", "doctors"),
    ("GET", "documents"),
    ("GET", "doses"),
    ("GET", "examinations"),
    ("GET", "grants"),
    ("GET", "medications"),
    ("GET", "notifications/inbox"),
    ("GET", "notifications/preferences"),
    ("GET", "notifications/triggers"),
    ("GET", "notifications/unread-count"),
    ("GET", "observations"),
    ("GET", "observations/latest"),
    ("GET", "share-links"),
    ("GET", "status"),
    ("GET", "vaccines"),
    ("PATCH", "^ai/sessions/(?P<session_id>[^/]+)$"),
    ("PATCH", "^documents/(?P<doc_id>[^/]+)$"),
    ("PATCH", "^notifications/(?P<recipient_id>[^/]+)/(?P<action>read|dismiss)$"),
    ("POST", "^ai/sessions/(?P<session_id>[^/]+)/resume$"),
    ("POST", "^ai/sessions/(?P<session_id>[^/]+)/tasks/(?P<proposal_id>[^/]+)/resolve$"),
    ("POST", "^clinical-events/(?P<event_id>[^/]+)/occurrences$"),
    ("POST", "^documents/(?P<doc_id>[^/]+)/extract$"),
    ("POST", "^examinations/(?P<exam_id>[^/]+)/documents$"),
    ("POST", "ai/chat"),
    ("POST", "ai/chat/stream"),
    ("POST", "ai/transcribe"),
    ("POST", "allergies"),
    ("POST", "clinical-events"),
    ("POST", "documents"),
    ("POST", "dose-events"),
    ("POST", "doctors"),
    ("POST", "examinations"),
    ("POST", "map"),
    ("POST", "medications"),
    ("POST", "notifications/read-all"),
    ("POST", "notifications/register-device"),
    ("POST", "notifications/confirm-device"),
    ("POST", "notifications/triggers"),
    ("POST", "share-links"),
    ("POST", "summary"),
    ("POST", "sync"),
    ("POST", "search"),
    ("POST", "timeline"),
    ("POST", "vaccines"),
    ("PUT", "^allergies/(?P<allergy_id>[^/]+)$"),
    ("PUT", "^clinical-events/(?P<event_id>[^/]+)$"),
    ("PUT", "^doctors/(?P<doctor_id>[^/]+)$"),
    ("PUT", "^examinations/(?P<exam_id>[^/]+)$"),
    ("PUT", "^medications/(?P<medication_id>[^/]+)$"),
    ("PUT", "^notifications/preferences/(?P<kind_id>[^/]+)$"),
    ("PUT", "^vaccines/(?P<vaccine_id>[^/]+)$"),
}


FROZEN_ROUTE_FEATURE_FLAGS: dict[str, str] = {
    "_api_catalog": "BRIDGE_CATALOG_ENABLED",
    "_read_cgm_analytics": "BRIDGE_CGM_ANALYTICS_ENABLED",
    "_upload_document_standalone": "BRIDGE_DOCUMENT_WRITES_ENABLED",
    "_update_document": "BRIDGE_DOCUMENT_WRITES_ENABLED",
    "_update_examination": "BRIDGE_EXAM_UPDATE_ENABLED",
    "_search": "BRIDGE_SEARCH_ENABLED",
    "_read_timeline": "BRIDGE_TIMELINE_ENABLED",
    "_list_grants": "BRIDGE_GRANTS_ENABLED",
    "_revoke_grant": "BRIDGE_GRANTS_ENABLED",
    "_read_summary": "BRIDGE_SUMMARY_ENABLED",
    "_list_share_links": "BRIDGE_SHARE_ENABLED",
    "_create_share_link": "BRIDGE_SHARE_ENABLED",
    "_revoke_share_link": "BRIDGE_SHARE_ENABLED",
}

FROZEN_READ_PERMISSIONS: dict[str, Permission] = {
    **dict.fromkeys(
        [
            "_read_observations_latest",
            "_read_observations",
            "_read_examinations",
            "_read_examination_detail",
            "_examination_extraction_status",
            "_extraction_logs",
            "_read_medications",
            "_read_doses",
            "_read_allergies",
            "_read_vaccines",
            "_read_clinical_events",
            "_read_clinical_event_detail",
            "_changes_since",
            "_search",
            "_read_timeline",
            "_read_summary",
            "_read_biomarkers",
            "_read_cgm_analytics",
        ],
        Permission.CLINICAL_READ,
    ),
    **dict.fromkeys(
        ["_list_grants", "_list_share_links"],
        Permission.PATIENT_GRANT,
    ),
    **dict.fromkeys(
        [
            "_list_documents",
            "_list_documents_all",
            "_read_document_detail",
            "_read_document_text",
            "_send_document_content",
            "_send_document_preview",
            "_document_extraction_status",
        ],
        Permission.DOCUMENT_READ,
    ),
    **dict.fromkeys(
        ["_read_doctors", "_api_catalog"],
        Permission.PATIENT_READ,
    ),
}

FROZEN_BRIDGE_FEATURES: list[str] = [
    "exam_enrichment",
    "ai_assistant",
    "ai_streaming",
    "device_catalog",
    "cgm_analytics",
]

FROZEN_SURFACE_FLAGS: list[tuple[str, str]] = [
    ("timeline", "BRIDGE_TIMELINE_ENABLED"),
    ("search", "BRIDGE_SEARCH_ENABLED"),
    ("summary", "BRIDGE_SUMMARY_ENABLED"),
    ("share_links", "BRIDGE_SHARE_ENABLED"),
    ("grants", "BRIDGE_GRANTS_ENABLED"),
    ("catalog", "BRIDGE_CATALOG_ENABLED"),
    ("cgm_analytics", "BRIDGE_CGM_ANALYTICS_ENABLED"),
]


def _served_routes() -> set[tuple[str, str]]:
    return {
        (method, pattern if isinstance(pattern, str) else pattern.pattern)
        for method, pattern, _handler in _ROUTES
    }


def test_derived_exports_match_descriptor_table():
    expected_routes = [(route.method, route.pattern, route.handler) for route in BRIDGE_ROUTES]
    expected_flags = {
        route.handler: route.feature_flag
        for route in BRIDGE_ROUTES
        if route.feature_flag is not None
    }
    expected_permissions = {
        route.handler: route.read_permission
        for route in BRIDGE_ROUTES
        if route.read_permission is not None
    }
    assert expected_routes == _ROUTES
    assert expected_flags == _ROUTE_FEATURE_FLAGS
    assert expected_permissions == PATIENT_SCOPED_READ_PERMISSIONS
    assert BRIDGE_FEATURES == FROZEN_BRIDGE_FEATURES
    assert list(BRIDGE_SURFACE_FLAGS.items()) == FROZEN_SURFACE_FLAGS


def test_descriptor_metadata_is_frozen_without_dropped_entries():
    handlers = {route.handler for route in BRIDGE_ROUTES}
    assert _ROUTE_FEATURE_FLAGS == FROZEN_ROUTE_FEATURE_FLAGS
    assert PATIENT_SCOPED_READ_PERMISSIONS == FROZEN_READ_PERMISSIONS
    assert set(_ROUTE_FEATURE_FLAGS) <= handlers
    assert set(PATIENT_SCOPED_READ_PERMISSIONS) <= handlers
    assert {route.handler for route in BRIDGE_ROUTES if route.feature_flag} == set(
        FROZEN_ROUTE_FEATURE_FLAGS
    )
    assert {route.handler for route in BRIDGE_ROUTES if route.read_permission} == set(
        FROZEN_READ_PERMISSIONS
    )
    for surface, flag in FROZEN_SURFACE_FLAGS:
        route_flags = {route.feature_flag for route in BRIDGE_ROUTES if route.surface == surface}
        assert route_flags == {flag}
    assert {route.surface for route in BRIDGE_ROUTES if route.surface} == {
        surface for surface, _flag in FROZEN_SURFACE_FLAGS
    }
    route_features = [
        route.feature_name for route in BRIDGE_ROUTES if route.feature_name is not None
    ]
    assert route_features == FROZEN_BRIDGE_FEATURES[3:]


def test_duplicate_route_descriptors_are_refused():
    with pytest.raises(ValueError, match="method/pattern"):
        _validate_bridge_routes((*BRIDGE_ROUTES, BridgeRoute("GET", "status", "_api_status_copy")))
    with pytest.raises(ValueError, match="handler"):
        _validate_bridge_routes((*BRIDGE_ROUTES, BridgeRoute("GET", "status/other", "_api_status")))
    _validate_bridge_routes(BRIDGE_ROUTES)


def test_route_inventory_is_frozen():
    """The served (METHOD, pattern) set must match this file exactly."""
    assert _served_routes() == FROZEN_ROUTES


def test_route_entries_are_unique():
    """No duplicate (METHOD, pattern) rows hidden by set comparison."""
    assert len(_ROUTES) == len(_served_routes())


@pytest.mark.parametrize(
    ("method", "pattern", "handler_name"),
    _ROUTES,
    ids=[f"{m}-{p if isinstance(p, str) else p.pattern}" for m, p, _ in _ROUTES],
)
def test_route_handler_matches_pattern(method, pattern, handler_name):
    """Each route resolves to a handler whose signature covers its groups."""
    handler = getattr(HealthAssistantBridgeProvider, handler_name, None)
    assert callable(handler), f"missing handler {handler_name!r} for {method} {pattern}"
    params = set(signature(handler).parameters) - {"self"}
    expected = {"integration", "request"}
    if not isinstance(pattern, str):
        assert pattern.pattern.startswith("^") and pattern.pattern.endswith("$")
        expected |= set(pattern.groupindex)
    assert params == expected, f"{handler_name} params {params} != {expected}"
