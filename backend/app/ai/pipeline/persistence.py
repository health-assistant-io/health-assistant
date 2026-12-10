"""Persistence of LLM extraction results: Observations + Medications.

Extracted from ``MedicalProcessingService`` (Phase 5b). The write path wraps
its delete + recreate in a nested transaction (SAVEPOINT, audit item C2) so a
failure during re-extraction rolls back to the pre-delete state instead of
permanently shrinking the patient's clinical record.

Public functions:
  * :func:`persist_results`  — the savepoint-scoped delete + recreate.
  * :func:`save_observation` — builds + writes one FHIR Observation (with
    unit normalization, FHIR coding, write-time FHIR gate).
  * :func:`find_source_doc`  — links a biomarker to the document whose text
    mentions it.

``MedicalProcessingService._persist_results`` is kept as a thin delegate so
the savepoint regression tests (``inst._persist_results(...)`` on a
``__new__`` instance with only ``db`` set) keep working unchanged.
"""

import datetime
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.schemas.nlp import KnownBiomarkerExtract
from app.models.biomarker_model import BiomarkerDefinition, Unit
from app.models.document_model import DocumentModel
from app.models.enums import CodingSystem, ExtractionOrigin, QuantityType
from app.models.fhir.medication import Medication, MedicationCatalog, MedicationStatus
from app.models.fhir.patient import Observation
from app.services.biomarkers.reference_ranges import correct_one_sided_range
from app.services.biomarkers.unit_conversion import UNIT_UNCONVERTED
from app.services.fhir.fhir_helpers import (
    FhirSerializationError,
    _normalize_interpretation,
    assert_valid_fhir,
)

logger = logging.getLogger(__name__)

_OBS_CATEGORY_SYSTEM = "http://terminology.hl7.org/CodeSystem/observation-category"

_PROTECTED_ORIGINS = (
    ExtractionOrigin.MANUAL,
    ExtractionOrigin.VERIFIED,
    ExtractionOrigin.REJECTED,
)


def _fhir_observation_category(concept=None) -> list[dict[str, Any]]:
    """Build a canonical FHIR ``category`` list from a biomarker's class concept.

    The FHIR observation-category code is stored on the concept itself in
    ``meta_data["fhir_observation_category"]`` (seeded via ``concepts.json``,
    editable via the Catalogs workspace at ``/catalogs?type=concept``). Falls
    back to ``"laboratory"`` when the concept or the meta_data key is missing.
    """
    code = "laboratory"
    if concept and concept.meta_data:
        code = concept.meta_data.get("fhir_observation_category", "laboratory")
    return [
        {
            "coding": [
                {
                    "system": _OBS_CATEGORY_SYSTEM,
                    "code": code,
                    "display": code.replace("-", " ").title(),
                }
            ]
        }
    ]


