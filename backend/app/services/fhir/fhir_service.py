# ruff: noqa: E501 -- long immutable strings; reflow when touched
import contextlib
import logging
from datetime import UTC, date
from datetime import datetime as dt
from typing import Any
from uuid import UUID

from sqlalchemy import String, and_, cast, false, func, or_, select

from app.core.database import DATABASE_AVAILABLE, AsyncSessionLocal
from app.models.enums import BiomarkerValueType, CatalogScope, ExtractionOrigin
from app.models.fhir import DiagnosticReport, Medication, Observation, Patient
from app.services.biomarkers.observation_value_validator import validate_observation_value
from app.services.biomarkers.reference_ranges import (
    active_condition_tags,
    resolve_for_observation,
)
from app.services.fhir.fhir_extensions import validate_patient_extensions
from app.services.fhir.fhir_helpers import (
    _extract_patient_id,
    _normalize_interpretation,
    assert_valid_fhir,
    coerce_patient_id,
    validate_and_filter_observations,
)
from app.services.notifications.notification_manager import NotificationManager

logger = logging.getLogger(__name__)


def _parse_date(d):
    """Internal helper to parse date strings from FHIR-like dicts"""
    if not d:
        return None
    if isinstance(d, (date, dt)):
        return d if isinstance(d, date) else d.date()
    try:
        return date.fromisoformat(d.split("T")[0])
    except (ValueError, TypeError):
        return None


def _parse_datetime(d):
    """Internal helper to parse datetime strings from FHIR-like dicts"""

    if not d:
        return None
    if isinstance(d, dt):
        return d.replace(tzinfo=UTC) if d.tzinfo is None else d
    if isinstance(d, date):
        return dt.combine(d, dt.min.time(), tzinfo=UTC)
    try:
        parsed = dt.fromisoformat(d.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    except (ValueError, TypeError):
        return None


def _normalize_patient_address(value: Any) -> list[Any] | None:
    """Normalize Patient.address so each FHIR ``line`` value is a list of strings."""
    if value is None:
        return None
    items = value if isinstance(value, list) else [value]
    normalized: list[Any] = []
    for item in items:
        if not isinstance(item, dict):
            normalized.append(item)
            continue
        entry = dict(item)
        line = entry.get("line")
        if isinstance(line, str):
            stripped = line.strip()
            if stripped:
                entry["line"] = [stripped]
            else:
                entry.pop("line", None)
        normalized.append(entry)
    return normalized


def _extract_comment_text(raw: Any) -> str | None:
    """Normalize the various "note" shapes callers pass into a single string
    for the ``Observation.comment`` column.

    Accepts:
      * ``None`` / empty → ``None``
      * FHIR ``note`` array shape ``[{"text": "..."}]``
      * Plain string (stripped; empty-after-strip → ``None``)
      * Any other type → ``None`` (defensive — never raise)
    """
    if raw is None:
        return None
    if isinstance(raw, list):
        return next(
            (entry.get("text") for entry in raw if isinstance(entry, dict) and entry.get("text")),
            None,
        )
    if isinstance(raw, str):
        stripped = raw.strip()
        return stripped or None
    return None


async def create_patient(patient_data: dict, tenant_id: str | UUID) -> Patient | None:
    """Create a new patient"""
    if not DATABASE_AVAILABLE:
        return None

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return None

    from app.models.enums import Gender

    # The /fhir/* POST endpoints accept ORM-shape dicts (snake_case). Coerce
    # types directly — no FHIR conversion is involved (input is already the
    # target shape). See plan: REST CRUD path is separated from FHIR parsing.
    gender_str = (patient_data.get("gender") or "unknown").upper()
    try:
        gender_enum = getattr(Gender, gender_str)
    except AttributeError:
        gender_enum = Gender.UNKNOWN
    sex_at_birth_enum = None
    if patient_data.get("sex_at_birth"):
        try:
            sex_at_birth_enum = getattr(Gender, str(patient_data["sex_at_birth"]).upper())
        except AttributeError:
            sex_at_birth_enum = Gender.UNKNOWN

    mrn = (patient_data.get("mrn") or "").strip() or None

    try:
        extensions = validate_patient_extensions(patient_data.get("extensions"))
    except ValueError as exc:
        logger.warning("rejecting patient.extensions on create: %s", exc)
        raise

    new_patient = Patient(
        tenant_id=tenant_id,
        user_id=patient_data.get("user_id"),
        name=patient_data.get("name") or {},
        gender=gender_enum,
        sex_at_birth=sex_at_birth_enum,
        birth_date=_parse_date(patient_data.get("birth_date")),
        mrn=mrn,
        address=_normalize_patient_address(patient_data.get("address")),
        telecom=patient_data.get("telecom"),
        extensions=extensions,
    )
    assert_valid_fhir(new_patient)

    try:
        async with AsyncSessionLocal() as session:
            session.add(new_patient)
            await session.commit()
            await session.refresh(new_patient)

        return new_patient
    except Exception as e:
        logger.error(f"Failed to create patient: {e!s}")
        raise


async def get_patient(
    patient_id: str | UUID, tenant_id: str | UUID | None = None
) -> Patient | None:
    """Get patient by ID, optionally filtered by tenant"""
    if not DATABASE_AVAILABLE:
        return None

    if isinstance(patient_id, str):
        try:
            patient_id = UUID(patient_id)
        except ValueError:
            return None

    if tenant_id and isinstance(tenant_id, str):
        with contextlib.suppress(ValueError):
            tenant_id = UUID(tenant_id)

    async with AsyncSessionLocal() as session:
        query = select(Patient).where(Patient.id == patient_id)
        if tenant_id:
            query = query.where(Patient.tenant_id == tenant_id)
        result = await session.execute(query)
        return result.scalar_one_or_none()


async def update_patient_layout(patient_id: str | UUID, layout: dict[str, Any]) -> Patient | None:
    """Update patient dashboard layout"""
    if not DATABASE_AVAILABLE:
        return None

    if isinstance(patient_id, str):
        try:
            patient_id = UUID(patient_id)
        except ValueError:
            return None

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Patient).where(Patient.id == patient_id))
        patient = result.scalar_one_or_none()
        if patient:
            patient.dashboard_layout = layout
            await session.commit()
            await session.refresh(patient)
        return patient


