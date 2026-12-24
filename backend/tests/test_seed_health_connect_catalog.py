"""W1.0b — catalog coverage for the new Health Connect types.

Pins the seed half of the Android Health Connect expansion:

* every one of the 23 new type slugs exists as a global
  ``BiomarkerDefinition`` with the documented code, coding system, value
  type, unit and (for the categorical types) allowed states;
* re-seeding is idempotent;
* a synthetic bridge `/sync` payload with one record per type produces zero
  ``mapping_gaps`` against the **seed** rows — no tenant-scoped definition is
  auto-created to rescue an unmatched name.

The spec is ``docs/dev/health-connect-type-map.md``.
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.extensions.builtin.health_assistant_bridge.provider import (
    ClientRecord,
    HealthAssistantBridgeProvider,
    SyncPayload,
)
from app.models.biomarker_model import (
    BiomarkerAllowedState,
    BiomarkerDefinition,
    BiomarkerState,
)
from app.models.fhir import Observation
from app.models.tenant_model import TenantModel
from app.models.user_integration import UserIntegration
from app.models.user_model import UserModel
from app.services.integration.integration_ingest import IngestReport
from app.services.seed.service import SeedService
from tests.seed_utils import seed_with_commit

CUSTOM_STATE_SYSTEM = "urn:uuid:health-assistant:custom-state"

# slug: (coding_system, code, display name, value_type, unit, state codes)
EXPECTED: dict[str, tuple[str, str, str, str, str | None, tuple[str, ...] | None]] = {
    "resting-heart-rate": ("loinc", "40443-4", "Resting Heart Rate", "quantity", "bpm", None),
    "hrv-rmssd": (
        "custom",
        "ha-hrv-rmssd",
        "Heart Rate Variability (RMSSD)",
        "quantity",
        "ms",
        None,
    ),
    "vo2-max": ("custom", "ha-vo2-max", "VO2 Max", "quantity", "mL/min/kg", None),
    "sleep-stage": (
        "custom",
        "ha-sleep-stage",
        "Sleep Stage",
        "state",
        None,
        ("AWAKE", "LIGHT", "DEEP", "REM"),
    ),
    "exercise-session": (
        "custom",
        "ha-exercise-session",
        "Exercise Session Type",
        "state",
        None,
        (
            "EXERCISE_WALKING",
            "EXERCISE_RUNNING",
            "EXERCISE_CYCLING",
            "EXERCISE_SWIMMING",
            "EXERCISE_STRENGTH_TRAINING",
            "EXERCISE_YOGA",
            "EXERCISE_HIKING",
            "EXERCISE_DANCING",
            "EXERCISE_ROWING",
            "EXERCISE_ELLIPTICAL",
            "EXERCISE_OTHER",
        ),
    ),
    "exercise-duration": (
        "custom",
        "ha-exercise-duration",
        "Exercise Duration",
        "quantity",
        "min",
        None,
    ),
    "exercise-energy": (
        "custom",
        "ha-exercise-energy",
        "Exercise Energy",
        "quantity",
        "kcal",
        None,
    ),
    "speed": ("custom", "ha-speed", "Speed", "quantity", "m/s", None),
    "power": ("custom", "ha-power", "Power", "quantity", "W", None),
    "floors-climbed": (
        "custom",
        "ha-floors-climbed",
        "Floors Climbed",
        "quantity",
        "count",
        None,
    ),
    "wheelchair-pushes": (
        "custom",
        "ha-wheelchair-pushes",
        "Wheelchair Pushes",
        "quantity",
        "count",
        None,
    ),
    "body-fat": ("custom", "ha-body-fat", "Body Fat Percentage", "quantity", "%", None),
    "lean-mass": ("custom", "ha-lean-mass", "Lean Body Mass", "quantity", "kg", None),
    "bone-mass": ("custom", "ha-bone-mass", "Bone Mass", "quantity", "kg", None),
    "basal-metabolic-rate": (
        "custom",
        "ha-basal-metabolic-rate",
        "Basal Metabolic Rate",
        "quantity",
        "kcal/day",
        None,
    ),
    "nutrition-energy": (
        "custom",
        "ha-nutrition-energy",
        "Nutrition Energy",
        "quantity",
        "kcal",
        None,
    ),
    "nutrition-protein": (
        "custom",
        "ha-nutrition-protein",
        "Nutrition Protein",
        "quantity",
        "g",
        None,
    ),
    "nutrition-carbs": (
        "custom",
        "ha-nutrition-carbs",
        "Nutrition Carbohydrates",
        "quantity",
        "g",
        None,
    ),
    "nutrition-fat": (
        "custom",
        "ha-nutrition-fat",
        "Nutrition Fat",
        "quantity",
        "g",
        None,
    ),
    "hydration": ("custom", "ha-hydration", "Hydration", "quantity", "L", None),
    "mindfulness": ("custom", "ha-mindfulness", "Mindfulness", "quantity", "min", None),
    "menstrual-flow": (
        "custom",
        "ha-menstrual-flow",
        "Menstrual Flow",
        "state",
        None,
        ("FLOW_LIGHT", "FLOW_MEDIUM", "FLOW_HEAVY"),
    ),
    "menstrual-period": (
        "custom",
        "ha-menstrual-period",
        "Menstrual Period",
        "quantity",
        "d",
        None,
    ),
}


async def _seed() -> dict:
    """Seed the state vocabulary, then the default catalog (production order)."""
    await seed_with_commit(SeedService().seed_biomarker_states)
    return await seed_with_commit(SeedService().seed_default_catalog)


async def _definition(db, slug: str) -> BiomarkerDefinition | None:
    return (
        await db.execute(
            select(BiomarkerDefinition).where(
                BiomarkerDefinition.slug == slug,
                BiomarkerDefinition.tenant_id.is_(None),
            )
        )
    ).scalar_one_or_none()


@pytest.mark.asyncio
async def test_seed_covers_every_new_health_connect_type():
    stats = await _seed()
    assert stats["errors"] == 0, stats

    async with AsyncSessionLocal() as db:
        for slug, (coding_system, code, name, value_type, unit, states) in EXPECTED.items():
            bio = await _definition(db, slug)
            assert bio is not None, f"{slug} has no global seed definition"
            assert bio.seed_key == f"biomarker:{slug}"
            assert bio.code == code, slug
            assert bio.coding_system == coding_system, slug
            assert bio.name == name, slug
            assert bio.value_type.value == value_type, slug
            if unit is None:
                assert bio.preferred_unit_id is None, slug
            else:
                assert bio.preferred_unit is not None, slug
                assert bio.preferred_unit.symbol == unit, slug

            allowed = (
                (
                    await db.execute(
                        select(BiomarkerState.code)
                        .join(
                            BiomarkerAllowedState,
                            BiomarkerAllowedState.state_id == BiomarkerState.id,
                        )
                        .where(BiomarkerAllowedState.biomarker_id == bio.id)
                    )
                )
                .scalars()
                .all()
            )
            if value_type == "state":
                assert set(allowed) == set(states or ()), slug
            else:
                assert allowed == [], f"{slug} is QUANTITY but carries allowed states"


@pytest.mark.asyncio
async def test_reseeding_the_new_types_is_idempotent():
    await _seed()
    second = await seed_with_commit(SeedService().seed_default_catalog)

    assert second["added"] == 0, second
    assert second["errors"] == 0, second

    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(BiomarkerDefinition.slug).where(
                        BiomarkerDefinition.slug.in_(EXPECTED),
                        BiomarkerDefinition.tenant_id.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == len(set(rows)) == len(EXPECTED), "re-seed duplicated a definition"


@pytest_asyncio.fixture
async def map_ctx():
    """A tenant + patient + bridge instance for the synthetic sync."""
    from app.models.fhir.patient import Patient

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    patient_id = uuid.uuid4()
    integration_id = uuid.uuid4()

    async with AsyncSessionLocal() as db:
        db.add(TenantModel(id=tenant_id, name="W1 Catalog", slug=f"w1cat-{tenant_id.hex[:8]}"))
        await db.flush()
        db.add(
            UserModel(
                id=user_id,
                email=f"w1cat-{user_id.hex[:6]}@test.local",
                tenant_id=tenant_id,
                role="ADMIN",
            )
        )
        await db.flush()
        db.add(
            Patient(
                id=patient_id,
                tenant_id=tenant_id,
                name={"family": "Catalog", "given": ["Coverage"]},
                gender="UNKNOWN",
            )
        )
        await db.flush()
        db.add(
            UserIntegration(
                id=integration_id,
                tenant_id=tenant_id,
                user_id=user_id,
                patient_id=patient_id,
                provider="dev_dummy",
                instance_name="w1-catalog",
                status="ACTIVE",
                user_config={},
            )
        )
        await db.commit()

    async with AsyncSessionLocal() as db:
        integration = (
            await db.execute(select(UserIntegration).where(UserIntegration.id == integration_id))
        ).scalar_one()
        yield integration


def _records() -> list[ClientRecord]:
    records: list[ClientRecord] = []
    for index, (slug, (coding_system, code, name, value_type, unit, states)) in enumerate(
        EXPECTED.items()
    ):
        when = f"2026-12-05T09:{index:02d}:00+00:00"
        if value_type == "state":
            state_code = (states or ("",))[0]
            records.append(
                ClientRecord(
                    type="categorical",
                    code=code,
                    coding_system=coding_system,
                    name=name,
                    value_codeable_concept={
                        "coding": [{"system": CUSTOM_STATE_SYSTEM, "code": state_code}]
                    },
                    timestamp=when,
                    external_id=f"w1-catalog-{slug}",
                )
            )
        else:
            records.append(
                ClientRecord(
                    type="quantitative",
                    code=code,
                    coding_system=coding_system,
                    name=name,
                    value=1.0,
                    unit=unit,
                    timestamp=when,
                    external_id=f"w1-catalog-{slug}",
                )
            )
    return records


@pytest.mark.asyncio
async def test_sync_maps_every_new_type_against_the_seed_rows(map_ctx):
    """Zero ``mapping_gaps`` and zero auto-created tenant definitions."""
    await _seed()

    provider = HealthAssistantBridgeProvider()
    builder = provider.create_observation_builder(map_ctx)
    payload = SyncPayload(client_version="1.0", source_system="test", records=_records())
    report = IngestReport()

    written = await provider._process_and_save_sync_data(map_ctx, payload, builder, report=report)

    assert report.mapping_gaps == [], [gap.code for gap in report.mapping_gaps]
    assert report.rejected == 0, report.rejections
    assert written == len(EXPECTED) == report.written

    async with AsyncSessionLocal() as db:
        seeded = {
            row.slug: row.id
            for row in (
                (
                    await db.execute(
                        select(BiomarkerDefinition).where(
                            BiomarkerDefinition.slug.in_(EXPECTED),
                            BiomarkerDefinition.tenant_id.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
        }
        assert set(seeded) == set(EXPECTED), "the seed rows are missing"

        tenant_rows = (
            (
                await db.execute(
                    select(BiomarkerDefinition.slug).where(
                        BiomarkerDefinition.slug.in_(EXPECTED),
                        BiomarkerDefinition.tenant_id == map_ctx.tenant_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert tenant_rows == [], f"auto-created tenant definitions: {tenant_rows}"

        observations = (
            (
                await db.execute(
                    select(Observation).where(Observation.tenant_id == map_ctx.tenant_id)
                )
            )
            .scalars()
            .all()
        )
    assert len(observations) == len(EXPECTED)
    assert {obs.biomarker_id for obs in observations} <= set(seeded.values())
    assert all(obs.biomarker_id is not None for obs in observations), "a row stayed raw"
