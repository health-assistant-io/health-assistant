# ruff: noqa: E501 -- pre-existing long lines, moved verbatim from integrations/; reflow when touched
import json
import logging
from abc import ABC, abstractmethod
from typing import Any
from uuid import UUID

import httpx

from app.models.fhir import Observation
from app.models.user_integration import UserIntegration
from app.schemas.fhir.observation import ObservationCreate

from .observation_builder import ObservationBuilder
from .secrets import decrypt_fields, encrypt_fields, mask_fields

logger = logging.getLogger(__name__)


class _CoreBaseHealthProvider(ABC):
    """The transport-free provider ABC (the lineage of the pre-SDK core
    base). Subclassed below into the full SDK surface."""

    domain: str

    #: Provider-relative two-way API paths that spend AI budget but do not
    #: live under the conventional ``ai/`` prefix (audit 2026-10-18 F19).
    #: The proxy charges these to the same per-instance AI bucket as
    #: ``ai/*``, so a signed client cannot get cheap unthrottled LLM spend.
    ai_api_paths: tuple[str, ...] = ()

    async def setup(self, config: dict | None = None) -> None:  # noqa: B027 -- documented default hook, not a forgotten abstract
        """Called once when the integration is loaded by the registry.

        The registry passes the ``SystemIntegration.global_config`` JSONB
        (when present) so providers can do one-time resource setup keyed
        off system-level configuration — bootstrap HTTP pools, fetch
        well-known endpoints, validate entitlements, etc.

        Default no-op. Failures bubble up to the registry's loader, which
        logs them and excludes the integration from the active set.
        """
        pass

    async def pull_data(self, integration: UserIntegration) -> list[Observation]:
        """For integrations that fetch data. Returns FHIR observations."""
        return []

    async def push_data(self, integration: UserIntegration, data: Any):  # noqa: B027 -- documented default hook
        """For integrations that send data outwards."""
        pass

    async def handle_webhook(
        self, integration: UserIntegration, payload: Any, request: Any = None
    ) -> list[Observation]:
        """Process inbound webhook payloads and return FHIR observations."""
        return []

    async def handle_api_request(
        self, integration: UserIntegration, path: str, method: str, request: Any
    ) -> dict[str, Any]:
        """Handle custom two-way API requests for this integration."""
        raise NotImplementedError("API requests are not supported by this integration.")


class _CoreBaseConfigFlow(ABC):
    """The transport-free config-flow ABC, subclassed below."""

    domain: str

    @abstractmethod
    async def get_schema(self) -> dict:
        """Return the JSON schema defining the setup UI."""
        pass

    @abstractmethod
    async def validate_input(self, user_input: dict) -> dict:
        """Validate user input from the UI setup. Raises ValueError on error."""
        pass


