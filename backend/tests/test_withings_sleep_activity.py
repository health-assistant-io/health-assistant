"""Withings 1.1.0 — sleep and activity series (plan 20 W3).

Pins the Withings connector's sleep + activity additions on a fixture
Withings API (``httpx.MockTransport``) and pure mapper tests:

* manifest 1.0.0 → 1.1.0 with the sleep/activity description and unchanged
  ``sync`` + ``secrets`` capabilities / ``observation`` data class;
* activity summary mapping (steps, distance, calories, total calories,
  heart-rate average) with canonical units, existing catalog codes and stable
  ``external_id`` per emitted row;
* sleep summary mapping (duration seconds → hours, sleep HR / respiratory
  rate averages) and sleep-series stages mapped to the seeded ``sleep-stage``
  STATE biomarker (AWAKE/LIGHT/DEEP/REM);
* per-stream ``integration_sync_state`` cursors (``activity``, ``sleep``),
  bounded configured initial window, bounded pagination and typed error
  mapping (``auth`` / ``rate-limited`` / ``protocol`` / ``provider`` /
  ``unreachable``);
* the 1.0.0 → 1.1.0 upgrade path: a legacy instance with only the
  ``user.metrics`` grant keeps its config + sealed ``oauth2`` credential and
  keeps pulling measures with zero sleep/activity calls and no re-consent;
* no migration references the connector (connectors stay extensions + rows).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.withings import oauth
from app.extensions.builtin.withings.mappers import (
    CUSTOM_BIOMARKER_SYSTEM,
    CUSTOM_STATE_SYSTEM,
    activity_record_to_observations,
    record_is_hostile,
    sleep_series_record_to_observations,
    sleep_summary_to_observations,
)
from app.extensions.errors import ExtensionError
from app.models.fhir import Observation
from app.models.telemetry_model import TelemetryDataModel, TelemetryDeviceModel
from app.services.integration.integration_sync_state import flush as flush_cursors
from app.services.integration.integration_sync_state import hydrate as hydrate_cursors
from app.services.integration.integration_sync_state import stream_health
from tests.test_withings_connector import (
    CLIENT_ID,
    CLIENT_SECRET,
    _count,
    _load_integration,
    _load_integration_in,
    _make_identity,
    _provider,
    _run_sync,
    _seal_oauth_slot,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_VERSIONS = BACKEND_DIR / "alembic" / "versions"
FULL_SCOPE = "user.metrics,user.activity"
LEGACY_SCOPE = "user.metrics"


def _epoch(*args) -> int:
    return int(datetime(*args, tzinfo=UTC).timestamp())


def _config(scope: str | None = FULL_SCOPE, *, window: int = 90) -> dict:
    config = {
        "withings_client_id": CLIENT_ID,
        "initial_window_days": window,
        "sync_interval": 60,
    }
    if scope is not None:
        config["withings_scope"] = scope
    return config


@pytest.fixture(autouse=True)
def _synthetic_dns(monkeypatch):
    from app.extensions import polite_http

    monkeypatch.setattr(polite_http, "_default_resolver", lambda host: ["93.184.216.34"])


@pytest.fixture(autouse=True)
def _registry_manifests():
    from app.extensions.registry import integration_registry

    if integration_registry.get_manifest("withings") is None:
        integration_registry._load_manifests()
    assert integration_registry.has_capability("withings", "sync")
    return integration_registry


async def _seed_catalog() -> None:
    from app.services.seed.service import SeedService
    from tests.seed_utils import seed_with_commit

    await seed_with_commit(SeedService().seed_biomarker_states)
    stats = await seed_with_commit(SeedService().seed_default_catalog)
    assert stats["errors"] == 0, stats


# ---------------------------------------------------------------------------
# Fixture Withings API (measure + activity + sleep)
# ---------------------------------------------------------------------------


def _token_body(**overrides) -> dict:
    body = {
        "userid": 363,
        "access_token": "access-token-1",
        "refresh_token": "refresh-token-1",
        "scope": FULL_SCOPE,
        "expires_in": 10800,
        "token_type": "Bearer",
    }
    body.update(overrides)
    return body


def _measure_body(grps: list[dict], *, more: bool = False, offset: int = 0) -> dict:
    return {"status": 0, "body": {"measuregrps": grps, "more": more, "offset": offset}}


def _activity_body(activities: list, *, more: bool = False, offset: int = 0) -> dict:
    return {"status": 0, "body": {"activities": activities, "more": more, "offset": offset}}


def _sleep_body(series: list, *, more: bool = False, offset: int = 0) -> dict:
    return {"status": 0, "body": {"series": series, "more": more, "offset": offset}}


def _fixture_server(
    calls: list | None = None,
    *,
    measure_body: dict | None = None,
    activity_bodies: list[dict] | None = None,
    sleep_summary_bodies: list[dict] | None = None,
    sleep_series_bodies: list[dict] | None = None,
) -> httpx.AsyncClient:
    """Mock Withings endpoints; each queue returns its responses in order
    (then an empty success envelope). Calls are recorded as ``(path, form)``
    with the parsed form including ``action`` where present."""

    measure = measure_body or _measure_body([])
    activity_queue = list(activity_bodies or [_activity_body([])])
    summary_queue = list(sleep_summary_bodies or [_sleep_body([])])
    series_queue = list(sleep_series_bodies or [_sleep_body([])])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        form = parse_qs(request.content.decode("utf-8")) if request.content else {}
        if calls is not None:
            calls.append((path, form))
        if path == "/v2/oauth2":
            return httpx.Response(200, json={"status": 0, "body": _token_body()})
        if path == "/measure":
            return httpx.Response(200, json=measure)
        if path == "/v2/measure":
            if activity_queue:
                return httpx.Response(200, json=activity_queue.pop(0))
            return httpx.Response(200, json=_activity_body([]))
        if path == "/v2/sleep":
            action = (form.get("action") or [""])[0]
            if action == "getsummary":
                if summary_queue:
                    return httpx.Response(200, json=summary_queue.pop(0))
                return httpx.Response(200, json=_sleep_body([]))
            if action == "get":
                if series_queue:
                    return httpx.Response(200, json=series_queue.pop(0))
                return httpx.Response(200, json=_sleep_body([]))
        return httpx.Response(404, json={"status": 2555})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _activity_record(date: int, **overrides) -> dict:
    record = {
        "date": date,
        "timezone": "Europe/Paris",
        "steps": 4321,
        "distance": 3200.5,
        "calories": 350,
        "totalcalories": 1800,
        "hr_average": 72,
        "hr_min": 55,
        "hr_max": 130,
        "elevation": 12,
        "active": 3600,
    }
    record.update(overrides)
    return record


def _sleep_summary_record(start: int, end: int, **overrides) -> dict:
    record = {
        "date": end,
        "startdate": start,
        "enddate": end,
        "timezone": "Europe/Paris",
        "data": {
            "sleep_state": {
                "total_sleep_time": 25200,
                "sleep_score": 80,
                "wakeup_count": 2,
            },
            "sleep_hr": {"min": 48, "max": 70, "avg": 58},
            "sleep_rr": {"min": 11, "max": 17, "avg": 14},
        },
    }
    record.update(overrides)
    return record


def _sleep_series_record(start: int, end: int, state, **overrides) -> dict:
    record = {"startdate": start, "enddate": end, "state": state}
    record.update(overrides)
    return record


async def _make_integration(config: dict):
    _tenant, _patient, integration_id = await _make_identity(config)
    return await _load_integration(integration_id)


# ---------------------------------------------------------------------------
# Manifest / migration contract
# ---------------------------------------------------------------------------


def test_manifest_bumped_with_sleep_and_activity_description(_registry_manifests):
    manifest = _registry_manifests.get_manifest("withings")
    assert manifest["version"] == "1.1.0"
    assert "sleep" in manifest["description"].lower()
    assert "activity" in manifest["description"].lower()
    assert "not wired yet" not in manifest["description"].lower()
    assert manifest["i18n"]["locales"]["en"]["summary"].lower().find("sleep") >= 0
    assert _registry_manifests.has_capability("withings", "sync")
    assert _registry_manifests.has_capability("withings", "secrets")
    assert not _registry_manifests.has_capability("withings", "push")
    assert _registry_manifests.declared_data_classes("withings") == frozenset({"observation"})


def test_no_migration_references_connector_names():
    hits = []
    for revision in sorted(ALEMBIC_VERSIONS.glob("*.py")):
        if "withings" in revision.read_text(encoding="utf-8").lower():
            hits.append(revision.name)
    assert hits == []


# ---------------------------------------------------------------------------
# Pure mappers
# ---------------------------------------------------------------------------


def test_activity_mapper_maps_fields_units_and_stable_ids():
    date = _epoch(2026, 12, 18, 0, 0, 0)
    record = _activity_record(date)
    first, counters = activity_record_to_observations(record, patient_id="pt-1")
    second, _ = activity_record_to_observations(record, patient_id="pt-1")
    assert first == second
    assert counters == {"bad_records": 0, "bad_fields": 0, "ignored_fields": 4}

    by_text = {obs["code"]["text"]: obs for obs in first}
    assert set(by_text) == {
        "Number of steps",
        "Distance",
        "Calories Burned",
        "Total Calories",
        "Heart rate",
    }
    steps = by_text["Number of steps"]
    assert steps["code"]["coding"][0]["system"] == "http://loinc.org"
    assert steps["code"]["coding"][0]["code"] == "41950-7"
    assert steps["valueQuantity"] == {
        "value": 4321.0,
        "unit": "count",
        "system": "http://unitsofmeasure.org",
        "code": "count",
    }
    assert steps["id"] == f"withings-activity-{date}:steps"
    assert steps["effectiveDateTime"] == datetime.fromtimestamp(date, tz=UTC).isoformat()

    distance = by_text["Distance"]
    assert distance["code"]["coding"][0] == {
        "system": CUSTOM_BIOMARKER_SYSTEM,
        "code": "distance",
        "display": "Distance",
    }
    assert distance["valueQuantity"]["unit"] == "m"
    assert distance["valueQuantity"]["value"] == 3200.5

    calories = by_text["Calories Burned"]
    assert calories["code"]["coding"][0]["code"] == "41979-6"
    assert calories["valueQuantity"]["unit"] == "kcal"
    assert calories["valueQuantity"]["value"] == 350.0

    total = by_text["Total Calories"]
    assert total["code"]["coding"][0]["code"] == "total-calories"
    assert total["valueQuantity"]["value"] == 1800.0

    hr = by_text["Heart rate"]
    assert hr["code"]["coding"][0]["code"] == "8867-4"
    assert hr["valueQuantity"]["value"] == 72.0
    assert hr["valueQuantity"]["unit"] == "bpm"
    assert hr["id"] == f"withings-activity-{date}:hr_average"


def test_activity_mapper_rejects_bad_fields_and_dates():
    date = _epoch(2026, 12, 18, 0, 0, 0)
    observations, counters = activity_record_to_observations(
        {"date": date, "steps": "many", "distance": float("nan")},
        patient_id="pt-1",
    )
    assert observations == []
    assert counters["bad_fields"] == 2
    observations, counters = activity_record_to_observations(
        {"date": "not-an-epoch", "steps": 10}, patient_id="pt-1"
    )
    assert observations == [] and counters["bad_records"] == 1


def test_sleep_summary_mapper_maps_duration_hr_and_rr():
    start = _epoch(2026, 12, 17, 23, 0, 0)
    end = _epoch(2026, 12, 18, 7, 0, 0)
    record = _sleep_summary_record(start, end)
    observations, counters = sleep_summary_to_observations(record, patient_id="pt-1")
    by_text = {obs["code"]["text"]: obs for obs in observations}
    assert set(by_text) == {"Sleep duration", "Heart rate", "Respiratory rate"}
    duration = by_text["Sleep duration"]
    assert duration["code"]["coding"][0]["code"] == "93832-4"
    assert duration["valueQuantity"]["value"] == 7.0
    assert duration["valueQuantity"]["unit"] == "h"
    assert duration["id"] == f"withings-sleep-{start}-{end}:duration"
    hr = by_text["Heart rate"]
    assert hr["valueQuantity"]["value"] == 58.0
    assert hr["valueQuantity"]["unit"] == "bpm"
    rr = by_text["Respiratory rate"]
    assert rr["code"]["coding"][0]["code"] == "9279-1"
    assert rr["valueQuantity"]["value"] == 14.0
    assert rr["valueQuantity"]["unit"] == "breaths/min"
    assert rr["valueQuantity"]["code"] == "{breaths}/min"
    assert counters["bad_records"] == 0 and counters["bad_fields"] == 0
    assert counters["ignored_fields"] == 6

    empty, bad_counters = sleep_summary_to_observations(
        {"date": "bad", "data": {}}, patient_id="pt-1"
    )
    assert empty == [] and bad_counters["bad_records"] == 1


def test_sleep_series_mapper_maps_states_to_sleep_stage_biomarker():
    start = _epoch(2026, 12, 17, 23, 30, 0)
    end = _epoch(2026, 12, 18, 0, 0, 0)
    expected = {
        0: ("AWAKE", "Awake"),
        1: ("LIGHT", "Light sleep"),
        2: ("DEEP", "Deep sleep"),
        3: ("REM", "REM sleep"),
    }
    for state, (code, display) in expected.items():
        observations, counters = sleep_series_record_to_observations(
            _sleep_series_record(start, end, state), patient_id="pt-1"
        )
        assert len(observations) == 1
        obs = observations[0]
        assert obs["id"] == f"withings-sleep-series-{start}-{end}:stage"
        assert obs["code"]["text"] == "Sleep Stage"
        assert obs["code"]["coding"][0] == {
            "system": CUSTOM_BIOMARKER_SYSTEM,
            "code": "ha-sleep-stage",
            "display": "Sleep Stage",
        }
        assert obs["valueCodeableConcept"]["coding"][0] == {
            "system": CUSTOM_STATE_SYSTEM,
            "code": code,
            "display": display,
        }
        assert obs["effectiveDateTime"] == datetime.fromtimestamp(start, tz=UTC).isoformat()
        assert counters == {
            "bad_records": 0,
            "bad_fields": 0,
            "unknown_state": 0,
            "ignored_fields": 0,
        }

    observations, counters = sleep_series_record_to_observations(
        _sleep_series_record(start, end, 1, hr=61, rr=15), patient_id="pt-1"
    )
    by_text = {obs["code"]["text"]: obs for obs in observations}
    assert set(by_text) == {"Sleep Stage", "Heart rate", "Respiratory rate"}
    assert by_text["Heart rate"]["valueQuantity"]["value"] == 61.0
    assert by_text["Heart rate"]["id"] == f"withings-sleep-series-{start}-{end}:hr"
    assert by_text["Respiratory rate"]["valueQuantity"]["value"] == 15.0
    assert counters["ignored_fields"] == 0

    observations, counters = sleep_series_record_to_observations(
        _sleep_series_record(start, end, 9), patient_id="pt-1"
    )
    assert observations == [] and counters["unknown_state"] == 1


def test_record_hostility_is_typed():
    assert record_is_hostile("nope") == "wrong_type"
    assert record_is_hostile(None) == "wrong_type"
    assert record_is_hostile({"huge": "x" * 450_000}) == "oversized"
    assert record_is_hostile({"date": 1}) is None


# ---------------------------------------------------------------------------
# OAuth endpoints + typed error mapping
# ---------------------------------------------------------------------------


def _envelope_client(responses: list[httpx.Response], calls: list | None = None):
    response_queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8"))
        if calls is not None:
            calls.append((request.url.path, form, request.headers.get("authorization")))
        if response_queue:
            return response_queue.pop(0)
        return httpx.Response(200, json={"status": 0, "body": {}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_activity_and_sleep_endpoints_post_expected_actions():
    calls: list = []
    client = _envelope_client(
        [
            httpx.Response(200, json=_activity_body([])),
            httpx.Response(200, json=_sleep_body([])),
            httpx.Response(200, json=_sleep_body([])),
        ],
        calls,
    )
    assert await oauth.fetch_activity(
        client, "tok", {"startdate": "1", "enddate": "2", "offset": "0"}
    ) == {"activities": [], "more": False, "offset": 0}
    assert await oauth.fetch_sleep_summary(
        client, "tok", {"startdate": "1", "enddate": "2", "offset": "0"}
    ) == {"series": [], "more": False, "offset": 0}
    assert await oauth.fetch_sleep_series(
        client, "tok", {"startdate": "1", "enddate": "2", "offset": "0"}
    ) == {"series": [], "more": False, "offset": 0}

    assert [(path, form["action"]) for path, form, _auth in calls] == [
        ("/v2/measure", ["getactivity"]),
        ("/v2/sleep", ["getsummary"]),
        ("/v2/sleep", ["get"]),
    ]
    for _path, form, auth in calls:
        assert form["startdate"] == ["1"] and form["enddate"] == ["2"]
        assert auth == "Bearer tok"
    await client.aclose()


@pytest.mark.asyncio
async def test_data_endpoint_typed_errors_and_empty_status():
    for status, expected_code in (
        (601, "rate-limited"),
        (343, "auth"),
        (283, "auth"),
        (2555, "protocol"),
    ):
        client = _envelope_client([httpx.Response(200, json={"status": status, "body": {}})])
        with pytest.raises(ExtensionError) as exc_info:
            await oauth.fetch_activity(client, "tok", {})
        assert exc_info.value.code == expected_code, status
        await client.aclose()

    empty = _envelope_client([httpx.Response(200, json={"status": 100, "body": {}})])
    assert await oauth.fetch_sleep_summary(empty, "tok", {}) == {}
    await empty.aclose()

    bad_json = _envelope_client([httpx.Response(200, content=b"not-json")])
    with pytest.raises(ExtensionError) as exc_info:
        await oauth.fetch_sleep_series(bad_json, "tok", {})
    assert exc_info.value.code == "protocol"
    await bad_json.aclose()

    http_400 = _envelope_client([httpx.Response(400, json={"status": 2555})])
    with pytest.raises(ExtensionError) as exc_info:
        await oauth.fetch_activity(http_400, "tok", {})
    assert exc_info.value.code == "protocol"
    await http_400.aclose()


@pytest.mark.asyncio
async def test_http_auth_rate_limit_provider_and_unreachable_mapping(monkeypatch):
    monkeypatch.setattr("app.extensions.runtime.http.asyncio.sleep", AsyncMock(return_value=None))
    for status, expected_code in ((401, "auth"), (429, "rate-limited"), (503, "provider")):
        client = _envelope_client([httpx.Response(status, json={})] * 5)
        with pytest.raises(ExtensionError) as exc_info:
            await oauth.fetch_activity(client, "tok", {})
        assert exc_info.value.code == expected_code, status
        await client.aclose()

    def boom(_request):
        raise httpx.ConnectError("boom")

    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    with pytest.raises(ExtensionError) as exc_info:
        await oauth.fetch_activity(client, "tok", {})
    assert exc_info.value.code == "unreachable"
    await client.aclose()


@pytest.mark.asyncio
async def test_authorize_url_requests_activity_scope():
    url = oauth.build_authorize_url(CLIENT_ID, "https://app.example/cb", "state-1")
    assert "user.metrics" in url and "user.activity" in url


# ---------------------------------------------------------------------------
# End-to-end fixture sync: activity + sleep → ingest funnel
# ---------------------------------------------------------------------------


def _sync_fixture_bodies():
    activity_date = _epoch(2026, 12, 18, 0, 0, 0)
    sleep_start = _epoch(2026, 12, 17, 23, 0, 0)
    sleep_end = _epoch(2026, 12, 18, 7, 0, 0)
    stage_start = _epoch(2026, 12, 17, 23, 30, 0)
    activity = _activity_body([_activity_record(activity_date), "hostile-not-a-record"])
    summary = _sleep_body([_sleep_summary_record(sleep_start, sleep_end)])
    stages = _sleep_body(
        [
            _sleep_series_record(stage_start, stage_start + 600, 0),
            _sleep_series_record(stage_start + 600, stage_start + 1800, 1, hr=61, rr=15),
            _sleep_series_record(stage_start + 1800, stage_start + 3600, 2),
            _sleep_series_record(stage_start + 3600, stage_start + 5400, 3),
            _sleep_series_record(stage_start + 5400, stage_start + 6000, 9),
        ]
    )
    return activity_date, sleep_end, activity, summary, stages


@pytest.mark.asyncio
async def test_sync_pulls_activity_and_sleep_into_catalog_codes_and_cursors():
    await _seed_catalog()
    integration = await _make_integration(_config())
    await _seal_oauth_slot(integration, access_expires_at=_live_slot())
    activity_date, sleep_end, activity, summary, stages = _sync_fixture_bodies()
    calls: list = []
    client = _fixture_server(
        calls,
        activity_bodies=[activity],
        sleep_summary_bodies=[summary],
        sleep_series_bodies=[stages],
    )

    result = await _run_sync(integration, client)
    assert result.status == "success"
    assert result.telemetry_persisted == 3, "activity HR, sleep HR + series HR"
    assert result.fhir_persisted == 11, "steps, distance, calories, totals, sleep + stages"

    paths = [path for path, _form in calls]
    assert "/v2/measure" in paths and "/v2/sleep" in paths

    async with AsyncSessionLocal() as db:
        observations = (
            (
                await db.execute(
                    select(Observation).where(Observation.tenant_id == integration.tenant_id)
                )
            )
            .scalars()
            .all()
        )
        by_text = {}
        for obs in observations:
            text = obs.code.get("text")
            by_text.setdefault(text, []).append(obs)

        assert len(by_text["Sleep Stage"]) == 4
        for obs in by_text["Sleep Stage"]:
            assert obs.biomarker is not None and obs.biomarker.slug == "sleep-stage"
            assert obs.biomarker.value_type.value == "state"
            coding = obs.value_codeable_concept["coding"][0]
            assert coding["system"] == CUSTOM_STATE_SYSTEM
            assert coding["code"] in {"AWAKE", "LIGHT", "DEEP", "REM"}
        assert {o.value_codeable_concept["coding"][0]["code"] for o in by_text["Sleep Stage"]} == {
            "AWAKE",
            "LIGHT",
            "DEEP",
            "REM",
        }

        duration = by_text["Sleep duration"][0]
        assert duration.biomarker is not None
        assert duration.value_quantity["value"] == 7.0
        assert duration.value_quantity["unit"] == "h"
        assert duration.external_id.endswith(":duration")

        steps = by_text["Number of steps"][0]
        assert steps.value_quantity["value"] == 4321.0
        assert steps.value_quantity["unit"] == "count"
        assert steps.external_id == f"withings-activity-{activity_date}:steps"
        distance = by_text["Distance"][0]
        assert distance.value_quantity["value"] == 3200.5
        assert distance.value_quantity["unit"] == "m"
        assert distance.code["coding"][0] == {
            "system": CUSTOM_BIOMARKER_SYSTEM,
            "code": "distance",
            "display": "Distance",
        }
        calories = by_text["Calories Burned"][0]
        assert calories.value_quantity["value"] == 350.0
        total = by_text["Total Calories"][0]
        assert total.value_quantity["value"] == 1800.0
        rr = by_text["Respiratory rate"]
        assert len(rr) == 2, "sleep summary RR + one series interval RR"
        assert {r.value_quantity["value"] for r in rr} == {14.0, 15.0}

        telemetry = (
            (
                await db.execute(
                    select(TelemetryDataModel).where(
                        TelemetryDataModel.tenant_id == integration.tenant_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [t.slug for t in telemetry].count("heart-rate") == 3
        assert {t.value for t in telemetry} == {72.0, 58.0, 61.0}
        assert all(t.unit == "bpm" for t in telemetry)
        devices = (
            (
                await db.execute(
                    select(TelemetryDeviceModel).where(
                        TelemetryDeviceModel.tenant_id == integration.tenant_id
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(devices) == 1 and devices[0].source == "withings"

        fresh = await _load_integration_in(db, integration.id)
        await hydrate_cursors(db, fresh)
        health = {(row["stream"], row["cursor_key"]): row for row in await stream_health(db, fresh)}
        assert health[("telemetry", "activity")]["cursor_value"] == str(activity_date)
        assert health[("telemetry", "sleep")]["cursor_value"] == str(sleep_end)

        counts = {
            "obs": await _count(db, Observation, integration.tenant_id),
            "telemetry": await _count(db, TelemetryDataModel, integration.tenant_id),
        }

    # Replay the same fixture: cursor-scoped + external_id/natural-key dedup.
    replay_client = _fixture_server(
        calls,
        activity_bodies=[activity],
        sleep_summary_bodies=[summary],
        sleep_series_bodies=[stages],
    )
    replay = await _run_sync(integration, replay_client)
    assert replay.status == "success"
    assert replay.fhir_persisted == 0 and replay.telemetry_persisted == 0
    async with AsyncSessionLocal() as db:
        assert await _count(db, Observation, integration.tenant_id) == counts["obs"]
        assert await _count(db, TelemetryDataModel, integration.tenant_id) == counts["telemetry"]

    activity_forms = [form for path, form in calls if path == "/v2/measure"]
    summary_forms = [
        form for path, form in calls if path == "/v2/sleep" and form.get("action") == ["getsummary"]
    ]
    assert len(activity_forms) == 2 and len(summary_forms) == 2
    assert "startdate" in activity_forms[0] and "lastupdate" not in activity_forms[0]
    assert activity_forms[1]["startdate"] == [str(activity_date)]
    assert summary_forms[1]["startdate"] == [str(sleep_end)]
    assert activity_forms[0]["offset"] == ["0"]
    await client.aclose()
    await replay_client.aclose()


@pytest.mark.asyncio
async def test_pagination_and_configured_initial_window():
    await _seed_catalog()
    integration = await _make_integration(_config(window=7))
    await _seal_oauth_slot(integration, access_expires_at=_live_slot())
    now = datetime.now(UTC)
    d1 = int(
        (now - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )
    d2 = d1 + 86400
    s1 = d2 + 1800
    s2 = d2 + 7200
    calls: list = []
    client = _fixture_server(
        calls,
        activity_bodies=[
            _activity_body([_activity_record(d1, steps=10)], more=True, offset=1),
            _activity_body([_activity_record(d2, steps=20)], more=False, offset=2),
        ],
        sleep_summary_bodies=[
            _sleep_body([_sleep_summary_record(s1 - 3600, s1)], more=True, offset=1),
            _sleep_body([_sleep_summary_record(s2 - 3600, s2)], more=False, offset=2),
        ],
    )

    before = int((datetime.now(UTC) - timedelta(days=7)).timestamp())
    result = await _run_sync(integration, client)
    after = int((datetime.now(UTC) - timedelta(days=7)).timestamp())
    assert result.status == "success"

    activity_forms = [form for path, form in calls if path == "/v2/measure"]
    summary_forms = [
        form for path, form in calls if path == "/v2/sleep" and form.get("action") == ["getsummary"]
    ]
    assert len(activity_forms) == 2
    assert activity_forms[0]["offset"] == ["0"]
    assert activity_forms[1]["offset"] == ["1"]
    assert len(summary_forms) == 2
    assert summary_forms[0]["offset"] == ["0"]
    assert summary_forms[1]["offset"] == ["1"]
    start = int(activity_forms[0]["startdate"][0])
    assert before - 5 <= start <= after + 5, "initial window bounded by initial_window_days"
    assert "lastupdate" not in activity_forms[0]
    assert int(activity_forms[0]["enddate"][0]) >= int(now.timestamp()) - 5
    assert abs(int(summary_forms[0]["startdate"][0]) - int(activity_forms[0]["startdate"][0])) <= 2

    async with AsyncSessionLocal() as db:
        fresh = await _load_integration_in(db, integration.id)
        await hydrate_cursors(db, fresh)
        health = {(row["stream"], row["cursor_key"]): row for row in await stream_health(db, fresh)}
        assert health[("telemetry", "activity")]["cursor_value"] == str(d2)
        assert health[("telemetry", "sleep")]["cursor_value"] == str(s2)
    await client.aclose()


@pytest.mark.asyncio
async def test_scope_from_credential_payload_enables_new_pulls():
    integration = await _make_integration(_config(scope=None))
    async with AsyncSessionLocal() as db:
        from app.services.integration.integration_credentials import seal_credential

        await seal_credential(
            db,
            integration,
            "oauth2",
            {
                "client_secret": CLIENT_SECRET,
                "access_token": "access-token-1",
                "refresh_token": "refresh-token-1",
                "scope": FULL_SCOPE,
            },
            access_expires_at=datetime.now(UTC) + timedelta(hours=2),
            refresh_expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()
    calls: list = []
    client = _fixture_server(calls)
    result = await _run_sync(integration, client)
    assert result.status == "success"
    paths = [path for path, _form in calls]
    assert "/v2/measure" in paths and "/v2/sleep" in paths
    await client.aclose()


@pytest.mark.asyncio
async def test_activity_rate_limit_fails_typed_and_does_not_advance_cursor():
    integration = await _make_integration(_config())
    await _seal_oauth_slot(integration, access_expires_at=_live_slot())
    calls: list = []
    client = _fixture_server(
        calls,
        activity_bodies=[{"status": 601, "body": {}}],
    )
    result = await _run_sync(integration, client)
    assert result.status == "failed"
    assert result.error_type == "rate-limited"
    async with AsyncSessionLocal() as db:
        fresh = await _load_integration_in(db, integration.id)
        await hydrate_cursors(db, fresh)
        health = {(row["stream"], row["cursor_key"]): row for row in await stream_health(db, fresh)}
    assert (
        health.get(("telemetry", "activity")) is None
        or not health[("telemetry", "activity")]["cursor_value"]
    )
    await client.aclose()


@pytest.mark.asyncio
async def test_activity_pagination_stops_at_the_bounded_page_cap():
    await _seed_catalog()
    integration = await _make_integration(_config())
    await _seal_oauth_slot(integration, access_expires_at=_live_slot())
    calls: list = []
    more_true = [_activity_body([], more=True, offset=0) for _ in range(30)]
    client = _fixture_server(calls, activity_bodies=more_true)
    result = await _run_sync(integration, client)
    assert result.status == "success"
    activity_calls = [path for path, _form in calls if path == "/v2/measure"]
    assert len(activity_calls) == 20, "pagination is bounded by _MAX_PAGES"
    await client.aclose()


@pytest.mark.asyncio
async def test_reset_cursors_clears_activity_and_sleep_streams():
    await _seed_catalog()
    integration = await _make_integration(_config())
    await _seal_oauth_slot(integration, access_expires_at=_live_slot())
    _ignored_activity_date, _ignored_sleep_end, activity, summary, stages = _sync_fixture_bodies()
    client = _fixture_server(
        activity_bodies=[activity],
        sleep_summary_bodies=[summary],
        sleep_series_bodies=[stages],
    )
    await _run_sync(integration, client)

    provider = _provider(client)
    async with AsyncSessionLocal() as db:
        fresh = await _load_integration_in(db, integration.id)
        await hydrate_cursors(db, fresh)
        result = await provider.execute_custom_action(fresh, "reset_cursors")
        assert "Cursors reset" in result["message"]
        await flush_cursors(db, fresh)
        await db.commit()
    async with AsyncSessionLocal() as db:
        fresh = await _load_integration_in(db, integration.id)
        await hydrate_cursors(db, fresh)
        health = {(row["stream"], row["cursor_key"]): row for row in await stream_health(db, fresh)}
        for key in ("activity", "sleep"):
            assert (
                health.get(("telemetry", key)) is None
                or not health[("telemetry", key)]["cursor_value"]
            )
    await client.aclose()


# ---------------------------------------------------------------------------
# 1.0.0 → 1.1.0 existing-instance upgrade path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upgrade_from_1_0_0_keeps_config_and_credential_without_reconsent():
    from app.extensions.builtin.withings.config_flow import WithingsConfigFlow
    from app.services.integration.integration_credentials import read_credential

    old_config = {
        "withings_client_id": CLIENT_ID,
        "withings_userid": "363",
        "withings_scope": LEGACY_SCOPE,
        "initial_window_days": 90,
        "sync_interval": 60,
    }
    integration = await _make_integration(old_config)
    legacy_payload = {
        "client_secret": CLIENT_SECRET,
        "access_token": "legacy-access-token",
        "refresh_token": "legacy-refresh-token",
        "scope": LEGACY_SCOPE,
    }
    async with AsyncSessionLocal() as db:
        from app.services.integration.integration_credentials import seal_credential

        await seal_credential(
            db,
            integration,
            "oauth2",
            legacy_payload,
            access_expires_at=datetime.now(UTC) + timedelta(hours=2),
            refresh_expires_at=datetime.now(UTC) + timedelta(days=30),
        )
        await db.commit()

    created = _epoch(2026, 12, 18, 8, 0, 0)
    calls: list = []
    client = _fixture_server(
        calls,
        measure_body=_measure_body(
            [
                {
                    "grpid": 1,
                    "date": created,
                    "created": created,
                    "category": 1,
                    "measures": [{"value": 7950, "type": 1, "unit": -2}],
                }
            ]
        ),
    )
    result = await _run_sync(integration, client)
    assert result.status == "success"
    assert result.fhir_persisted == 1
    assert [path for path, _form in calls] == ["/measure"], (
        "legacy user.metrics grant keeps pulling measures only — sleep/activity are "
        "never probed without the user.activity scope"
    )

    async with AsyncSessionLocal() as db:
        fresh = await _load_integration_in(db, integration.id)
        assert fresh.user_config == old_config, "no config rewrite or surprise fields"
        assert fresh.status.value != "ERROR"
        payload = await read_credential(db, fresh, "oauth2")
    assert payload == legacy_payload, "sealed credential untouched — no re-consent/rotation"

    flow = WithingsConfigFlow()
    validated = await flow.validate_input(dict(old_config))
    assert validated["withings_client_id"] == CLIENT_ID
    schema = await flow.get_schema()
    props = schema["data_schema"]["properties"]
    assert {"withings_client_id", "withings_client_secret", "initial_window_days"} <= set(props)
    await client.aclose()


def _live_slot() -> datetime:
    return datetime.now(UTC) + timedelta(hours=2)