async def persist_results(
    db: AsyncSession,
    exam,
    parsed_data,
    docs_with_text: list[DocumentModel],
    slug_map: dict[str, Any],
    med_name_map: dict[str, Any],
) -> None:
    """Persist the LLM extraction results for an examination.

    Audit item C2 (data loss): the previous implementation deleted ALL of the
    exam's existing Observations + Medications BEFORE running the LLM
    re-extraction. If re-extraction produced fewer or invalid observations,
    previously-correct data was permanently gone — no savepoint, no provenance,
    no audit log. We now wrap the delete + recreate in a nested transaction
    (savepoint) so any failure during re-extraction rolls back to the pre-delete
    state. The caller's outer transaction is unaffected.
    """
    # Savepoint: any exception inside this block releases the savepoint with a
    # rollback, restoring the prior Observations + Medications. The outer
    # transaction stays open for the caller to handle the error.
    async with db.begin_nested():
        tenant_id = exam.tenant_id

        # Diff and merge (BUG-007): only model-origin rows are replaced. A
        # manual correction, a verified row, or a rejected suggestion is a
        # user decision and must survive re-extraction.
        existing_obs = (
            (await db.execute(select(Observation).where(Observation.examination_id == exam.id)))
            .scalars()
            .all()
        )
        existing_meds = (
            (await db.execute(select(Medication).where(Medication.examination_id == exam.id)))
            .scalars()
            .all()
        )
        protected_obs = [o for o in existing_obs if o.origin in _PROTECTED_ORIGINS]
        protected_meds = [m for m in existing_meds if m.origin in _PROTECTED_ORIGINS]
        protected_obs_keys = {_observation_merge_key(o.code, o.biomarker_id) for o in protected_obs}
        protected_med_keys = {_medication_merge_key(m.code) for m in protected_meds}

        await db.execute(
            delete(Observation).where(
                Observation.examination_id == exam.id,
                Observation.origin == ExtractionOrigin.AI,
            )
        )
        await db.execute(
            delete(Medication).where(
                Medication.examination_id == exam.id,
                Medication.origin == ExtractionOrigin.AI,
            )
        )

        # Refresh maps — catalog reads are tenant-scoped: a foreign tenant's
        # slug/name must never win the bind (BUG-003).
        bio_res = await db.execute(
            select(BiomarkerDefinition).where(
                or_(
                    BiomarkerDefinition.tenant_id == tenant_id,
                    BiomarkerDefinition.tenant_id.is_(None),
                )
            )
        )
        bio_map = {b.slug: b for b in bio_res.scalars().all()}
        med_res = await db.execute(
            select(MedicationCatalog).where(
                or_(
                    MedicationCatalog.tenant_id == tenant_id,
                    MedicationCatalog.tenant_id.is_(None),
                )
            )
        )
        med_map = {m.name.lower(): m for m in med_res.scalars().all()}
        unit_res = await db.execute(select(Unit))
        unit_map = {u.symbol.lower(): u for u in unit_res.scalars().all()}

        patient_ref = f"Patient/{exam.patient_id}"

        # Examination date is guaranteed to be set at the start of the pipeline
        eff_date = datetime.datetime.combine(
            exam.examination_date or datetime.date.today(),
            datetime.time.min,
            tzinfo=datetime.UTC,
        )

        skipped_obs = 0
        skipped_meds = 0

        # Save Biomarkers
        for b in parsed_data.known_biomarkers:
            target = bio_map.get(b.matched_slug)
            if _biomarker_merge_key(target, b.name) in protected_obs_keys:
                skipped_obs += 1
                continue
            source_doc_id = find_source_doc(b.name, docs_with_text)
            await save_observation(
                db,
                b,
                target,
                unit_map,
                exam,
                patient_ref,
                eff_date,
                source_doc_id,
            )

        for b in parsed_data.unknown_biomarkers:
            slug = slug_map.get(b.raw_name)
            target = bio_map.get(slug) or next(
                (bio for bio in bio_map.values() if bio.name.lower() == b.raw_name.lower()),
                None,
            )
            if _biomarker_merge_key(target, b.raw_name) in protected_obs_keys:
                skipped_obs += 1
                continue
            source_doc_id = find_source_doc(b.raw_name, docs_with_text)

            wrapped = KnownBiomarkerExtract(
                name=b.raw_name,
                matched_slug=target.slug if target else "unknown",
                value=b.value,
                unit_symbol=b.unit_symbol,
                method=b.method,
                reference_range_min=b.reference_range_min,
                reference_range_max=b.reference_range_max,
                interpretation_flag=b.interpretation_flag,
            )
            await save_observation(
                db,
                wrapped,
                target,
                unit_map,
                exam,
                patient_ref,
                eff_date,
                source_doc_id,
            )

        # Save Medications
        for m in parsed_data.known_medications + parsed_data.unknown_medications:
            name = m.name if hasattr(m, "name") else m.raw_name
            if _medication_merge_key({"text": name}) in protected_med_keys:
                skipped_meds += 1
                continue
            mapped_name = med_name_map.get(name, name)
            catalog_item = med_map.get(mapped_name.lower())
            db.add(
                Medication(
                    patient_id=exam.patient_id,
                    tenant_id=exam.tenant_id,
                    examination_id=exam.id,
                    status=MedicationStatus.ACTIVE,
                    origin=ExtractionOrigin.AI,
                    code={
                        "text": name,
                        "catalog_id": str(catalog_item.id) if catalog_item else None,
                    },
                    dosage=m.dosage,
                    reason=m.reason,
                    subject={"reference": patient_ref},
                    start_date=exam.examination_date,
                )
            )

        logger.info(
            "Re-extraction merge for exam %s: observations replaced=%d kept=%d skipped=%d; "
            "medications replaced=%d kept=%d skipped=%d",
            exam.id,
            len(existing_obs) - len(protected_obs),
            len(protected_obs),
            skipped_obs,
            len(existing_meds) - len(protected_meds),
            len(protected_meds),
            skipped_meds,
        )
    # end begin_nested — savepoint released cleanly, outer txn continues


def _observation_merge_key(code: dict[str, Any] | None, biomarker_id) -> str:
    """Identity used to match an existing observation to a new suggestion."""
    if biomarker_id is not None:
        return f"bio:{biomarker_id}"
    return f"text:{((code or {}).get('text') or '').strip().lower()}"


def _biomarker_merge_key(target, name: str) -> str:
    """Identity of an extracted biomarker before a row exists."""
    if target is not None:
        return f"bio:{target.id}"
    return f"text:{(name or '').strip().lower()}"