async def update_patient(patient_id: str | UUID, patient_data: dict) -> Patient | None:
    """Update patient information"""
    if not DATABASE_AVAILABLE:
        return None

    if isinstance(patient_id, str):
        try:
            patient_id = UUID(patient_id)
        except ValueError:
            return None

    from app.models.enums import Gender

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Patient).where(Patient.id == patient_id))
        patient = result.scalar_one_or_none()
        if patient:
            # ORM-shape input — coerce types directly (no FHIR conversion).
            if "name" in patient_data:
                patient.name = patient_data["name"] or {}

            if "user_id" in patient_data:
                patient.user_id = patient_data["user_id"]

            if "gender" in patient_data:
                gender_str = (patient_data["gender"] or "unknown").upper()
                try:
                    patient.gender = getattr(Gender, gender_str)
                except AttributeError:
                    patient.gender = Gender.UNKNOWN

            if "sex_at_birth" in patient_data:
                raw_sex = patient_data.get("sex_at_birth")
                if not raw_sex:
                    patient.sex_at_birth = None
                else:
                    try:
                        patient.sex_at_birth = getattr(Gender, str(raw_sex).upper())
                    except AttributeError:
                        patient.sex_at_birth = Gender.UNKNOWN

            if "birth_date" in patient_data:
                patient.birth_date = _parse_date(patient_data["birth_date"])

            if "mrn" in patient_data:
                patient.mrn = (patient_data["mrn"] or "").strip() or None

            if "address" in patient_data:
                patient.address = _normalize_patient_address(patient_data["address"])

            if "telecom" in patient_data:
                patient.telecom = patient_data["telecom"]

            if "extensions" in patient_data:
                try:
                    patient.extensions = validate_patient_extensions(patient_data["extensions"])
                except ValueError as exc:
                    logger.warning("rejecting patient.extensions on update: %s", exc)
                    raise

            assert_valid_fhir(patient)
            await session.commit()
            await session.refresh(patient)
        return patient


async def list_patients(
    tenant_id: str | UUID | None,
    limit: int = 10,
    offset: int = 0,
    user_id: str | UUID | None = None,
    patient_ids: set[UUID] | None = None,
) -> dict[str, Any]:
    """List patients (with pagination and filtering).

    ``patient_ids`` (the grant-aware reachable set from
    :func:`accessible_patient_ids`) wins over ``user_id`` — the caller is
    restricted to that explicit set; ``None`` means unrestricted within
    ``tenant_id``.
    """
    if not DATABASE_AVAILABLE:
        return {"items": [], "total": 0}

    try:
        if tenant_id and isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
        if user_id and isinstance(user_id, str):
            user_id = UUID(user_id)
    except ValueError:
        return {"items": [], "total": 0}

    async with AsyncSessionLocal() as session:
        query = select(Patient)
        if tenant_id:
            query = query.where(Patient.tenant_id == tenant_id)

        if patient_ids is not None:
            query = (
                query.where(Patient.id.in_(patient_ids)) if patient_ids else query.where(false())
            )
        elif user_id:
            query = query.where(Patient.user_id == user_id)

        # Total count
        count_query = select(func.count(Patient.id))
        if tenant_id:
            count_query = count_query.where(Patient.tenant_id == tenant_id)
        if patient_ids is not None:
            count_query = (
                count_query.where(Patient.id.in_(patient_ids))
                if patient_ids
                else count_query.where(false())
            )
        elif user_id:
            count_query = count_query.where(Patient.user_id == user_id)

        total = await session.execute(count_query)
        total_count = total.scalar() or 0

        # Deterministic order: without one, Postgres returns rows in arbitrary
        # physical order and paging (or any client that takes `items[0]`) can
        # shift between identical requests. Oldest record first, id as tiebreak.
        query = query.order_by(Patient.created_at.asc(), Patient.id.asc())

        # Pagination
        query = query.limit(limit).offset(offset)
        result = await session.execute(query)
        items = result.scalars().unique().all()

        patient_list = []
        for item in items:
            try:
                if hasattr(item, "to_dict"):
                    patient_list.append(item.to_dict())
                else:
                    patient_list.append(str(item))
            except Exception as e:
                logger.error(f"Error serializing patient {getattr(item, 'id', 'unknown')}: {e}")
                # Fallback to a very basic dict if to_dict fails
                patient_list.append(
                    {
                        "id": str(getattr(item, "id", "")),
                        "error": "Serialization failed",
                    }
                )

        return {
            "items": patient_list,
            "total": total_count,
        }


