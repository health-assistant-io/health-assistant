from fastapi import APIRouter, Depends

from app.api.v1.endpoints.admin import router as admin_router
from app.api.v1.endpoints.admin_catalog import (
    require_catalog,
)
from app.api.v1.endpoints.admin_catalog import (
    router as admin_catalog_router,
)
from app.api.v1.endpoints.admin_elevations import router as admin_elevations_router
from app.api.v1.endpoints.admin_integrations import router as admin_integrations_router
from app.api.v1.endpoints.admin_seed_sources import router as admin_seed_sources_router
from app.api.v1.endpoints.admin_sso import router as admin_sso_router
from app.api.v1.endpoints.admin_status import router as admin_status_router
from app.api.v1.endpoints.admin_storage import router as admin_storage_router
from app.api.v1.endpoints.admin_tenants import router as admin_tenants_router
from app.api.v1.endpoints.ai_assistance import router as ai_assistance_router
from app.api.v1.endpoints.ai_assistance import (
    tools_alias_router as ai_assistance_tools_alias_router,
)
from app.api.v1.endpoints.ai_assistance import tools_router as ai_assistance_tools_router
from app.api.v1.endpoints.ai_config import (
    assignments_alias_router as ai_config_assignments_alias_router,
)
from app.api.v1.endpoints.ai_config import assignments_router as ai_config_assignments_router
from app.api.v1.endpoints.ai_config import providers_router as ai_config_providers_router
from app.api.v1.endpoints.ai_config import router as ai_config_router
from app.api.v1.endpoints.ai_pricing import router as ai_pricing_router
from app.api.v1.endpoints.allergies import router as allergies_router
from app.api.v1.endpoints.analytics import router as analytics_router
from app.api.v1.endpoints.anatomy import router as anatomy_router
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.auth_passkeys import router as auth_passkeys_router
from app.api.v1.endpoints.auth_sso import router as auth_sso_router
from app.api.v1.endpoints.biomarkers import router as biomarkers_router
from app.api.v1.endpoints.calendar import router as calendar_router
from app.api.v1.endpoints.catalogs import router as catalogs_router
from app.api.v1.endpoints.clinical_events import router as clinical_events_router
from app.api.v1.endpoints.concepts import (
    edge_router as concept_edges_router,
)
from app.api.v1.endpoints.concepts import (
    router as concepts_router,
)
from app.api.v1.endpoints.data_lifecycle import router as data_lifecycle_router
from app.api.v1.endpoints.doctors import router as doctors_router
from app.api.v1.endpoints.documents import router as documents_router
from app.api.v1.endpoints.examinations import router as examinations_router
from app.api.v1.endpoints.export import router as export_router
from app.api.v1.endpoints.extension_consents import router as extension_consents_router
from app.api.v1.endpoints.extension_sources import router as extension_sources_router
from app.api.v1.endpoints.fhir_r4 import router as fhir_r4_router
from app.api.v1.endpoints.import_data import router as import_router
from app.api.v1.endpoints.instances import router as instances_router
from app.api.v1.endpoints.integration_principals import (
    router as integration_principals_router,
)
from app.api.v1.endpoints.integrations import router as integrations_router
from app.api.v1.endpoints.me import router as me_router
from app.api.v1.endpoints.me_access import router as me_access_router
from app.api.v1.endpoints.me_api_tokens import router as me_api_tokens_router
from app.api.v1.endpoints.me_mfa import router as me_mfa_router
from app.api.v1.endpoints.me_passkeys import router as me_passkeys_router
from app.api.v1.endpoints.me_sessions import router as me_sessions_router
from app.api.v1.endpoints.medications import router as medications_router
from app.api.v1.endpoints.notification_rules import router as notification_rules_router
from app.api.v1.endpoints.notifications import router as notifications_router
from app.api.v1.endpoints.oauth import router as oauth_router
from app.api.v1.endpoints.observations import router as observations_router
from app.api.v1.endpoints.organizations import router as organizations_router
from app.api.v1.endpoints.patient_access import router as patient_access_router
from app.api.v1.endpoints.patient_layout import router as patient_layout_router
from app.api.v1.endpoints.patients import router as patients_router
from app.api.v1.endpoints.personas import media_router as personas_media_router
from app.api.v1.endpoints.personas import router as personas_router
from app.api.v1.endpoints.personas_admin import build_admin_router
from app.api.v1.endpoints.public_config import router as public_config_router
from app.api.v1.endpoints.scim import router as scim_router
from app.api.v1.endpoints.search import router as search_router
from app.api.v1.endpoints.settings import router as settings_router
from app.api.v1.endpoints.setup_checklist import router as setup_checklist_router
from app.api.v1.endpoints.task_monitor import router as task_monitor_router
from app.api.v1.endpoints.telemetry import router as telemetry_router
from app.api.v1.endpoints.tenants import router as tenants_router
from app.api.v1.endpoints.users import build_admin_router as build_users_admin_router
from app.api.v1.endpoints.users import router as users_identity_router
from app.api.v1.endpoints.vaccines import router as vaccines_router
from app.api.v1.endpoints.websockets import router as websockets_router
from app.core.security import require_session_token