def _medication_merge_key(code: dict[str, Any] | None) -> str:
    """Identity used to match an existing medication to a new suggestion."""
    return f"text:{((code or {}).get('text') or '').strip().lower()}"


def _preferred_unit_symbol(target_bio, units_by_symbol: dict[str, Unit]) -> str | None:
    """Preferred unit symbol for one biomarker, via the relationship or the cache."""
    unit = getattr(target_bio, "preferred_unit", None)
    symbol = getattr(unit, "symbol", None)
    if isinstance(symbol, str) and symbol:
        return symbol
    preferred_unit_id = getattr(target_bio, "preferred_unit_id", None)
    if not preferred_unit_id:
        return None
    for candidate in units_by_symbol.values():
        if str(candidate.id) == str(preferred_unit_id):
            return candidate.symbol
    return None


def find_source_doc(text_to_find: str, docs: list[DocumentModel]) -> UUID | None:
    if not docs:
        return None
    for d in docs:
        if text_to_find.lower() in str(d.extracted_text).lower():
            return d.id
    return None


async def save_observation(
    db: AsyncSession,
    b: KnownBiomarkerExtract,
    target_bio: BiomarkerDefinition | None,
    units_by_symbol: dict[str, Unit],
    exam,
    patient_ref: str,
    effective_date: datetime.datetime,
    document_id: UUID | None = None,
) -> None:
    val_float = b.value
    biomarker_id = target_bio.id if target_bio else None
    unit_symbol = b.unit_symbol

    # --- STATE biomarker branch (plan state-biomarkers Step 8) -------------
    # Categorical results bypass the entire numeric pipeline (no raw_value,
    # normalized_value, relative_score, or unit resolution). The hard
    # validator (called downstream by create_observation / the integration
    # chokepoint) enforces that the coding is in the biomarker's allowed set.
    if b.value_state_code is not None:
        if target_bio is not None and target_bio.value_type != "state":
            logger.warning(
                "OCR extracted a state value for %s but the matched biomarker "
                "is value_type=%s — skipping.",
                b.matched_slug,
                target_bio.value_type,
            )
            return
        coding = []
        if target_bio:
            coding.append(
                {
                    "system": target_bio.coding_system.fhir_system
                    if target_bio.coding_system
                    else CodingSystem.CUSTOM.fhir_system,
                    "code": target_bio.code or target_bio.slug,
                    "display": target_bio.name,
                }
            )
        # Build the valueCodeableConcept. Default the system to the
        # canonical HL7 v3-ObservationInterpretation when the model omitted
        # it (most state extractions will — the prompt lists codes by slug).
        state_system = b.value_state_system or (
            "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation"
        )
        value_cc: dict = {"coding": [{"code": b.value_state_code, "system": state_system}]}
        if b.value_state_display:
            value_cc["coding"][0]["display"] = b.value_state_display
        obs = Observation(
            examination_id=exam.id,
            document_id=document_id,
            patient_id=exam.patient_id,
            tenant_id=exam.tenant_id,
            status="final",
            origin=ExtractionOrigin.AI,
            code={"coding": coding, "text": b.name},
            subject={"reference": patient_ref},
            effective_datetime=effective_date,
            value_codeable_concept=value_cc,
            biomarker_id=biomarker_id,
            method=b.method,
            interpretation=_normalize_interpretation(b.interpretation_flag),
            category=_fhir_observation_category(target_bio.class_concept if target_bio else None),
            # Numeric-only fields stay None — categorical values are unitless.
            value_quantity=None,
            raw_value=None,
            raw_unit_id=None,
            normalized_value=None,
            relative_score=None,
            lab_reference_range=None,
        )
        try:
            assert_valid_fhir(obs)
        except FhirSerializationError as e:
            logger.warning("Skipping invalid OCR state observation for %s: %s", b.name, e)
            return
        # Hard value-shape contract (plan Step 5): validate the STATE
        # biomarker's allowed_states membership before persisting.
        from app.services.biomarkers.observation_value_validator import (
            validate_observation_value,
        )

        try:
            validate_observation_value(
                target_bio,
                value_codeable_concept=obs.value_codeable_concept,
            )
        except Exception as e:
            logger.warning(
                "Skipping OCR state observation for %s — contract violation: %s",
                b.name,
                e,
            )
            return
        db.add(obs)
        return

    # --- QUANTITY biomarker branch (the numeric path) ----------------------
    # BUG-008: one unit chokepoint. Convert the value AND the printed reference
    # range to the biomarker's preferred unit with the same factor; keep the raw
    # pair as provenance. No conversion declared -> keep the printed unit and
    # mark the row ``unit_unconverted`` instead of guessing.
    from app.services.biomarkers.unit_conversion import normalize_measurement

    preferred_symbol = _preferred_unit_symbol(target_bio, units_by_symbol)
    measurement = normalize_measurement(
        value=val_float,
        unit=unit_symbol,
        preferred_unit=preferred_symbol,
        analyte=(target_bio.slug if target_bio else b.matched_slug),
        low=b.reference_range_min,
        high=b.reference_range_max,
    )
    normalized_val = measurement.value if measurement.reason is None else None

    # --- relative_score ---------------------------------------------------
    # Mirror ObservationBuilder.build() (integrations path): the value's
    # position within the reference range as a [0.0, 1.0] float. The
    # previous OCR path never set relative_score, leaving the biomarker
    # engine's flagship scoring feature silently disabled for OCR data.
    #
    # Issue #159 sanitizer (defense in depth behind the pass-1 prompt
    # convention): a one-sided bound the model stored on the wrong side
    # (e.g. "< 10" as min=10) is moved to its correct side when the
    # extracted interpretation flag and the measured value both
    # corroborate the inversion. Two-sided ranges pass through untouched.
    relative_score: float | None = None
    ref_min, ref_max = correct_one_sided_range(
        measurement.low, measurement.high, measurement.value, b.interpretation_flag
    )
    if (ref_min, ref_max) != (measurement.low, measurement.high):
        logger.warning(
            "Corrected inverted one-sided reference range for %s: "
            "min=%s/max=%s -> min=%s/max=%s (interpretation=%s, value=%s)",
            b.matched_slug,
            measurement.low,
            measurement.high,
            ref_min,
            ref_max,
            b.interpretation_flag,
            measurement.value,
        )
    if (
        measurement.value is not None
        and ref_min is not None
        and ref_max is not None
        and ref_max > ref_min
    ):
        relative_score = (measurement.value - ref_min) / (ref_max - ref_min)
        relative_score = max(0.0, min(1.0, relative_score))
    elif ref_min is not None or ref_max is not None:
        # Incomplete range — middle score, matches ObservationBuilder.
        relative_score = 0.5

    raw_unit_id = None
    if unit_symbol:
        unit_lower = unit_symbol.lower()
        if unit_lower in units_by_symbol:
            raw_unit_id = units_by_symbol[unit_lower].id
        else:
            new_unit = Unit(
                symbol=unit_symbol,
                name=unit_symbol,
                quantity_type=QuantityType.OTHER,
                conversion_multiplier=1.0,
            )
            db.add(new_unit)
            await db.flush()
            units_by_symbol[unit_lower] = new_unit
            raw_unit_id = new_unit.id

    lab_ref_range = (
        {"min": ref_min, "max": ref_max} if ref_min is not None or ref_max is not None else None
    )
    meta_data = None
    if measurement.reason is not None:
        # An unconvertible unit is never scored: the printed range may not even
        # share the value's unit, so a score would be a guess.
        relative_score = None
        meta_data = {
            UNIT_UNCONVERTED: True,
            "unit_unconverted_reason": measurement.reason,
            "unit_unconverted_source_unit": measurement.unit,
        }
    stored_value = measurement.value if measurement.reason is None else val_float
    stored_unit = measurement.unit or unit_symbol
    coding = []
    if target_bio:
        coding.append(
            {
                "system": target_bio.coding_system.fhir_system
                if target_bio.coding_system
                else CodingSystem.CUSTOM.fhir_system,
                "code": target_bio.code or target_bio.slug,
                "display": target_bio.name,
            }
        )

    obs = Observation(
        examination_id=exam.id,
        document_id=document_id,
        patient_id=exam.patient_id,
        tenant_id=exam.tenant_id,
        status="final",
        origin=ExtractionOrigin.AI,
        code={"coding": coding, "text": b.name},
        subject={"reference": patient_ref},
        effective_datetime=effective_date,
        value_quantity={"value": stored_value, "unit": stored_unit},
        biomarker_id=biomarker_id,
        raw_value=val_float,
        raw_unit_id=raw_unit_id,
        normalized_value=normalized_val,
        relative_score=relative_score,
        lab_reference_range=lab_ref_range,
        method=b.method,
        interpretation=_normalize_interpretation(b.interpretation_flag),
        category=_fhir_observation_category(target_bio.class_concept if target_bio else None),
        meta_data=meta_data,
    )
    # Write-time FHIR gate: never persist an Observation that cannot be
    # projected to valid FHIR. Skip-and-log so one bad row can't abort the
    # whole document extraction.
    try:
        assert_valid_fhir(obs)
    except FhirSerializationError as e:
        logger.warning("Skipping invalid OCR observation for %s: %s", b.name, e)
        return
    db.add(obs)