async def create_observation(observation_data: dict, tenant_id: str | UUID) -> Observation | None:
    """Create a new observation"""
    if not DATABASE_AVAILABLE:
        return None

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return None

    # ORM-shape input (snake_case) — coerce types directly. The /fhir/* POST
    # endpoints speak ORM-shape; FHIR parsing lives only at the import boundary.
    value_quantity = observation_data.get("value_quantity")
    value_string = observation_data.get("value_string")
    value_codeable_concept = (
        observation_data.get("value_codeable_concept")
        if observation_data.get("value_codeable_concept") is not None
        else observation_data.get("valueCodeableConcept")
    )
    component = observation_data.get("component")
    subject = observation_data.get("subject") or {}

    # document_id is a UUID FK (audit B2). Accept str or UUID; drop anything
    # that isn't a valid UUID so a malformed value can't poison the insert.
    _doc_id = observation_data.get("document_id")
    if isinstance(_doc_id, str) and _doc_id:
        try:
            _doc_id = UUID(_doc_id)
        except ValueError:
            _doc_id = None

    # patient_id FK (audit B3): derive from an explicit patient_id or from the
    # subject reference so the relational column stays in sync with the FHIR
    # JSONB and patient-delete cascades.
    _patient_id = coerce_patient_id(observation_data.get("patient_id"), subject)

    # Hard value-shape contract (plan state-biomarkers Step 5): load the
    # biomarker definition and validate value[x] against its value_type before
    # building the ORM row. STATE biomarkers leave raw_value/normalized_value
    # NULL (categorical values are unitless).
    _biomarker_id = observation_data.get("biomarker_id")
    _biomarker = None
    if _biomarker_id and DATABASE_AVAILABLE:
        async with AsyncSessionLocal() as session:
            from app.models.biomarker_model import BiomarkerDefinition

            _biomarker = await session.get(BiomarkerDefinition, _biomarker_id)
    validate_observation_value(
        _biomarker,
        value_quantity=value_quantity,
        value_string=value_string,
        value_codeable_concept=value_codeable_concept,
        component=component,
    )

    # raw_value is only meaningful for QUANTITY observations — for STATE the
    # value lives in valueCodeableConcept (and the validator has rejected any
    # numeric shape).
    raw_value = None
    if _biomarker is None or _biomarker.value_type == BiomarkerValueType.QUANTITY:
        raw_value = observation_data.get("raw_value") or (
            value_quantity.get("value") if value_quantity else None
        )

    # Optional provenance fields surfaced for standalone manual entry
    # (not exam-scoped). ``comment`` mirrors FHIR Observation.note — accept
    # either a plain string (``comment`` / ``note_text``) or the FHIR
    # ``note`` array shape ``[{ "text": "..." }]`` emitted by the existing
    # exam-scoped form. ``method`` is the measurement technique
    # (e.g. "Fingerstick").
    _comment_text = _extract_comment_text(
        observation_data.get("comment")
        or observation_data.get("note_text")
        or observation_data.get("note")
    )

    new_obs = Observation(
        tenant_id=tenant_id,
        status=observation_data.get("status", "final"),
        origin=ExtractionOrigin.MANUAL,
        code=observation_data.get("code") or {},
        subject=subject,
        value_quantity=value_quantity,
        value_string=value_string,
        value_codeable_concept=value_codeable_concept,
        component=component,
        effective_datetime=_parse_datetime(observation_data.get("effective_datetime")),
        examination_id=observation_data.get("examination_id"),
        biomarker_id=observation_data.get("biomarker_id"),
        interpretation=_normalize_interpretation(observation_data.get("interpretation")),
        raw_value=raw_value,
        document_id=_doc_id,
        patient_id=_patient_id,
        comment=_comment_text,
        method=(observation_data.get("method") or None),
        reference_range=observation_data.get("reference_range"),
    )
    assert_valid_fhir(new_obs)

    async with AsyncSessionLocal() as session:
        if _biomarker is not None:
            # BUG-008: manual entry and accepted proposals normalize through the
            # same chokepoint as connector and OCR writes.
            from app.services.biomarkers.observation_normalizer import (
                normalize_observation_units,
            )

            await normalize_observation_units(session, new_obs, _biomarker)
        session.add(new_obs)
        await session.commit()
        await session.refresh(new_obs)

    # Evaluate biomarker rules (event-driven notification source).
    patient_id = _patient_id

    if patient_id and new_obs.biomarker_id:
        try:
            from app.services.notifications.notification_rule_service import evaluate_and_fire

            await evaluate_and_fire(
                observation=new_obs,
                patient_id=patient_id,
                tenant_id=tenant_id,
            )
        except Exception:
            # Rule evaluation must never break observation persistence.
            import logging

            logging.getLogger(__name__).exception(
                "Biomarker rule evaluation failed for observation %s", new_obs.id
            )

    return new_obs


async def update_observation(
    observation_id: str | UUID,
    updates: dict,
    tenant_id: str | UUID | None = None,
) -> Observation | None:
    """Update an existing observation's editable fields.

    Only the user-mutable fields are patched: ``value_quantity`` /
    ``value_codeable_concept`` (branched on biomarker value_type),
    ``effective_datetime``, ``method``, ``comment``, ``unit`` (raw).
    Identity fields (``biomarker_id``, ``patient_id``, ``examination_id``,
    ``code``, ``subject``) are never changed — to re-assign a biomarker,
    delete + re-create.

    The update re-validates the value against the linked biomarker
    definition (same contract as ``create_observation``).
    """
    if not DATABASE_AVAILABLE:
        return None

    try:
        if isinstance(observation_id, str):
            observation_id = UUID(observation_id)
    except ValueError:
        return None

    predicates = [Observation.id == observation_id]
    if tenant_id is not None:
        try:
            tid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
        except (ValueError, TypeError):
            return None
        predicates.append(Observation.tenant_id == tid)

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Observation).where(*predicates))
        obs = result.scalar_one_or_none()
        if obs is None:
            return None

        # Resolve the biomarker definition for value-shape validation.
        _biomarker_id = obs.biomarker_id
        _biomarker = None
        if _biomarker_id:
            from app.models.biomarker_model import BiomarkerDefinition

            _biomarker = await session.get(BiomarkerDefinition, _biomarker_id)

        # ---- value[x] patching ----
        value_quantity = updates.get("value_quantity")
        value_codeable_concept = (
            updates.get("value_codeable_concept")
            if updates.get("value_codeable_concept") is not None
            else updates.get("valueCodeableConcept")
        )

        # Validate only if a new value is supplied; partial updates that
        # leave the value alone are allowed.
        if value_quantity is not None or value_codeable_concept is not None:
            validate_observation_value(
                _biomarker,
                value_quantity=value_quantity,
                value_string=updates.get("value_string"),
                value_codeable_concept=value_codeable_concept,
                component=updates.get("component"),
            )

            obs.value_quantity = (
                value_quantity if value_quantity is not None else obs.value_quantity
            )
            obs.value_codeable_concept = (
                value_codeable_concept
                if value_codeable_concept is not None
                else obs.value_codeable_concept
            )
            obs.value_string = updates.get("value_string", obs.value_string)

            # Recompute raw_value for QUANTITY biomarkers.
            if _biomarker is None or _biomarker.value_type == BiomarkerValueType.QUANTITY:
                new_raw = updates.get("raw_value")
                if new_raw is None and value_quantity:
                    new_raw = value_quantity.get("value")
                if new_raw is not None:
                    obs.raw_value = new_raw

        # ---- scalar field patches ----
        if "effective_datetime" in updates:
            obs.effective_datetime = _parse_datetime(updates["effective_datetime"])
        if "method" in updates:
            obs.method = updates.get("method") or None
        if "comment" in updates or "note_text" in updates or "note" in updates:
            obs.comment = _extract_comment_text(
                updates.get("comment") or updates.get("note_text") or updates.get("note")
            )

        obs.origin = ExtractionOrigin.MANUAL

        await session.commit()
        await session.refresh(obs)
        return obs


