"""Withings connector — the OAuth2 wearable (credential + sync-state proof).

Connects a Withings account through the user's own Withings partner app
and pulls the ``measure`` categories (weight, body composition, blood
pressure, heart rate, SpO2, temperature), the daily **activity** summary
and the **sleep** summaries + stage series into the ingest funnel: mapped
values ride the telemetry/FHIR streams with canonical units per
``BiomarkerDefinition`` and a registered ``telemetry_devices`` row; an
unmapped value lands as a raw observation with the mapping gap recorded —
never dropped silently.

Activity and sleep pulls request the ``user.activity`` OAuth scope and are
gated on the recorded grant: an instance authorized before 1.1.0 keeps its
sealed credential and keeps pulling measures without a re-prompt; clicking
**Authorize** again grants the wider scope and enables the new streams.

This connector is the OAuth proof of the connector framework:

- **Secrets**: the OAuth2 client secret, access token and refresh token
  live in ONE sealed ``integration_credentials`` slot (kind ``oauth2``,
  context-bound) — ``user_config`` carries only the non-secret client id
  and, after authorization, the Withings user binding. The row's
  ``access_expires_at``/``refresh_expires_at`` columns are maintained on
  every seal and reseal.
- **Refresh before pull**: when the access token is expired (or expiring
  within the leeway), the provider refreshes it FIRST and reseals the
  same slot in place (rotation stamped, revocation cleared). A failed
  refresh (``invalid_grant`` — the user revoked access server-side) and a
  missing/revoked slot both raise the typed :class:`CredentialError`
  BEFORE any data call — the sync fails closed, the instance flips to
  ERROR with a reconnect prompt.
- **Cursors**: each stream keeps its own ``integration_sync_state`` cursor
  under the ``telemetry`` stream — ``measure`` (newest group ``created``
  epoch), ``activity`` (newest summary date) and ``sleep`` (newest sleep
  session end); the engine's ``next_retry_at`` backoff honors the provider
  ``Retry-After`` on 429 (the guarded runtime surfaces it; the engine
  writes it as data).
- **Transport**: every call rides the guarded runtime
  (:func:`app.extensions.runtime.http.guarded_request`) — SSRF-guarded,
  per-hop revalidated, pinned-address.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.extensions.builtin.withings import oauth
from app.extensions.builtin.withings.mappers import (
    activity_record_to_observations,
    epoch_field,
    group_created_epoch,
    measuregrp_is_hostile,
    measuregrp_to_observations,
    record_is_hostile,
    sleep_series_record_to_observations,
    sleep_summary_to_observations,
)
from app.extensions.errors import ExtensionError
from app.extensions.sdk import BaseHealthProvider, action_result, kv_block, list_block
from app.extensions.sdk.auth import OAuthStateStore, generate_state
from app.models.enums import IntegrationCredentialKind, IntegrationSyncStream
from app.models.user_integration import UserIntegration
from app.services.integration.integration_credentials import (
    CredentialError,
    read_credential,
    revoke_credential,
    seal_credential,
)

logger = logging.getLogger(__name__)

_MEASURE_CURSOR_KEY = "measure"
_ACTIVITY_CURSOR_KEY = "activity"
_SLEEP_CURSOR_KEY = "sleep"
_ACTIVITY_SCOPE = "user.activity"
_PAGE_SIZE = 100
_MAX_PAGES = 20
#: Refresh when the access token expires within this leeway.
_REFRESH_LEEWAY_SECONDS = 300
_DEFAULT_WINDOW_DAYS = 90


def _merge_counts(target: dict[str, int], source: dict[str, int]) -> None:
    for key, count in source.items():
        if count:
            target[key] = target.get(key, 0) + count


class WithingsProvider(BaseHealthProvider):
    domain = "withings"

    async def setup(self, config: dict) -> None:
        self._system_config = config or {}
        self._state_store = OAuthStateStore()

    # ------------------------------------------------------- credential slot

    def _config(self, integration: UserIntegration) -> dict:
        return integration.user_config or {}

    async def _load_slot(self, integration: UserIntegration) -> tuple[Any, dict[str, Any]]:
        """The ``(row, payload)`` of the sealed ``oauth2`` slot — fail-closed.

        A missing, revoked or undecryptable slot raises
        :class:`CredentialError` (charter ``auth``) before any HTTP call.
        """
        from app.core.database import AsyncSessionLocal
        from app.models.user_integration import IntegrationCredential

        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(IntegrationCredential).where(
                    IntegrationCredential.user_integration_id == integration.id,
                    IntegrationCredential.kind == IntegrationCredentialKind.OAUTH2.value,
                )
            )
            row = result.scalars().one_or_none()
            if row is None:
                raise CredentialError(
                    "No oauth2 credential is stored for this instance — authorize Withings first."
                )
            payload = await read_credential(db, integration, IntegrationCredentialKind.OAUTH2)
            return row, payload

    async def _live_token(self, integration: UserIntegration) -> str:
        """A live Withings access token — refreshing BEFORE any pull.

        The sealed payload must carry the client secret (every Withings
        refresh needs it). An expired or near-expiry access token triggers
        a refresh whose response RESEALS the same slot in place: new token
        pair under the current key, ``rotated_at`` stamped,
        ``access_expires_at``/``refresh_expires_at`` restamped, revocation
        cleared. The client secret carries forward untouched. A failed
        refresh raises :class:`CredentialError` — the sync stops before
        any data call.
        """
        row, payload = await self._load_slot(integration)
        now = datetime.now(UTC)
        expires_at = row.access_expires_at
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at is not None and now < expires_at - timedelta(seconds=_REFRESH_LEEWAY_SECONDS):
            token = payload.get("access_token")
            if isinstance(token, str) and token:
                return token

        refresh_token = payload.get("refresh_token")
        client_secret = payload.get("client_secret")
        client_id = self._config(integration).get("withings_client_id")
        if not isinstance(refresh_token, str) or not refresh_token:
            raise CredentialError("The sealed credential carries no refresh token — reconnect.")
        if not isinstance(client_secret, str) or not client_secret or not client_id:
            raise CredentialError(
                "The sealed credential carries no usable client secret — reconnect Withings."
            )
        try:
            body = await oauth.refresh_tokens(
                self._http_client, refresh_token, client_id, client_secret
            )
        except ExtensionError as exc:
            raise CredentialError(
                f"Withings refresh failed — reconnect the source ({exc.code})."
            ) from exc
        new_payload, access_expires_at, refresh_expires_at = oauth.normalize_token(body)
        await self._reseal(
            integration,
            {**payload, **new_payload},
            access_expires_at,
            refresh_expires_at,
        )
        return str(new_payload["access_token"])

    async def _reseal(
        self,
        integration: UserIntegration,
        payload: dict[str, Any],
        access_expires_at: datetime,
        refresh_expires_at: datetime,
    ) -> None:
        """Rotate the ``oauth2`` slot in place under the same key."""
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            await seal_credential(
                db,
                integration,
                IntegrationCredentialKind.OAUTH2,
                payload,
                scopes=[payload["scope"]] if isinstance(payload.get("scope"), str) else None,
                access_expires_at=access_expires_at,
                refresh_expires_at=refresh_expires_at,
            )
            await db.commit()

    # ------------------------------------------------------------- OAuth round-trip

    async def begin_oauth(self, integration, redirect_uri, *, extra_state=None):
        """Start the Withings authorization-code round-trip.

        Returns ``(authorize_url, state)``. Only the non-secret client id
        is needed here; the callback exchanges the code against the sealed
        client secret.
        """
        client_id = (self._config(integration).get("withings_client_id") or "").strip()
        if not client_id:
            raise ExtensionError("auth", "Instance has no withings_client_id configured.")
        state = generate_state()
        payload = {"redirect_uri": redirect_uri, "client_id": client_id}
        if extra_state:
            payload.update(extra_state)
        await self._state_store.issue(state, payload)
        return oauth.build_authorize_url(client_id, redirect_uri, state), state

    async def complete_oauth(self, integration, pending, code) -> dict[str, Any]:
        """Exchange the authorization code and seal the token set.

        The sealed ``oauth2`` slot is rotated in place to carry the full
        credential: client secret (kept), access + refresh tokens, scope —
        with the expiry columns stamped. The Withings user id (the account
        binding) is recorded in ``user_config`` as non-secret metadata.
        """
        if not pending or not pending.get("redirect_uri"):
            raise ExtensionError("auth", "Unknown or expired OAuth state.")
        client_id = (pending.get("client_id") or "").strip()
        if not client_id:
            raise ExtensionError("auth", "OAuth state carries no client id.")
        _row, payload = await self._load_slot(integration)
        client_secret = payload.get("client_secret")
        if not isinstance(client_secret, str) or not client_secret:
            raise CredentialError(
                "The sealed credential carries no client secret — re-save the config form."
            )
        try:
            body = await oauth.exchange_code(
                self._http_client, code, pending["redirect_uri"], client_id, client_secret
            )
        except ExtensionError as exc:
            raise CredentialError(
                f"Withings authorization failed — reconnect the source ({exc.code})."
            ) from exc
        new_payload, access_expires_at, refresh_expires_at = oauth.normalize_token(body)
        await self._reseal(
            integration,
            {**payload, **new_payload},
            access_expires_at,
            refresh_expires_at,
        )

        config = dict(integration.user_config or {})
        if isinstance(body.get("userid"), (str, int)):
            config["withings_userid"] = str(body["userid"])
        scope = new_payload.get("scope")
        if isinstance(scope, str) and scope.strip():
            config["withings_scope"] = scope
        else:
            config["withings_scope"] = oauth.SCOPES
        integration.user_config = config
        return {"userid": config.get("withings_userid")}

    async def revoke(self, integration) -> None:
        """Disconnect: revoke the sealed ``oauth2`` slot (fail-closed).

        Withings' token-revocation webservice requires its partner HMAC
        signature scheme (nonce + signature), which this connector
        deliberately does not implement — disconnecting revokes the sealed
        slot locally, so the next sync fails closed before any pull, and
        the remote tokens simply expire (access in hours; the refresh
        token becomes invalid on its next rotation).
        """
        from app.core.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            await revoke_credential(db, integration, IntegrationCredentialKind.OAUTH2)
            await db.commit()

    # ------------------------------------------------------------- data pulls

    async def pull_data(self, integration: UserIntegration) -> list[Any]:
        """Withings measure, activity and sleep pulls → ingest-funnel payloads.

        Refreshes the access token first (fail-closed on a broken
        credential), then pulls every stream behind its own
        ``integration_sync_state`` cursor: ``measure`` (always), and —
        only when the recorded OAuth grant includes ``user.activity`` —
        ``activity`` and ``sleep``. An instance authorized before the scope
        widened keeps pulling measures with its existing credential; no
        config or credential rewrite is required.
        """
        access_token = await self._live_token(integration)
        config = self._config(integration)
        accepted: list[dict[str, Any]] = await self._pull_measure_groups(
            integration, access_token, config
        )

        scopes = await self._granted_scopes(integration)
        if _ACTIVITY_SCOPE in scopes:
            accepted.extend(await self._pull_activity(integration, access_token, config))
            accepted.extend(await self._pull_sleep(integration, access_token, config))
        else:
            await self.log_debug_payload(
                integration,
                "Withings sleep/activity pull skipped",
                {"reason": "missing_scope", "required_scope": _ACTIVITY_SCOPE},
                level="info",
            )

        return self._payloads_from_fhir(accepted, integration)

    async def _granted_scopes(self, integration: UserIntegration) -> set[str]:
        raw = self._config(integration).get("withings_scope")
        if not isinstance(raw, str) or not raw.strip():
            _row, payload = await self._load_slot(integration)
            raw = payload.get("scope")
        if not isinstance(raw, str) or not raw.strip():
            return set()
        return {part.lower() for part in raw.replace(",", " ").split() if part}

    async def _pull_measure_groups(
        self,
        integration: UserIntegration,
        access_token: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cursor = self._cursor_epoch(integration, _MEASURE_CURSOR_KEY)
        form: dict[str, str] = {"category": "1", "limit": str(_PAGE_SIZE)}
        if cursor is not None:
            form["lastupdate"] = str(cursor)
        else:
            form["startdate"] = str(self._window_start_epoch(config))
            form["enddate"] = str(int(datetime.now(UTC).timestamp()))

        accepted: list[dict[str, Any]] = []
        rejected: dict[str, int] = {}
        latest = cursor or 0
        for _page in range(_MAX_PAGES):
            body = await oauth.fetch_measuregrps(self._http_client, access_token, form)
            groups = body.get("measuregrps")
            if not isinstance(groups, list):
                break
            for grp in groups:
                hostile = measuregrp_is_hostile(grp)
                if hostile is not None:
                    rejected[hostile] = rejected.get(hostile, 0) + 1
                    continue
                observations, counters = measuregrp_to_observations(
                    grp, patient_id=integration.patient_id
                )
                for key, count in counters.items():
                    if count:
                        rejected[key] = rejected.get(key, 0) + count
                accepted.extend(observations)
                created = group_created_epoch(grp)
                if created is not None and created > latest:
                    latest = created
            if not body.get("more"):
                break
            offset = body.get("offset")
            form["offset"] = str(int(offset) if isinstance(offset, (int, float)) else _PAGE_SIZE)

        if latest > (cursor or 0):
            self.set_cursor(
                integration,
                IntegrationSyncStream.TELEMETRY,
                str(latest),
                key=_MEASURE_CURSOR_KEY,
            )
        if rejected:
            await self.log_debug_payload(
                integration,
                "Withings measure pull — rejected measures",
                {"rejected": rejected},
                level="warning",
            )
        await self.log_debug_payload(
            integration,
            "Withings measure pull",
            {
                "accepted": len(accepted),
                "rejected": rejected,
                "cursor_key": _MEASURE_CURSOR_KEY,
                "stream": IntegrationSyncStream.TELEMETRY.value,
                "latest": latest or None,
            },
        )
        return accepted

    async def _pull_activity(
        self,
        integration: UserIntegration,
        access_token: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cursor = self._cursor_epoch(integration, _ACTIVITY_CURSOR_KEY)
        start, end = self._window_bounds(config, cursor)
        form: dict[str, str] = {
            "startdate": str(start),
            "enddate": str(end),
            "offset": "0",
        }
        accepted: list[dict[str, Any]] = []
        rejected: dict[str, int] = {}
        counters: dict[str, int] = {}
        latest = cursor or 0
        for _page in range(_MAX_PAGES):
            body = await oauth.fetch_activity(self._http_client, access_token, form)
            records = body.get("activities")
            if records is None:
                break
            if not isinstance(records, list):
                raise ExtensionError(
                    "protocol", "Withings activity pull returned non-list activities"
                )
            for record in records:
                hostile = record_is_hostile(record)
                if hostile is not None:
                    rejected[hostile] = rejected.get(hostile, 0) + 1
                    continue
                observations, record_counters = activity_record_to_observations(
                    record, patient_id=integration.patient_id
                )
                _merge_counts(counters, record_counters)
                accepted.extend(observations)
                seen = epoch_field(record, "date", "startdate", "enddate")
                if seen is not None and seen > latest:
                    latest = seen
            if not body.get("more"):
                break
            offset = body.get("offset")
            form["offset"] = str(
                int(offset)
                if isinstance(offset, (int, float)) and not isinstance(offset, bool)
                else _PAGE_SIZE
            )

        if latest > (cursor or 0):
            self.set_cursor(
                integration,
                IntegrationSyncStream.TELEMETRY,
                str(latest),
                key=_ACTIVITY_CURSOR_KEY,
            )
        if rejected or counters.get("bad_fields"):
            await self.log_debug_payload(
                integration,
                "Withings activity pull — rejected records",
                {"rejected": rejected, "counters": counters},
                level="warning",
            )
        await self.log_debug_payload(
            integration,
            "Withings activity pull",
            {
                "accepted": len(accepted),
                "rejected": rejected,
                "counters": counters,
                "cursor_key": _ACTIVITY_CURSOR_KEY,
                "stream": IntegrationSyncStream.TELEMETRY.value,
                "latest": latest or None,
            },
        )
        return accepted

    async def _pull_sleep(
        self,
        integration: UserIntegration,
        access_token: str,
        config: dict[str, Any],
    ) -> list[dict[str, Any]]:
        cursor = self._cursor_epoch(integration, _SLEEP_CURSOR_KEY)
        start, end = self._window_bounds(config, cursor)
        accepted: list[dict[str, Any]] = []
        rejected: dict[str, int] = {}
        counters: dict[str, int] = {}
        latest = cursor or 0

        form: dict[str, str] = {
            "startdate": str(start),
            "enddate": str(end),
            "data_fields": "hr,rr",
            "offset": "0",
        }
        for _page in range(_MAX_PAGES):
            body = await oauth.fetch_sleep_summary(self._http_client, access_token, form)
            records = body.get("series")
            if records is None:
                break
            if not isinstance(records, list):
                raise ExtensionError(
                    "protocol", "Withings sleep summary pull returned non-list series"
                )
            for record in records:
                hostile = record_is_hostile(record)
                if hostile is not None:
                    rejected[hostile] = rejected.get(hostile, 0) + 1
                    continue
                observations, record_counters = sleep_summary_to_observations(
                    record, patient_id=integration.patient_id
                )
                _merge_counts(counters, record_counters)
                accepted.extend(observations)
                seen = epoch_field(record, "enddate", "date", "startdate")
                if seen is not None and seen > latest:
                    latest = seen
            if not body.get("more"):
                break
            offset = body.get("offset")
            form["offset"] = str(
                int(offset)
                if isinstance(offset, (int, float)) and not isinstance(offset, bool)
                else _PAGE_SIZE
            )

        form = {
            "startdate": str(start),
            "enddate": str(end),
            "data_fields": "hr,rr",
            "offset": "0",
        }
        for _page in range(_MAX_PAGES):
            body = await oauth.fetch_sleep_series(self._http_client, access_token, form)
            records = body.get("series")
            if records is None:
                break
            if not isinstance(records, list):
                raise ExtensionError(
                    "protocol", "Withings sleep series pull returned non-list series"
                )
            for record in records:
                hostile = record_is_hostile(record)
                if hostile is not None:
                    rejected[hostile] = rejected.get(hostile, 0) + 1
                    continue
                observations, record_counters = sleep_series_record_to_observations(
                    record, patient_id=integration.patient_id
                )
                _merge_counts(counters, record_counters)
                accepted.extend(observations)
                seen = epoch_field(record, "enddate", "startdate", "date")
                if seen is not None and seen > latest:
                    latest = seen
            if not body.get("more"):
                break
            offset = body.get("offset")
            form["offset"] = str(
                int(offset)
                if isinstance(offset, (int, float)) and not isinstance(offset, bool)
                else _PAGE_SIZE
            )

        if latest > (cursor or 0):
            self.set_cursor(
                integration,
                IntegrationSyncStream.TELEMETRY,
                str(latest),
                key=_SLEEP_CURSOR_KEY,
            )
        if rejected or counters.get("bad_fields"):
            await self.log_debug_payload(
                integration,
                "Withings sleep pull — rejected records",
                {"rejected": rejected, "counters": counters},
                level="warning",
            )
        await self.log_debug_payload(
            integration,
            "Withings sleep pull",
            {
                "accepted": len(accepted),
                "rejected": rejected,
                "counters": counters,
                "cursor_key": _SLEEP_CURSOR_KEY,
                "stream": IntegrationSyncStream.TELEMETRY.value,
                "latest": latest or None,
            },
        )
        return accepted

    @staticmethod
    def _parse_effective(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        cleaned = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            return datetime.fromisoformat(cleaned)
        except ValueError:
            return None

    def _fhir_observation_payload(
        self, fhir_obs: dict[str, Any], integration: UserIntegration
    ) -> Any | None:
        vcc = fhir_obs.get("valueCodeableConcept")
        if isinstance(vcc, dict):
            code = fhir_obs.get("code")
            effective = self._parse_effective(fhir_obs.get("effectiveDateTime"))
            if not isinstance(code, dict) or effective is None:
                return None
            source_id = fhir_obs.get("id")
            kwargs: dict[str, Any] = {
                "tenant_id": integration.tenant_id,
                "status": (fhir_obs.get("status") or "final").lower(),
                "code": code,
                "subject": {"reference": f"Patient/{integration.patient_id}"},
                "effective_datetime": effective,
                "value_codeable_concept": vcc,
            }
            if isinstance(source_id, str) and source_id:
                kwargs["external_id"] = source_id[:255]
            try:
                from app.schemas.fhir.observation import ObservationCreate

                return ObservationCreate(**kwargs)
            except Exception as map_err:
                logger.debug("sleep categorical map failed for %s: %s", integration.id, map_err)
                return None
        from app.extensions.sdk.fhir import fhir_observation_to_create

        try:
            return fhir_observation_to_create(
                fhir_obs,
                tenant_id=integration.tenant_id,
                patient_id=integration.patient_id,
            )
        except Exception as map_err:
            logger.debug("measure map failed for %s: %s", integration.id, map_err)
            return None

    def _payloads_from_fhir(
        self, fhir_observations: list[dict[str, Any]], integration: UserIntegration
    ) -> list[Any]:
        out = []
        for fhir_obs in fhir_observations:
            payload = self._fhir_observation_payload(fhir_obs, integration)
            if payload is not None:
                out.append(payload)
        return out

    def _cursor_epoch(self, integration: UserIntegration, key: str) -> int | None:
        saved = self.get_cursor(integration, IntegrationSyncStream.TELEMETRY, key=key)
        if saved in (None, ""):
            return None
        try:
            return int(saved)
        except (TypeError, ValueError):
            return None

    def _initial_cursor(self, integration: UserIntegration) -> int | None:
        """The measure cursor: the saved ``created`` floor, or ``None`` on
        first sync (the window form applies)."""
        return self._cursor_epoch(integration, _MEASURE_CURSOR_KEY)

    def _window_bounds(self, config: dict[str, Any], cursor: int | None) -> tuple[int, int]:
        now = int(datetime.now(UTC).timestamp())
        if cursor is not None:
            return cursor, now
        return self._window_start_epoch(config), now

    def _window_start_epoch(self, config: dict) -> int:
        days = config.get("initial_window_days")
        if not isinstance(days, int) or days < 1:
            days = _DEFAULT_WINDOW_DAYS
        return int((datetime.now(UTC) - timedelta(days=days)).timestamp())

    # ------------------------------------------------------------- actions

    def get_custom_actions(self) -> list[dict[str, str]]:
        return [
            {"id": "check_connection", "label": "Check Connection", "style": "default"},
            {"id": "reset_cursors", "label": "Reset Cursors", "style": "warning"},
        ]

    async def execute_custom_action(
        self, integration: UserIntegration, action_id: str, **kwargs
    ) -> dict[str, Any]:
        if action_id == "check_connection":
            return await self._action_check_connection(integration)
        if action_id == "reset_cursors":
            return await self._action_reset_cursors(integration)
        raise NotImplementedError(f"Action '{action_id}' is not implemented by {self.domain}.")

    async def _action_check_connection(self, integration: UserIntegration) -> dict[str, Any]:
        """Validate config → credential → live token → Withings reachability,
        in that order, failing closed on the first broken layer."""
        config = self._config(integration)
        client_id = (config.get("withings_client_id") or "").strip()
        if not client_id:
            return action_result(
                message="Instance has no withings_client_id configured.",
                results=[kv_block("Config", {"client_id": None})],
            )
        try:
            access_token = await self._live_token(integration)
        except CredentialError as e:
            return action_result(
                message="Credential check failed — reconnect Withings.",
                results=[kv_block("Credential", {"error": str(e)})],
            )
        try:
            body = await oauth.fetch_measuregrps(
                self._http_client,
                access_token,
                {
                    "category": "1",
                    "startdate": str(int((datetime.now(UTC) - timedelta(days=1)).timestamp())),
                    "enddate": str(int(datetime.now(UTC).timestamp())),
                    "limit": "1",
                },
            )
        except ExtensionError as e:
            return action_result(
                message="Withings is not reachable (or refused the request).",
                results=[kv_block("Connection", {"error": e.detail})],
            )
        binding = config.get("withings_userid")
        scopes = await self._granted_scopes(integration)
        pulls = [
            "measure (weight, body composition, blood pressure, heart rate, SpO2, temperature)"
        ]
        if _ACTIVITY_SCOPE in scopes:
            pulls.extend(
                [
                    "activity (steps, distance, calories, heart rate)",
                    "sleep (sleep duration, sleep heart rate / respiratory rate, sleep stages)",
                ]
            )
        else:
            pulls.append(
                f"activity + sleep: not authorized — re-run Authorize to grant {_ACTIVITY_SCOPE}"
            )
        return action_result(
            message="Connection OK — credential accepted and Withings answered.",
            results=[
                kv_block(
                    "Connection",
                    {
                        "client_id": client_id,
                        "withings_user": binding or "unknown",
                        "withings_scope": config.get("withings_scope") or "unknown",
                        "groups_in_window": len(body.get("measuregrps") or []),
                    },
                ),
                list_block("Pulls", pulls),
            ],
        )

    async def _action_reset_cursors(self, integration: UserIntegration) -> dict[str, Any]:
        from app.services.integration.integration_sync_state import clear_all

        cleared = clear_all(integration)
        return action_result(
            message="Cursors reset — the next sync re-pulls the full window.",
            results=[kv_block("Cleared", {"cursors": cleared})],
        )