api_router = APIRouter(prefix="/api/v1")

# --- External surface: accepts OAuth2 api tokens (NOT session-gated) -------
# The FHIR R4 facade is the public interop surface; OAuth endpoints mint the
# api tokens that authenticate against it. Session-only guard does not apply.
api_router.include_router(oauth_router)
api_router.include_router(fhir_r4_router)
api_router.include_router(public_config_router)
api_router.include_router(scim_router)

# --- Internal surface: session tokens only (frontend / mobile) -------------
# The guard rejects ``token_kind="api"`` tokens on every domain route so an
# OAuth client can never reach the ORM-shape REST API. Anonymous requests and
# session JWTs pass through; each endpoint's own ``get_current_user`` still
# enforces authentication where required. WebSocket auth is separate
# (Sec-WebSocket-Protocol), so the WS router sits outside the guard.
#
# plan 80 P2.9: the empty-catalog gate rides this internal surface *after* the
# session guard and only acts on catalog-dependent writes (paths matched in the
# service). The gate is a no-op for reads, admin/setup and dev/test (production
# blocks); auth answers first, so an anonymous write is never pre-empted by a
# catalog 409.
session_gated_router = APIRouter(
    dependencies=[Depends(require_session_token), Depends(require_catalog)]
)

session_gated_router.include_router(auth_router)
session_gated_router.include_router(auth_passkeys_router)
session_gated_router.include_router(me_router)
session_gated_router.include_router(me_access_router)
session_gated_router.include_router(me_api_tokens_router)
session_gated_router.include_router(integration_principals_router)
session_gated_router.include_router(me_sessions_router)
session_gated_router.include_router(me_mfa_router)
session_gated_router.include_router(me_passkeys_router)
session_gated_router.include_router(tenants_router)
# Plan 89-4b: identity stays at ``/users/me`` only as an old-path alias;
# the canonical current-user read is ``GET /me`` (mounted with the me router
# above). The admin user surface splits by target scope: the tenant router is
# mounted canonically at ``/admin/users`` and again at ``/users`` as the
# old-path one-release alias (the same router object, so handlers,
# dependencies and route policy cannot drift); the system router is
# SYSTEM_ADMIN-only at ``/admin/system/users``. The identity alias is included
# first so ``/users/me`` can never be swallowed by the ``/{user_id}`` shape.
session_gated_router.include_router(users_identity_router)
users_admin_tenant_router = build_users_admin_router(scope="tenant")
session_gated_router.include_router(users_admin_tenant_router, prefix="/admin/users")
session_gated_router.include_router(
    build_users_admin_router(scope="system"), prefix="/admin/system/users"
)
session_gated_router.include_router(
    users_admin_tenant_router,
    prefix="/users",
    deprecated=True,  # gate-allow: deprecated
)
session_gated_router.include_router(documents_router)
session_gated_router.include_router(examinations_router)
session_gated_router.include_router(patients_router)
session_gated_router.include_router(patient_access_router)
session_gated_router.include_router(data_lifecycle_router)
session_gated_router.include_router(observations_router)
session_gated_router.include_router(telemetry_router)
session_gated_router.include_router(notifications_router)
session_gated_router.include_router(notification_rules_router)
session_gated_router.include_router(analytics_router)
session_gated_router.include_router(import_router)
session_gated_router.include_router(export_router)
session_gated_router.include_router(patient_layout_router)
session_gated_router.include_router(doctors_router)
session_gated_router.include_router(organizations_router)
session_gated_router.include_router(allergies_router)
session_gated_router.include_router(medications_router)
session_gated_router.include_router(vaccines_router)
session_gated_router.include_router(biomarkers_router)
# Plan 89-4c: canonical AI provider/model/assignment paths under ``/ai``. The
# provider/model routers are included a second time at the old ``/ai-config``
# prefix; task assignments keep their old noun through route aliases. The same
# router objects and handler functions keep the dependency graph identical.
session_gated_router.include_router(ai_config_providers_router, prefix="/ai")
session_gated_router.include_router(ai_config_assignments_router, prefix="/ai")
session_gated_router.include_router(
    ai_config_providers_router,
    prefix="/ai-config",
    deprecated=True,  # gate-allow: deprecated
)
session_gated_router.include_router(
    ai_config_assignments_alias_router,
    prefix="/ai-config",
    deprecated=True,  # gate-allow: deprecated
)
# Product-specific config (summary, settings, defaults, usage, presets) stays
# at its historical prefix.
session_gated_router.include_router(ai_config_router)
session_gated_router.include_router(ai_pricing_router)
session_gated_router.include_router(task_monitor_router)
# Plan 89-4a (ADR-0084): canonical chat/tool paths first, then the old-path
# duplicate-router aliases. Both prefixes are the same parent
# (``session_gated_router``) so they inherit ``require_session_token`` and
# ``require_catalog``; the alias deprecation headers ride an ASGI layer
# (``app.api.v1.deprecations``) that also covers SSE responses.
session_gated_router.include_router(ai_assistance_router, prefix="/chat")
session_gated_router.include_router(
    ai_assistance_router,
    prefix="/ai-assistance",
    deprecated=True,  # gate-allow: deprecated
)
session_gated_router.include_router(ai_assistance_tools_router, prefix="/tools")
session_gated_router.include_router(
    ai_assistance_tools_alias_router,
    prefix="/ai-assistance",
    deprecated=True,  # gate-allow: deprecated
)
session_gated_router.include_router(personas_media_router)
session_gated_router.include_router(personas_router)
session_gated_router.include_router(build_admin_router(prefix="/admin/personas", scope="tenant"))
session_gated_router.include_router(
    build_admin_router(prefix="/admin/system/personas", scope="system")
)
session_gated_router.include_router(clinical_events_router)
session_gated_router.include_router(anatomy_router, prefix="/anatomy", tags=["Anatomy Graph"])
session_gated_router.include_router(admin_router)
session_gated_router.include_router(
    admin_catalog_router, prefix="/admin/catalogs", tags=["Admin Catalogs"]
)
session_gated_router.include_router(admin_tenants_router)
session_gated_router.include_router(admin_elevations_router)
session_gated_router.include_router(admin_sso_router)
session_gated_router.include_router(admin_storage_router)
session_gated_router.include_router(admin_status_router)
session_gated_router.include_router(auth_sso_router)
session_gated_router.include_router(
    integrations_router, prefix="/integrations", tags=["Integrations"]
)
session_gated_router.include_router(calendar_router, prefix="/calendar", tags=["Calendar"])
session_gated_router.include_router(
    admin_integrations_router, prefix="/admin/integrations", tags=["Admin Integrations"]
)
session_gated_router.include_router(
    admin_seed_sources_router, prefix="/admin/seed-sources", tags=["Admin Seed Sources"]
)
session_gated_router.include_router(
    extension_sources_router, prefix="/extensions/sources", tags=["Extension Sources"]
)
session_gated_router.include_router(
    extension_consents_router, prefix="/integrations/consents", tags=["Extension Consents"]
)
session_gated_router.include_router(search_router, prefix="/search", tags=["Search"])
session_gated_router.include_router(instances_router)
session_gated_router.include_router(concepts_router)
session_gated_router.include_router(concept_edges_router)
session_gated_router.include_router(catalogs_router)
session_gated_router.include_router(settings_router)
session_gated_router.include_router(setup_checklist_router)

api_router.include_router(session_gated_router)
api_router.include_router(websockets_router)