async def get_observation(
    observation_id: str | UUID,
    tenant_id: str | UUID | None = None,
) -> Observation | None:
    """Get observation by ID.

    ``tenant_id`` is an optional parameter; when supplied, the query is
    restricted to that tenant so the service itself enforces isolation
    (defense in depth). ``None`` preserves unscoped behaviour for internal
    callers that have already verified access (e.g. export/import).
    """
    if not DATABASE_AVAILABLE:
        return None

    if isinstance(observation_id, str):
        try:
            observation_id = UUID(observation_id)
        except ValueError:
            return None

    predicates = [Observation.id == observation_id]
    if tenant_id is not None:
        try:
            tid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
        except (ValueError, TypeError):
            return None
        predicates.append(Observation.tenant_id == tid)

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Observation).where(*predicates))
        return result.scalar_one_or_none()


async def delete_observation(
    observation_id: str | UUID,
    tenant_id: str | UUID | None = None,
) -> bool:
    """Delete observation by ID.

    ``tenant_id`` is an optional parameter; when supplied the lookup is
    tenant-scoped so cross-tenant deletes are impossible even if the
    endpoint forgets to check.
    """
    if not DATABASE_AVAILABLE:
        return False

    if isinstance(observation_id, str):
        try:
            observation_id = UUID(observation_id)
        except ValueError:
            return False

    predicates = [Observation.id == observation_id]
    if tenant_id is not None:
        try:
            tid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
        except (ValueError, TypeError):
            return False
        predicates.append(Observation.tenant_id == tid)

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Observation).where(*predicates))
        observation = result.scalar_one_or_none()
        if observation:
            await session.delete(observation)
            await session.commit()
            return True
        return False


async def _serialize_observations_with_ranges(session, items) -> list[dict]:
    """Serialize observation rows and attach the resolved range + provenance."""
    patient_ids = {item.patient_id for item in items if getattr(item, "patient_id", None)}
    tenant_ids = {item.tenant_id for item in items if getattr(item, "tenant_id", None)}
    patients: dict[Any, Any] = {}
    conditions: dict[Any, set[str]] = {}
    if patient_ids:
        patient_rows = await session.execute(
            select(Patient).where(
                Patient.id.in_(patient_ids), Patient.tenant_id.in_(tenant_ids)
            )
        )
        patients = {patient.id: patient for patient in patient_rows.scalars().all()}
        conditions = await active_condition_tags(
            session,
            patient_ids,
            tenant_id=next(iter(tenant_ids)) if len(tenant_ids) == 1 else None,
        )

    obs_list: list[dict] = []
    for item in items:
        try:
            if not hasattr(item, "to_dict"):
                obs_list.append(str(item))
                continue
            payload = item.to_dict()
            resolved = resolve_for_observation(
                item,
                getattr(item, "biomarker", None),
                patient=patients.get(getattr(item, "patient_id", None)),
                conditions=conditions.get(getattr(item, "patient_id", None)),
            )
            payload["resolved_reference_range"] = (
                resolved.to_dict() if resolved is not None else None
            )
            payload["reference_range_source"] = resolved.source if resolved is not None else None
            obs_list.append(payload)
        except Exception as e:
            logger.error(f"Error serializing observation {getattr(item, 'id', 'unknown')}: {e}")
            obs_list.append(
                {
                    "id": str(getattr(item, "id", "")),
                    "error": "Serialization failed",
                }
            )
    return obs_list


async def enrich_observation_payload(db, observation):
    """Attach the resolved range + provenance to one serialized observation.

    A dict payload (already serialized by a caller) is returned untouched, so
    the endpoint can keep using the plain ``get_observation`` loader.
    """
    if isinstance(observation, dict) or not hasattr(observation, "to_dict"):
        return observation

    payload = observation.to_dict()
    biomarker = None
    if getattr(observation, "biomarker_id", None):
        from app.models.biomarker_model import BiomarkerDefinition

        biomarker = await db.get(BiomarkerDefinition, observation.biomarker_id)
    patient = None
    conditions: set[str] = set()
    if getattr(observation, "patient_id", None):
        patient = (
            await db.execute(
                select(Patient).where(
                    Patient.id == observation.patient_id,
                    Patient.tenant_id == observation.tenant_id,
                )
            )
        ).scalar_one_or_none()
        condition_map = await active_condition_tags(
            db, {observation.patient_id}, tenant_id=observation.tenant_id
        )
        conditions = condition_map.get(observation.patient_id, set())
    resolved = resolve_for_observation(
        observation,
        biomarker,
        patient=patient,
        conditions=conditions,
    )
    payload["resolved_reference_range"] = resolved.to_dict() if resolved is not None else None
    payload["reference_range_source"] = resolved.source if resolved is not None else None
    return payload