class BaseHealthProvider(_CoreBaseHealthProvider, ABC):
    """Enhanced base class for health data providers with robust HTTP handling."""

    def __init__(self):
        super().__init__()
        self.logger = logging.getLogger(f"{__name__}.{self.domain}")
        # Shared HTTP client for connection pooling. follow_redirects is
        # OFF by design: the polite transport runtime
        # (app/extensions/runtime/http.py) walks redirects itself so every
        # hop is re-validated against the SSRF guard (D5 — stricter than
        # the historical behavior, on purpose).
        self._http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            follow_redirects=False,
        )

    async def close(self):
        """Cleanup resources. Should be called when the provider is no longer needed.

        Integrations that hold extra resources (e.g. MCP subprocess pools)
        override this to tear those down in addition to the shared httpx client.
        """
        await self._http_client.aclose()

    async def revoke(self, integration) -> None:
        """Best-effort token revocation on disconnect (default no-op).

        OAuth providers override this to call the remote revocation endpoint
        (RFC 7009). Non-OAuth providers leave the default — nothing to revoke.
        """
        return

    # --- Tool Exposure (for the Chat Assistant) ---

    async def get_tools(self, integration: UserIntegration, *, principal: Any = None) -> list[Any]:
        """Return LangChain-compatible tools for this instance.

        Only called by the platform tool aggregator when the manifest
        declares the ``chat-tools`` capability. Tools should be standard
        LangChain ``StructuredTool`` / ``@tool`` objects so the existing
        ``llm.bind_tools`` + reasoning loop works unchanged.
        ``principal`` is the integration's scoped identity (ADR 0054 D8); an
        implementation that maps tool risk classes to permissions
        (``CapabilityGrant.authorize_tool``) authorizes against it.

        Implementations should swallow per-instance errors and return ``[]``
        on failure so one bad instance doesn't break the whole chat turn.
        Default: ``[]``.
        """
        return []

    # --- State / Cursor Management ---
    #
    # Cursors are rows in ``integration_sync_state`` (plan 8 W1/W3) — never
    # JSONB in ``user_config``. The engine (or another boundary that runs a
    # provider) hydrates the instance buffer before the run and flushes it
    # after; these helpers are the synchronous provider-facing view of it.

    def get_cursor(
        self,
        integration: UserIntegration,
        stream: Any,
        *,
        key: str | None = None,
        default: Any = None,
    ) -> Any:
        """Return the saved cursor for ``(stream, key)`` (delta-sync)."""
        from app.services.integration.integration_sync_state import get_cursor as _read

        return _read(integration, stream, key=key, default=default)

    def set_cursor(
        self,
        integration: UserIntegration,
        stream: Any,
        value: Any,
        *,
        key: str | None = None,
        kind: Any = "timestamp",
    ) -> None:
        """Buffer a cursor write. The boundary flushes it in its transaction."""
        from app.services.integration.integration_sync_state import set_cursor as _write

        _write(integration, stream, value, key=key, kind=kind)

    def clear_cursor(
        self,
        integration: UserIntegration,
        stream: Any,
        *,
        key: str | None = None,
    ) -> None:
        """Reset a cursor to empty so the next pull restarts from scratch."""
        from app.services.integration.integration_sync_state import clear_cursor as _clear

        _clear(integration, stream, key=key)

    # --- Custom Actions ---

    def get_custom_actions(self) -> list[dict[str, str]]:
        """Override to expose custom action buttons to the UI.
        Returns a list of dicts: [{"id": "action_id", "label": "Button Label", "style": "primary|danger|warning|default"}]
        """
        return []

    async def execute_custom_action(
        self, integration: UserIntegration, action_id: str, **kwargs
    ) -> dict[str, Any]:
        """Override to handle custom action execution triggered from the UI."""
        raise NotImplementedError(f"Action '{action_id}' is not implemented by {self.domain}.")

    # --- Notifications ---

    def get_notification_types(self) -> list[Any]:
        """Statically declare the notification kinds this provider can emit.

        Override to return a list of
        :class:`~integrations.sdk.notifications.NotificationTypeSpec` objects.
        The platform aggregates them into a "Notifications" tab on each
        ``IntegrationDetail`` page (conditional on non-empty) AND a
        per-integration rollup in ``/settings/notifications`` so users can
        toggle individual types on/off without losing the rest.

        Specs emitted at runtime via :meth:`get_notifications` can link to
        a declared type via ``NotificationSpec.type_id`` — linked specs
        are filtered by the user's per-type pref; unlinked specs always
        pass through (backwards-compatible).

        Default: ``[]`` (no static types — every emitted spec passes through).
        """
        return []

    async def get_notifications(
        self,
        integration: UserIntegration,
        *,
        observations: list[Any],
        context: dict[str, Any],
    ) -> list[Any]:
        """Return a list of :class:`~integrations.sdk.notifications.NotificationSpec`
        objects to emit after a sync produces new observations.

        Called by ``integration_sync_service.run_sync`` after observations
        are persisted. The platform passes the just-persisted
        ``ObservationCreate`` list and a ``context`` dict containing at least:

        * ``sync_result`` — the :class:`SyncResult` (counts, status, timing)
        * ``patient_id`` — the integration's resolved patient_id (may be None)

        The platform handles target resolution (default: integration owner
        only), ``emit()`` dispatch, and per-user preference filtering. The
        provider only needs to decide *what* the notification should say and
        *which actions* attach to it.

        Implementations should never raise — return ``[]`` on failure so one
        bad notification doesn't break the sync.

        Default: ``[]``.
        """
        return []

    async def handle_notification_action(
        self,
        integration: UserIntegration,
        action_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Handle a clicked action button from an emitted notification.

        The platform routes ``type="post"`` action clicks to this method via
        ``POST /integrations/{domain}/notification-action/{iid}/{action_id}``.
        Return an ``ActionResult``-shape dict (``{"message": ..., "results":
        [DisplayBlock...]}``) — the frontend renders it in a modal.

        Default: ``NotImplementedError`` (providers that don't use POST
        actions don't need to override).
        """
        raise NotImplementedError(
            f"Notification action '{action_id}' not implemented by {self.domain}."
        )

    # --- Clinical Events (opt-in) -----------------------------------------
    # Workstream B.2 of the integrations follow-ups pass. A provider that
    # can pull longitudinal clinical events (hospital admissions, chronic
    # conditions, pregnancies, etc.) from an upstream system overrides
    # the ``clinical_event`` data class declared in their manifest's
    # ``pull_clinical_events``. The platform's ``run_sync`` pipeline calls
    # the hook after ``apply_telemetry_split``, resolves a service-context
    # actor via ``integration_actor.resolve_integration_actor``, and writes
    # each event via ``clinical_event_service.create_event`` (which dedups
    # on ``(tenant, patient, source_integration_id, external_id)`` when the
    # provider sets ``external_id`` on the payload).

    async def pull_clinical_events(self, integration: UserIntegration) -> list[Any]:
        """Pull clinical events for this integration instance.

        Returns a list of ``ClinicalEventCreate`` (re-exported from
        :mod:`integrations.sdk`). Set ``external_id`` on each payload to
        the upstream system's stable encounter/episode id so the engine
        dedups across syncs — without it, every sync creates fresh
        duplicates. ``source_integration_id`` is supplied automatically by
        the engine (the integration's own id); providers can't fake it.

        Default: ``[]`` (no events). Called only when declared via
        :meth:`pull_clinical_events` runs only when declared. Swallow per-instance errors and
        return ``[]`` on failure so one bad integration doesn't break the
        whole sync turn.
        """
        return []

    # --- Examinations (opt-in) -------------------------------------------
    # Workstream E.3 of the integrations follow-ups pass. Mirrors the
    # clinical-events opt-in shape (workstream B.2) — providers that can
    # pull exams (lab encounters, hospital visits, imaging appointments)
    # from an upstream system declare the ``examination`` data class in
    # True and implement ``pull_examinations``. The platform's ``run_sync``
    # pipeline calls the hook after the clinical-events step, resolves a
    # service-context actor via ``integration_actor.resolve_integration_actor``,
    # and writes each exam via ``examination_service.create_examination``
    # (workstream E.1 + E.2 give us the dedup-aware write path + the
    # bridge-provider migration). Dedup contract: provider sets
    # ``external_id`` on the payload to the upstream's stable encounter id;
    # the engine stamps ``source_integration_id`` automatically.

    async def pull_examinations(self, integration: UserIntegration) -> list[Any]:
        """Pull examinations (FHIR Encounters) for this integration instance.

        Returns a list of ``ExaminationCreate`` (re-exported from
        :mod:`integrations.sdk`). Set ``external_id`` on each payload to
        the upstream system's stable encounter/visit id so the engine
        dedups across syncs — without it, every sync creates fresh
        duplicates. ``source_integration_id`` is supplied automatically by
        the engine (the integration's own id); providers can't fake it.

        Default: ``[]`` (no exams). Called only when declared via
        :meth:`pull_examinations` (declared only). Swallow per-instance errors and
        return ``[]`` on failure so one bad integration doesn't break the
        whole sync turn.
        """
        return []

    # --- Catalog proposals (opt-in) -------------------------------------
    # Workstream F of the integrations follow-ups pass. Lets a provider
    # contribute catalog entries (biomarker classes, medications, concepts,
    # typed concept edges) sourced from upstream — closing the gap left by
    # ``ConceptProvenance.INTEGRATION`` (declared in the enum but unwritten
    # before F). Rides the same declaration shape as the clinical-events hook. The
    # platform's ``run_sync`` calls the hook after the examinations step,
    # resolves a service-context actor via
    # ``integration_actor.resolve_integration_actor``, and applies each
    # proposal through ``catalog_proposal_service.apply_proposal`` — which
    # routes by ``kind`` to the matching service-layer write path and
    # stamps ``ConceptProvenance.INTEGRATION`` provenance where the
    # underlying model supports it. Idempotent on the natural key per
    # kind, so re-syncs are no-ops.

    async def pull_catalog_proposals(self, integration: UserIntegration) -> list[Any]:
        """Pull catalog proposals for this integration instance.

        Returns a list of ``CatalogProposal`` (re-exported from
        :mod:`integrations.sdk`). Each proposal's ``kind`` routes it
        through the matching service-layer write path
        (``biomarker`` → ``BiomarkerDefinition``, ``medication`` →
        ``MedicationCatalog``, ``concept`` → ``ConceptService.create_concept``,
        ``edge`` → ``ConceptService.create_edge``). Re-applying the same
        proposal on consecutive syncs is a no-op (idempotent on the
        natural key per kind) — providers don't need to track what they've
        already proposed.

        Default: ``[]`` (no proposals). Override on providers that opt in
        via the ``catalog_proposal`` data-class declaration. Swallow per-instance errors
        and return ``[]`` on failure so one bad integration doesn't break
        the whole sync turn.
        """
        return []

    # --- HITL proposals (opt-in) ----------------------------------------
    # Workstream G of the integrations follow-ups pass. The HITL layer is
    # the human-in-the-loop counterpart to the catalog-proposals hook
    # (workstream F) — same payload shapes, but the integration asks the
    # platform to queue each proposal for human review instead of
    # auto-applying. The platform's ``run_sync`` calls the hook after the
    # catalog-proposals step, persists each spec as a PROPOSED row in the
    # one ``proposals`` table + fires an HITL notification. The user
    # resolves via the
    # ``/api/v1/integrations/instance/{id}/proposals/.../resolve``
    # endpoint, which validates the (possibly-edited) payload against the
    # kind contract and runs the kind's resolver (catalog service, or the
    # canonical clinical service for the four patient-record kinds), then
    # invokes the provider's ``handle_proposal_resolution`` callback so it
    # can react.
    #
    # Why both hooks exist: a single provider can opt into both. Use
    # the ``catalog_proposal`` data class for entries the provider is confident
    # about (low-risk, idempotent — e.g. declaring a known LOINC code the
    # local catalog is missing). Use the ``hitl_proposal`` data class for
    # entries that need a human's judgement (e.g. mapping a novel upstream
    # biomarker to an existing catalog class).

    async def pull_hitl_proposals(self, integration: UserIntegration) -> list[Any]:
        """Pull HITL proposals for this integration instance.

        Returns a list of ``IntegrationProposalSpec`` (re-exported from
        :mod:`app.extensions.sdk`). Each spec is persisted as a PROPOSED row
        in the one ``proposals`` table + fires an HITL notification. The
        user reviews via the resolve endpoint; on approve, the resolver
        validates the payload against the kind contract and runs the kind's
        resolver.

        Idempotent on ``(proposal_type, proposed_payload)`` across syncs
        — re-emitting the same spec on consecutive syncs is a no-op
        (doesn't duplicate, doesn't re-spam the inbox). Providers wanting
        stronger "don't re-propose after decision" semantics should
        advance their own cursor in :meth:`handle_proposal_resolution`.

        Default: ``[]`` (no proposals). Override on providers that opt in
        via the ``hitl_proposal`` data-class declaration. Swallow per-instance errors
        and return ``[]`` on failure so one bad integration doesn't break
        the whole sync turn.
        """
        return []

    async def handle_proposal_resolution(
        self,
        integration: UserIntegration,
        proposal_id: UUID,
        outcome: Any,
    ) -> None:
        """React to a user resolving one of this integration's proposals.

        Called by the resolver endpoint after a successful or failed
        approve (NOT on reject/cancel — there's nothing to act on). The
        provider can use this to advance a cursor so it doesn't
        re-propose, log audit, etc. The default no-op keeps providers
        that don't care unaffected.

        Failures are logged + swallowed by the resolver — a buggy
        provider can't break the resolve flow.

        Args:
            integration: The owning :class:`UserIntegration` row.
            proposal_id: The resolved proposal's UUID.
            outcome: A :class:`~integrations.sdk.proposals.ProposalOutcome`
                carrying the action, the final payload (after the user's
                edits), the applied entity id (if any), and any error.
        """
        return None

    # --- Documents (opt-in) ---------------------------------------------
    # Workstream C of the integrations follow-ups pass. Mirrors the
    # declaration shape from B + E + F — providers that can
    # deliver document bytes from upstream (a hospital integration
    # pulling scanned lab reports, a fax-to-email gateway, a wearable
    # companion app syncing ECG printouts) override
    # the ``document`` data class declared in their manifest and implement
    # ``pull_documents``. The platform's ``run_sync`` pipeline calls the
    # hook after the examinations + catalog-proposals + HITL-proposals
    # steps, resolves a service-context actor via
    # ``integration_actor.resolve_integration_actor``, and writes each
    # document via ``document_service.ingest_document_bytes`` (the same
    # path the UI upload endpoint uses). The OCR + LLM extraction Celery
    # task fires automatically when ``include_in_extraction=True`` on
    # the spec.

    async def pull_documents(self, integration: UserIntegration) -> list[Any]:
        """Pull documents for this integration instance.

        Returns a list of ``DocumentPull`` (re-exported from
        :mod:`integrations.sdk`). Each carries the filename, raw bytes
        (the provider fetches them from upstream before returning), and
        optional metadata for linking to a pulled exam or a catalog
        category concept.

        Per-sync caps protect against runaway providers: at most
        ``INTEGRATION_MAX_DOCS_PER_SYNC`` (default 20) documents and
        ``INTEGRATION_MAX_DOC_BYTES_PER_SYNC`` (default 50 MiB) total
        bytes per sync. Over-cap items are dropped with a warning.

        Idempotency: set ``external_id`` on each ``DocumentPull`` to the
        upstream's stable document id. The platform dedups on
        ``(tenant_id, patient_id, source_integration_id, external_id)`` via
        a partial unique index (migration ``d1o2c3u4m5e6``) — a re-pull of
        the same document returns the existing row instead of creating a
        duplicate. ``source_integration_id`` is supplied by the engine (the
        integration's own id); providers only set ``external_id``.

        Default: ``[]`` (no documents). Override on providers that opt
        in via the ``document`` data-class declaration. Swallow per-instance errors
        and return ``[]`` on failure so one bad integration doesn't
        break the whole sync turn.
        """
        return []

    # --- Medications (opt-in) -------------------------------------------
    # Phase 4 (Route A) of the fhir-server multi-resource sync plan
    # (local planning notes/fhir-server-multi-resource-sync-2026-07-23.md). Mirrors
    # the declaration shape from B + E + F + G + C — providers
    # that can pull patient medications (FHIR MedicationStatement /
    # MedicationRequest) from an upstream system override
    # the ``medication`` data class declared in their manifest and implement
    # ``pull_medications``. The platform's ``run_sync`` pipeline calls
    # the hook after the documents step, resolves a service-context
    # actor via ``integration_actor.resolve_integration_actor``, and
    # writes each medication via
    # ``medication_service.add_patient_medication`` (refactored to the
    # canonical TokenData + dedup-kwargs shape). Dedup contract: provider
    # sets ``external_id`` on the payload to the upstream's stable
    # medication id; the engine stamps ``source_integration_id``.

    async def pull_medications(self, integration: UserIntegration) -> list[Any]:
        """Pull patient medications (FHIR MedicationStatement/Request).

        Returns a list of ``MedicationRecordCreate`` (re-exported from
        :mod:`integrations.sdk`). Set ``external_id`` on each payload to
        the upstream's stable medication id so the engine dedups across
        syncs — without it, every sync creates fresh duplicates.
        ``source_integration_id`` is supplied automatically by the engine
        (the integration's own id); providers can't fake it. Set
        ``intent`` to ``order`` when importing a MedicationRequest and
        leave it unset (defaults to ``statement``) for a
        MedicationStatement.

        Default: ``[]``. Override on providers that opt in via
        :meth:`pull_medications` (declared only). Swallow per-instance errors and
        return ``[]`` on failure.
        """
        return []

    # --- Allergies (opt-in) ---------------------------------------------
    # Same shape as medications. Providers that can pull patient
    # allergies (FHIR AllergyIntolerance) override
    # the ``allergy`` data class declared in their manifest and implement
    # ``pull_allergies``. Written via
    # ``allergy_service.add_patient_allergy``.

    async def pull_allergies(self, integration: UserIntegration) -> list[Any]:
        """Pull patient allergies (FHIR AllergyIntolerance).

        Returns a list of ``AllergyIntoleranceCreate`` (re-exported from
        :mod:`integrations.sdk`). Set ``external_id`` on each payload to
        the upstream's stable allergy id so the engine dedups across
        syncs. ``source_integration_id`` is supplied automatically by the
        engine.

        Default: ``[]``. Override on providers that opt in via
        the ``allergy`` data-class declaration.
        """
        return []

    # --- Immunizations (opt-in) -----------------------------------------
    # Same shape as medications + allergies. Providers that can pull
    # patient immunizations (FHIR Immunization) override
    # the ``immunization`` data class declared in their manifest and implement
    # ``pull_immunizations``. Written via
    # ``vaccine_service.add_patient_immunization``.

    async def pull_immunizations(self, integration: UserIntegration) -> list[Any]:
        """Pull patient immunizations (FHIR Immunization / vaccine doses).

        Returns a list of ``PatientImmunizationCreate`` (re-exported from
        :mod:`integrations.sdk`). Set ``external_id`` on each payload to
        the upstream's stable immunization id so the engine dedups across
        syncs. ``source_integration_id`` is supplied automatically by the
        engine.

        Default: ``[]``. Override on providers that opt in via
        the ``immunization`` data-class declaration.
        """
        return []

    # --- Labs (opt-in, plan 8 W4) ---------------------------------------
    # The labs-stream counterpart of the hooks above. Providers that can
    # pull lab reports (FHIR DiagnosticReport from a portal or an exchange)
    # declare the ``lab_report`` data class in their manifest's
    # ``itemSchema`` and return ingest-funnel payload dicts. The engine's
    # labs leg writes each through ``integration_ingest.ingest_labs`` — the
    # one labs path in — which dedups on the natural key
    # (tenant, patient, code, effective) and records per-item rejections.

    async def pull_labs(self, integration: UserIntegration) -> list[dict[str, Any]]:
        """Pull lab reports (FHIR DiagnosticReport payload dicts).

        Returns a list of dicts with at least ``status``, ``code`` and
        ``subject`` (plus ``patient_id``/``effective_datetime`` when known)
        — the shape ``integration_ingest.ingest_labs`` consumes. Dedup is
        the funnel's job (natural key); re-pulling the same report writes
        nothing twice.

        Default: ``[]``. Override on providers that opt in via the
        ``lab_report`` data-class declaration. Typed errors (``auth`` for a
        fail-closed credential gate) propagate to the engine's routing —
        a pull must never silently produce zero data on a broken
        credential.
        """
        return []

    # --- Debugging ---

    async def log_debug_payload(
        self, integration: UserIntegration, title: str, payload: Any, level: str = "info"
    ):
        """Dumps raw payloads for debugging and saves to DB if the user enabled debug mode."""
        if integration.is_debug_enabled:
            try:
                dump = json.dumps(payload, indent=2)
                self.logger.info(
                    f"[{self.domain}] DEBUG PAYLOAD ({title}) for user {integration.user_id}:\n{dump}"
                )
            except Exception:
                dump = str(payload)
                self.logger.info(
                    f"[{self.domain}] DEBUG PAYLOAD ({title}) for user {integration.user_id}: {dump}"
                )

            try:
                from app.core.database import AsyncSessionLocal
                from app.models.user_integration import IntegrationDebugLog

                async with AsyncSessionLocal() as db:
                    debug_log = IntegrationDebugLog(
                        integration_id=integration.id,
                        tenant_id=integration.tenant_id,
                        level=level,
                        title=title,
                        payload=payload if isinstance(payload, (dict, list)) else {"raw": dump},
                    )
                    db.add(debug_log)
                    await db.commit()
            except Exception as e:
                self.logger.error(f"Failed to save debug log to DB: {e}")

    # --- Data Building ---

    def create_observation_builder(self, integration: UserIntegration) -> ObservationBuilder:
        """Helper to create an ObservationBuilder for the current integration."""
        return ObservationBuilder(
            tenant_id=integration.tenant_id, patient_id=integration.patient_id
        )

    async def pull_data(self, integration: UserIntegration) -> list[ObservationCreate]:
        """Fetch data and return Pydantic models.

        Concrete default returns ``[]`` so push-only / tool-only providers
        (``webhook``, ``health_assistant_bridge``, ``mcp_client``) no longer
        pay a pointless abstract-method tax — they simply inherit this
        no-op. Polling providers override it to return real observations;
        the engine calls it unconditionally and treats ``[]`` as "nothing
        new this cycle".

        Set ``external_id`` on each ``ObservationCreate`` to the upstream
        system's stable result id so a corrected result updates its row and a
        replayed pull writes nothing (the engine stamps
        ``source_integration_id``; providers can't fake it). Without it the
        funnel falls back to the value-shaped natural key and reports a
        same-time/same-code row with another value as a possible duplicate.
        """
        return []

    async def handle_webhook(
        self, integration: UserIntegration, payload: Any, request: Any = None
    ) -> list[ObservationCreate]:
        """Process inbound webhook payloads and return Pydantic models.
        Override this method for push-based integrations.

        Args:
            integration: The UserIntegration instance.
            payload: The parsed JSON payload from the webhook request.
            request: The raw FastAPI Request object, useful for validating headers or HMAC signatures.
        """
        return []

    async def handle_api_request(
        self, integration: UserIntegration, path: str, method: str, request: Any
    ) -> dict[str, Any]:
        """Handle custom two-way API requests for this integration.
        Override this method for integrations requiring dynamic interactions with headless clients.

        Args:
            integration: The UserIntegration instance.
            path: The relative path called by the client.
            method: The HTTP method (GET, POST, PUT).
            request: The raw FastAPI Request object.
        """
        raise NotImplementedError("API requests are not supported by this integration.")

    # --- OAuth round-trip (opt-in; only when the config flow sets is_oauth=True) ---

    async def begin_oauth(
        self,
        integration: UserIntegration,
        redirect_uri: str,
        *,
        extra_state: dict | None = None,
    ):
        """Start the OAuth Authorization Code flow for this instance.

        Override for OAuth integrations. Returns ``(authorize_url, state)``. The
        platform stores ``extra_state`` (e.g. ``integration_id``/``user_id``)
        alongside any provider-specific PKCE/endpoint data under ``state`` (short
        TTL), then redirects the user to ``authorize_url``. Default raises
        ``NotImplementedError`` — non-OAuth integrations are unaffected.
        """
        raise NotImplementedError(f"{self.domain} does not implement OAuth.")

    async def complete_oauth(self, integration: UserIntegration, pending: dict, code: str) -> dict:
        """Finish the OAuth flow: exchange ``code`` for tokens and persist them.

        ``pending`` is the already-consumed state payload (the platform consumes
        it once and passes it through). Override for OAuth integrations. Default
        raises ``NotImplementedError``.
        """
        raise NotImplementedError(f"{self.domain} does not implement OAuth.")

    # NOTE: ``fetch_json`` (a pre-``http_request`` GET helper with its own
    # inline retry loop) lived here. It was removed in workstream A.3 of the
    # follow-ups pass — every retry/backoff/jitter concern now lives in
    # ``integrations.sdk.http._retry_request``, and providers that need a
    # robust GET call ``await http_request(self._http_client, "GET", url,
    # ...)`` instead. Zero provider overrides or call sites existed at
    # removal time (verified via grep across integrations/ and backend/).


class BaseConfigFlow(_CoreBaseConfigFlow, ABC):
    """Enhanced base class for integration configuration flows.

    Integrations declare their capabilities by overriding the hooks below;
    the platform endpoint calls them generically (no per-domain code). All
    hooks have safe defaults so existing integrations are unaffected.
    """

    # Per-user instance cap. ``None`` = unlimited. The platform endpoint
    # enforces this on create (not update) without knowing which domain.
    max_instances_per_user: int | None = None

    # Whether this integration connects via an OAuth round-trip (e.g. SMART-on-FHIR,
    # Fitbit, Withings). When ``True`` the platform exposes the
    # ``/{domain}/oauth/start`` + ``/{domain}/oauth/callback`` routes for this
    # domain and the UI shows an "Authorize" button on the instance. Default
    # ``False`` keeps existing (non-OAuth) integrations untouched.
    is_oauth: bool = False

    def get_secret_fields(self) -> list[str]:
        """Field names in ``user_config`` that are secret.

        The platform encrypts these before storage (Fernet) and masks them
        as ``"***"`` on read. Default: ``[]`` (no secrets, no key required).
        """
        return []

    async def prepare_for_storage(self, config: dict, *, context: str | None = None) -> dict:
        """Hook called by the endpoint before persisting ``user_config``.

        Default: encrypts :meth:`get_secret_fields` via the platform Fernet
        key (``HA_DATA_KEY``). ``context`` is the owning instance id — the
        endpoint always passes it so user-entered secrets are row-bound
        exactly like platform-provisioned machine secrets (audit
        2026-10-18 F21); a ciphertext copied into another row fails to
        decrypt. Override to add custom transforms (e.g. strip read-only
        fields), then call super() to keep encryption.
        """
        return encrypt_fields(config, self.get_secret_fields(), context=context)

    def prepare_for_read(self, config: dict) -> dict:
        """Hook called by the endpoint before returning config to the UI.

        Default: masks :meth:`get_secret_fields` as ``"***"`` so secrets
        never leave the server in plaintext. Override to add custom
        transforms, then call super() to keep masking.
        """
        return mask_fields(config, self.get_secret_fields())

    def decrypt_for_use(self, config: dict, *, context: str | None = None) -> dict:
        """Hook called by the integration's own provider when it needs the
        plaintext config (e.g. to build an MCP client).

        Default: decrypts :meth:`get_secret_fields`. Pass the owning
        instance id as ``context`` so a ciphertext copied from another row
        is rejected (audit 2026-10-18 F21). Not called by the platform
        endpoint — only by the integration itself.
        """
        return decrypt_fields(config, self.get_secret_fields(), context=context)

    async def store_credentials(self, db: Any, integration: Any, validated_config: dict) -> None:
        """Seal credential-store slots from the submitted config (default no-op).

        Called by the config-flow endpoint after the instance row exists
        and before commit. Flows that collect a secret for the credential
        store (``integration_credentials`` — plan 8 W1) pop their transient
        slot from ``validated_config`` here and seal it; the stored
        ``user_config`` must never carry credential material. Flows that
        use the classic ``user_config`` x-secret path leave the default.
        """
        return None