async def list_observations(
    tenant_id: str | UUID,
    patient_id: str | UUID | None = None,
    code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List observations (with filtering and pagination).

    All four filters (``patient_id``/``code``/``start_date``/``end_date``)
    are applied to the query, plus the tenant scope. Filters are AND-combined.
    """
    if not DATABASE_AVAILABLE:
        return {"items": [], "total": 0}

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return {"items": [], "total": 0}

    # Build predicate list — always tenant-scoped, plus optional filters.
    predicates = [Observation.tenant_id == tenant_id]

    subject_ref_patient_id: UUID | None = None
    if patient_id is not None:
        try:
            subject_ref_patient_id = UUID(patient_id) if isinstance(patient_id, str) else patient_id
        except ValueError:
            return {"items": [], "total": 0}
        # The FHIR ``subject`` JSONB looks like {"reference": "Patient/<uuid>"}.
        # Match it via the text cast so we use the index-friendly path.
        predicates.append(
            Observation.subject["reference"].astext == f"Patient/{subject_ref_patient_id}"
        )

    if code:
        # The FHIR ``code`` JSONB contains a coding list:
        # {"coding": [{"system": "http://loinc.org", "code": "8867-4"}], ...}.
        # Match by JSON path. ``code`` here is the LOINC/OID code string.
        predicates.append(Observation.code["coding"][0]["code"].astext == str(code))

    if start_date:
        start_dt = _parse_date(start_date)
        if start_dt is not None:
            predicates.append(Observation.effective_datetime >= start_dt)

    if end_date:
        end_dt = _parse_date(end_date)
        if end_dt is not None:
            predicates.append(Observation.effective_datetime <= end_dt)

    combined = and_(*predicates)

    async with AsyncSessionLocal() as session:
        count_query = select(func.count(Observation.id)).where(combined)
        total = await session.execute(count_query)
        total_count = total.scalar() or 0

        query = (
            select(Observation)
            .where(combined)
            .order_by(Observation.effective_datetime.desc().nullslast())
            .limit(limit)
            .offset(offset)
        )
        result = await session.execute(query)
        items = result.scalars().all()

        obs_list = await _serialize_observations_with_ranges(session, items)

        return {
            "items": obs_list,
            "total": total_count,
        }


async def resolve_biomarker_definition(db, tenant_id: str | UUID, code_or_slug: str) -> Any | None:
    """Resolve a LOINC/SNOMED/custom code **or slug** to a BiomarkerDefinition.

    Scoped to the tenant + global definitions (``tenant_id IS NULL``), with a
    tenant override preferred over the global row when both match. Used by the
    bridge read paths to branch on ``is_telemetry`` and to get the telemetry
    slug. Returns ``None`` when the tenant or the definition cannot be
    resolved.
    """
    from app.models.biomarker_model import BiomarkerDefinition

    if not DATABASE_AVAILABLE or not code_or_slug:
        return None
    try:
        tid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
    except (ValueError, TypeError):
        return None

    stmt = (
        select(BiomarkerDefinition)
        .where(
            or_(
                BiomarkerDefinition.tenant_id == tid,
                BiomarkerDefinition.tenant_id.is_(None),
            ),
            or_(
                BiomarkerDefinition.code == code_or_slug,
                BiomarkerDefinition.slug == code_or_slug,
            ),
        )
        .order_by(BiomarkerDefinition.tenant_id.is_(None))
        .limit(1)
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def list_observations_latest(
    tenant_id: str | UUID,
    patient_id: str | UUID | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Latest observation **per biomarker** for a patient (DISTINCT ON).

    Unlike ``list_observations`` (latest N rows overall — a dense biomarker
    crowds out the rest), this returns one row per biomarker, ordered by
    effective time. Rows are deduplicated on ``biomarker_id``; unmapped rows
    (``biomarker_id IS NULL``) fall back to grouping by the FHIR ``code``
    JSONB. The bridge merges this with the telemetry latest-per-slug read.
    """
    if not DATABASE_AVAILABLE:
        return {"items": [], "total": 0}

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return {"items": [], "total": 0}

    predicates = [Observation.tenant_id == tenant_id]
    if patient_id is not None:
        try:
            pid = UUID(patient_id) if isinstance(patient_id, str) else patient_id
        except ValueError:
            return {"items": [], "total": 0}
        predicates.append(Observation.patient_id == pid)

    combined = and_(*predicates)

    dedup_expr = func.coalesce(
        cast(Observation.biomarker_id, String),
        Observation.code["coding"][0]["code"].astext,
    )

    async with AsyncSessionLocal() as session:
        count_query = select(func.count(func.distinct(dedup_expr))).where(combined)
        total = await session.execute(count_query)
        total_count = total.scalar() or 0

        query = (
            select(Observation)
            .where(combined)
            .distinct(dedup_expr)
            .order_by(dedup_expr, Observation.effective_datetime.desc().nullslast())
            .limit(limit)
        )
        result = await session.execute(query)
        items = result.scalars().all()

        obs_list = await _serialize_observations_with_ranges(session, items)

        return {
            "items": obs_list,
            "total": total_count,
        }


async def get_observation_history(
    tenant_id: str | UUID,
    patient_id: str | UUID,
    code: str,
    period: str = "last-6-months",
    limit: int = 1000,
) -> list[dict[str, Any]]:
    """Get observation history for a single patient+code pair.

    Dedicated lookup used by the ``/fhir/Observation/history`` endpoint.
    Tenant-scoped via the ``tenant_id`` parameter.
    """
    if not DATABASE_AVAILABLE:
        return []

    try:
        tenant_uuid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
    except (ValueError, TypeError):
        return []

    try:
        patient_uuid = UUID(patient_id) if isinstance(patient_id, str) else patient_id
    except (ValueError, TypeError):
        return []

    # Map the human-readable period token to a date cutoff.
    period_days = {
        "last-30-days": 30,
        "last-3-months": 90,
        "last-6-months": 180,
        "last-year": 365,
        "all": 3650,
    }.get(period, 180)

    from datetime import datetime, timedelta

    cutoff = datetime.now(UTC) - timedelta(days=period_days)

    combined = and_(
        Observation.tenant_id == tenant_uuid,
        Observation.subject["reference"].astext == f"Patient/{patient_uuid}",
        Observation.code["coding"][0]["code"].astext == str(code),
        Observation.effective_datetime >= cutoff,
    )

    async with AsyncSessionLocal() as session:
        query = (
            select(Observation)
            .where(combined)
            .order_by(Observation.effective_datetime.asc())
            .limit(limit)
        )
        result = await session.execute(query)
        items = result.scalars().all()

        out: list[dict[str, Any]] = []
        for item in items:
            try:
                if hasattr(item, "to_dict"):
                    out.append(item.to_dict())
            except Exception as e:
                logger.error(f"Error serializing observation {getattr(item, 'id', 'unknown')}: {e}")
        return out


async def create_diagnostic_report(
    report_data: dict, tenant_id: str | UUID
) -> DiagnosticReport | None:
    """Create a new diagnostic report"""
    if not DATABASE_AVAILABLE:
        return None

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return None

    new_report = DiagnosticReport(
        tenant_id=tenant_id,
        status=report_data.get("status", "final"),
        code=report_data.get("code") or {},
        subject=report_data.get("subject") or {},
        conclusion=report_data.get("conclusion"),
        effective_datetime=_parse_datetime(report_data.get("effective_datetime")),
        patient_id=coerce_patient_id(report_data.get("patient_id"), report_data.get("subject")),
    )
    assert_valid_fhir(new_report)

    async with AsyncSessionLocal() as session:
        session.add(new_report)
        await session.commit()
        await session.refresh(new_report)

    return new_report


async def get_diagnostic_report(
    report_id: str | UUID,
    tenant_id: str | UUID | None = None,
) -> DiagnosticReport | None:
    """Get diagnostic report by ID.

    ``tenant_id`` optionally scopes the lookup so cross-tenant reads are
    impossible at the service level. ``None`` preserves unscoped behaviour
    for internal callers that have already verified access.
    """
    if not DATABASE_AVAILABLE:
        return None

    if isinstance(report_id, str):
        try:
            report_id = UUID(report_id)
        except ValueError:
            return None

    predicates = [DiagnosticReport.id == report_id]
    if tenant_id is not None:
        try:
            tid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
        except (ValueError, TypeError):
            return None
        predicates.append(DiagnosticReport.tenant_id == tid)

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(DiagnosticReport).where(*predicates))
        return result.scalar_one_or_none()


async def create_medication(medication_data: dict, tenant_id: str | UUID) -> Medication | None:
    """Create a new medication"""
    if not DATABASE_AVAILABLE:
        return None

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return None

    # ORM-shape input (snake_case) — coerce types directly. The /fhir/* POST
    # endpoints speak ORM-shape; FHIR parsing lives only at the import boundary.
    subject = medication_data.get("subject") or {}

    patient_id = None
    patient_id_str = medication_data.get("patient_id") or _extract_patient_id(subject)
    if patient_id_str:
        with contextlib.suppress(ValueError, TypeError):
            patient_id = UUID(str(patient_id_str))

    if not patient_id:
        logger.error("Cannot create medication: No patient_id found")
        return None

    status_str = (medication_data.get("status") or "ACTIVE").upper()
    new_med = Medication(
        tenant_id=tenant_id,
        patient_id=patient_id,
        code=medication_data.get("code") or {},
        status=status_str,
        subject=subject,
        start_date=_parse_date(medication_data.get("start_date")),
        end_date=_parse_date(medication_data.get("end_date")),
        frequency=medication_data.get("frequency"),
        # A direct create is a user/import decision, not AI extraction output
        # (BUG-007); never fall back to the storage default.
        origin=ExtractionOrigin.MANUAL,
    )
    assert_valid_fhir(new_med)

    async with AsyncSessionLocal() as session:
        session.add(new_med)
        await session.commit()
        await session.refresh(new_med)

    # Automatically create medication reminders if timing is specified
    # (domain logic — reads the raw timing input, not the converted value)
    timing = medication_data.get("timing", {})
    repeat = timing.get("repeat", {})

    # Handle specific times (FHIR timeOfDay)
    times_of_day = repeat.get("timeOfDay", [])
    if not isinstance(times_of_day, list):
        times_of_day = [times_of_day]

    # Handle days of week (FHIR dayOfWeek)
    days_of_week = repeat.get("dayOfWeek", [])
    if not isinstance(days_of_week, list):
        days_of_week = [days_of_week]

    if patient_id and timing:
        await NotificationManager.sync_medication_triggers(
            patient_id=patient_id,
            medication_id=new_med.id,
            medication_name=new_med.code.get("text", "medication"),
            timing_data=timing,
            tenant_id=tenant_id,
            start_date=new_med.start_date,
            end_date=new_med.end_date,
            status=new_med.status,
        )

    return new_med


async def get_medication(
    medication_id: str | UUID,
    tenant_id: str | UUID | None = None,
) -> Medication | None:
    """Get medication by ID.

    ``tenant_id`` optionally scopes the lookup so cross-tenant reads are
    impossible at the service level. ``None`` preserves unscoped behaviour
    for internal callers that have already verified access.
    """
    if not DATABASE_AVAILABLE:
        return None

    if isinstance(medication_id, str):
        try:
            medication_id = UUID(medication_id)
        except ValueError:
            return None

    predicates = [Medication.id == medication_id]
    if tenant_id is not None:
        try:
            tid = UUID(tenant_id) if isinstance(tenant_id, str) else tenant_id
        except (ValueError, TypeError):
            return None
        predicates.append(Medication.tenant_id == tid)

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Medication).where(*predicates))
        return result.scalar_one_or_none()


async def list_medications(
    tenant_id: str | UUID,
    patient_id: str | UUID | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """List medications (with filtering and pagination)"""
    if not DATABASE_AVAILABLE:
        return {"items": [], "total": 0}

    try:
        if isinstance(tenant_id, str):
            tenant_id = UUID(tenant_id)
    except ValueError:
        return {"items": [], "total": 0}

    async with AsyncSessionLocal() as session:
        query = select(Medication).where(Medication.tenant_id == tenant_id)

        # Total count - simpler query
        count_query = select(func.count(Medication.id)).where(Medication.tenant_id == tenant_id)
        total = await session.execute(count_query)
        total_count = total.scalar() or 0

        # Deterministic order: without one, Postgres returns rows in arbitrary
        # physical order and paging (or any client that takes `items[0]`) can
        # shift between identical requests.
        query = query.order_by(Medication.created_at.asc(), Medication.id.asc())

        # Pagination
        query = query.limit(limit).offset(offset)
        result = await session.execute(query)
        items = result.scalars().all()

        med_list = []
        for item in items:
            try:
                if hasattr(item, "to_dict"):
                    med_list.append(item.to_dict())
                else:
                    med_list.append(str(item))
            except Exception as e:
                logger.error(f"Error serializing medication {getattr(item, 'id', 'unknown')}: {e}")
                med_list.append(
                    {
                        "id": str(getattr(item, "id", "")),
                        "error": "Serialization failed",
                    }
                )

        return {
            "items": med_list,
            "total": total_count,
        }


# LOINC codes for high-frequency wearable vitals that should default to telemetry
# routing when auto-creating a biomarker definition (heart rate, steps, SpO2).
# Must stay in sync with the Android app's HcType table
# (app/shared/.../HealthConnectMapper.kt).
_AUTO_CREATE_TELEMETRY_CODES = {"8867-4", "55423-8", "59408-5"}

#: ``meta_data`` key recording that an Observation's code could not be mapped
#: to the catalog (BUG-016). Kept out of the FHIR projection — it is a
#: write-path flag, like ``unit_unconverted``.
OBSERVATION_MAPPING_GAP_KEY = "mapping_gap"


def _observation_loinc_code(obs: Any) -> str | None:
    """Return the observation's LOINC code (first ``loinc.org`` coding), if any."""
    code = getattr(obs, "code", None) or {}
    if not isinstance(code, dict):
        return None
    for coding in code.get("coding") or []:
        if isinstance(coding, dict) and "loinc.org" in (coding.get("system") or ""):
            return coding.get("code")
    return None


def _observation_code_text(obs: Any) -> str | None:
    """Return the observation's ``code.text`` label, if any."""
    code = getattr(obs, "code", None) or {}
    if not isinstance(code, dict):
        return None
    return code.get("text") or None


def _alias_matches(text: str):
    """Case-insensitive exact match against a JSONB string-list alias column.

    ``aliases`` is a JSONB array, so ``cast(... AS TEXT)`` yields a value like
    ``["WBC", "Leukocytes"]``. Wrapping the lower-cased term in quotes keeps
    the match exact (a substring inside an alias does not match).
    """
    from app.models.biomarker_model import BiomarkerDefinition

    escaped = text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return func.lower(cast(BiomarkerDefinition.aliases, String)).like(f'%"{escaped}"%', escape="\\")


async def _match_biomarker_definition(
    db: Any,
    tenant_id: Any,
    loinc_code: str | None,
    text: str | None,
):
    """Resolve a catalog definition: LOINC exact first, then name, then alias.

    Each tier is resolved tenant-first, then against the global (NULL-tenant)
    catalog. Another tenant's rows are never considered, so a mapping in
    tenant B can never win for tenant A (BUG-016 / BUG-003).
    """
    from app.models.biomarker_model import BiomarkerDefinition

    scopes = []
    if tenant_id is not None:
        scopes.append(BiomarkerDefinition.tenant_id == tenant_id)
    scopes.append(BiomarkerDefinition.tenant_id.is_(None))

    async def _first(condition) -> Any | None:
        for scope in scopes:
            res = await db.execute(
                select(BiomarkerDefinition).where(condition, scope).order_by(BiomarkerDefinition.id)
            )
            bdef = res.scalars().first()
            if bdef is not None:
                return bdef
        return None

    if loinc_code:
        bdef = await _first(BiomarkerDefinition.code == loinc_code)
        if bdef is not None:
            return bdef

    if text:
        bdef = await _first(func.lower(BiomarkerDefinition.name) == text.lower())
        if bdef is not None:
            return bdef

        bdef = await _first(_alias_matches(text))
        if bdef is not None:
            return bdef

    return None


def _flag_mapping_gap(obs: Any) -> None:
    """Mark an unmapped facade Observation in ``meta_data`` (never drop it)."""
    code = _observation_loinc_code(obs)
    display = _observation_code_text(obs)
    meta = dict(getattr(obs, "meta_data", None) or {})
    meta[OBSERVATION_MAPPING_GAP_KEY] = {"code": code, "display": display}
    obs.meta_data = meta
    logger.warning(
        "Observation code=%r text=%r could not be mapped to a catalog biomarker; "
        "stored raw with mapping_gap recorded (BUG-016)",
        code,
        display,
    )


def _clear_mapping_gap(obs: Any) -> None:
    """Remove a stale mapping-gap flag once the code resolves to a biomarker."""
    meta = getattr(obs, "meta_data", None)
    if isinstance(meta, dict) and OBSERVATION_MAPPING_GAP_KEY in meta:
        meta = {k: v for k, v in meta.items() if k != OBSERVATION_MAPPING_GAP_KEY}
        obs.meta_data = meta or None


async def map_observation_for_facade(db: Any, obs: Any) -> bool:
    """Map one facade-written Observation, recording a gap when it cannot map.

    Reuses :func:`map_observations_to_biomarkers` (the same lookup the
    integration funnel uses) but never auto-creates a definition: a facade
    write whose code the catalog does not know is stored raw and flagged, so
    the trends surface never silently buckets it as "Unknown" (BUG-016).
    """
    await map_observations_to_biomarkers(db, [obs], auto_create_missing=False)
    if obs.biomarker_id is None:
        _flag_mapping_gap(obs)
        return False
    _clear_mapping_gap(obs)
    return True


async def map_observations_to_biomarkers(
    db, observations, auto_create_missing: bool = True
) -> dict[str, Any]:
    """Map raw FHIR observations from integrations to BiomarkerDefinitions.

    Creates new definitions if they do not exist, unless auto_create_missing
    is False.

    Returns a dict ``{"mapped": <int>, "dropped_invalid": <int>}`` so callers
    (sync endpoints, background task) can surface partial-success to the
    user instead of silently reporting zero results as "success".
    """
    import logging
    import re

    from app.models.biomarker_model import BiomarkerDefinition

    logger = logging.getLogger(
        __name__
    )  # Write-time FHIR gate: drop resources that cannot be projected to valid
    # FHIR before biomarker mapping/persistence. This single chokepoint covers
    # every integration route (background sync, manual sync, webhook, bridge,
    # and the FHIR-server provider's pull_now path) since they all funnel here.
    observations, dropped = validate_and_filter_observations(observations, logger)
    if dropped:
        logger.info("Dropped %d invalid observation(s) before biomarker mapping", dropped)

    from app.models.biomarker_model import Unit
    from app.services.biomarkers.observation_normalizer import normalize_observation_units

    # Shared per-call cache of raw-unit rows (symbol lower-cased -> Unit|None).
    units_by_symbol: dict[str, Unit | None] = {}

    for obs in observations:
        bdef: BiomarkerDefinition | None = None
        if not obs.biomarker_id and obs.code:
            loinc_code = _observation_loinc_code(obs)
            text = _observation_code_text(obs)

            # Tenant scope: resolve the observation's own tenant first, then the
            # global (NULL-tenant) catalog — NEVER another tenant's biomarker.
            # Without this, a sync in tenant B would link to tenant A's biomarker
            # for the same LOINC code, and the tenant-scoped catalog/details
            # lookup 404s ("biomarker not found") even though the row exists.
            # (audit: the cross-tenant link discovered via the mobile-app HR sync.)
            bdef = await _match_biomarker_definition(db, obs.tenant_id, loinc_code, text)
            tenant_scope = BiomarkerDefinition.tenant_id.is_(None) | (
                BiomarkerDefinition.tenant_id == obs.tenant_id
            )

            if not bdef and text and auto_create_missing:
                slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
                res = await db.execute(
                    select(BiomarkerDefinition).where(
                        BiomarkerDefinition.slug == slug,
                        tenant_scope,
                    )
                )
                bdef = res.scalars().first()

                if not bdef:
                    # Resolve the class-concept slug: vital signs
                    # ("rate"/"pressure") map to "vital-signs"; everything else
                    # falls back to "other" (which resolves to no concept ->
                    # ``class_concept_id`` is NULL).
                    class_slug = (
                        "vital-signs"
                        if "rate" in text.lower() or "pressure" in text.lower()
                        else "other"
                    )
                    from app.models.enums import ConceptKind
                    from app.services.catalog.concept_service import resolve_concept_by_slug

                    class_concept_id = await resolve_concept_by_slug(
                        db,
                        class_slug,
                        ConceptKind.BIOMARKER_CLASS,
                        tenant_id=obs.tenant_id,
                    )
                    # High-frequency wearable vitals default to telemetry routing so
                    # they land in the TimescaleDB store (not FHIR bloat). These are
                    # the LOINC codes the Android app's HcType table maps (heart rate,
                    # steps, SpO2). Weight/sleep stay FHIR (point-in-time / duration).
                    is_telemetry = loinc_code in _AUTO_CREATE_TELEMETRY_CODES
                    bdef = BiomarkerDefinition(
                        slug=slug,
                        coding_system="loinc" if loinc_code else "custom",
                        code=loinc_code,
                        name=text,
                        class_concept_id=class_concept_id,
                        is_telemetry=is_telemetry,
                        scope=CatalogScope.TENANT,
                        tenant_id=obs.tenant_id,
                    )
                    db.add(bdef)
                    await db.flush()
                    logger.info(
                        f"Auto-created catalog entry for {text} (slug: {slug}, telemetry={is_telemetry})"
                    )

            if bdef:
                # Hard value-shape contract (plan state-biomarkers Step 5):
                # validate value[x] against the biomarker's value_type before
                # accepting the link. STATE biomarkers reject value_quantity;
                # QUANTITY rejects a top-level valueCodeableConcept. On
                # mismatch we detach (clear biomarker_id) and log — the
                # observation remains an unmapped FHIR row rather than being
                # misassociated with a contract it can't satisfy.
                try:
                    validate_observation_value(
                        bdef,
                        value_quantity=obs.value_quantity,
                        value_string=obs.value_string,
                        value_codeable_concept=obs.value_codeable_concept,
                        component=obs.component,
                    )
                    obs.biomarker_id = bdef.id
                except Exception as exc:
                    logger.warning(
                        "Observation code=%s value-shape contract violation "
                        "for biomarker %s — detaching. Detail: %s",
                        obs.code,
                        bdef.slug,
                        exc,
                    )

        # BUG-008: one unit-normalization chokepoint for every inbound
        # observation (sync, webhook, bridge, FHIR pull). Runs after mapping so
        # the catalog's preferred unit — not the connector's guess — is the
        # conversion target. Never rewrites an existing ``normalized_value``.
        if obs.biomarker_id is not None:
            target_def = bdef
            if target_def is None or target_def.id != obs.biomarker_id:
                target_def = await db.get(BiomarkerDefinition, obs.biomarker_id)
            if target_def is not None:
                await normalize_observation_units(
                    db, obs, target_def, units_by_symbol=units_by_symbol
                )

    return {"mapped": len(observations), "dropped_invalid": dropped}
