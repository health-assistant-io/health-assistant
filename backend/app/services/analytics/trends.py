# ruff: noqa: SIM108,E501 -- ternary and long lines; reflow when touched
"""Biomarker trends (slug resolution, OHLC buckets, series assembly)."""

import logging
from types import SimpleNamespace

from app.services.analytics.status import (
    _get_observation_status,
)
from app.services.analytics.types import (
    _ALLOWED_TELEMETRY_BUCKETS,
    UTC,
    AsyncSession,
    BiomarkerAllowedState,
    BiomarkerDefinition,
    BiomarkerValueType,
    DocumentModel,
    ExaminationModel,
    Observation,
    datetime,
    is_safe_slug,
    re,
    select,
    selectinload,
)
from app.services.biomarkers.blood_pressure import (
    BP_DIASTOLIC_CODE,
    BP_PANEL_CODE,
    BP_SYSTOLIC_CODE,
)
from app.services.biomarkers.observation_normalizer import is_unit_unconverted
from app.services.biomarkers.reference_ranges import (
    active_condition_tags,
    compute_relative_score,
    lab_range_from_observation,
    pick_reference_range,
    range_status,
)
from app.services.fhir.fhir_helpers import _flatten_interpretation

logger = logging.getLogger(__name__)

_BP_MARKER_CODES = frozenset({BP_SYSTOLIC_CODE, BP_DIASTOLIC_CODE})


def _interpretation_status(interpretation) -> str:
    """Status from a FHIR interpretation, for a range with no numeric bounds.

    ``range_status`` can only compare against numbers. A resolved range that
    carries text but no parseable bounds (e.g. ``referenceRange: [{text: ...}]``)
    must not silently read as Normal: the UI's ``computeStatus`` falls back to
    the recorded interpretation, so the backend does the same.
    """
    text = (_flatten_interpretation(interpretation) or "").lower().strip()
    if text == "h" or "high" in text:
        return "High"
    if text == "l" or "low" in text:
        return "Low"
    if "warning" in text:
        return "Warning"
    if text == "a" or "abnormal" in text:
        return "Abnormal"
    return "Normal"


def _coding_codes(concept) -> list[str]:
    if not isinstance(concept, dict):
        return []
    return [
        coding["code"]
        for coding in concept.get("coding") or []
        if isinstance(coding, dict) and isinstance(coding.get("code"), str)
    ]


def _blood_pressure_marker_code(concept) -> str | None:
    for code in _coding_codes(concept):
        if code in _BP_MARKER_CODES:
            return code
    return None


def _component_views(obs, bio_by_code: dict):
    """One trend view per numeric ``component[]`` of a blood-pressure panel.

    A blood-pressure panel (``85354-9``) has no top-level value, so the
    numeric reader used to skip it entirely. Each component is projected as a
    standalone view: both markers then appear at the panel's single timestamp.
    Non-BP panels keep their existing behaviour (not expanded here).
    """
    component_codes = {
        code
        for component in getattr(obs, "component", None) or []
        if isinstance(component, dict)
        for code in _coding_codes(component.get("code"))
    }
    if (
        BP_PANEL_CODE not in _coding_codes(getattr(obs, "code", None))
        and not (component_codes & _BP_MARKER_CODES)
    ):
        return []
    views = []
    for component in getattr(obs, "component", None) or []:
        if not isinstance(component, dict):
            continue
        code = component.get("code")
        value_quantity = component.get("valueQuantity")
        if (
            not isinstance(code, dict)
            or not isinstance(value_quantity, dict)
            or value_quantity.get("value") is None
        ):
            continue
        b_def = next(
            (bio_by_code[c] for c in _coding_codes(code) if c in bio_by_code),
            None,
        )
        views.append(
            SimpleNamespace(
                id=obs.id,
                reading_id=getattr(obs, "reading_id", None),
                patient_id=getattr(obs, "patient_id", None),
                code=code,
                biomarker_id=b_def.id if b_def else None,
                biomarker=b_def,
                effective_datetime=obs.effective_datetime,
                value_quantity=value_quantity,
                value_string=None,
                value_codeable_concept=None,
                normalized_value=None,
                raw_value=None,
                relative_score=None,
                reference_range=component.get("referenceRange") or obs.reference_range,
                interpretation=component.get("interpretation") or obs.interpretation,
                performer=obs.performer,
                examination_id=obs.examination_id,
                document_id=obs.document_id,
                raw_unit_id=None,
                meta_data=getattr(obs, "meta_data", None),
                status=getattr(obs, "status", "final"),
                component=None,
                lab_reference_range=None,
            )
        )
    return views


def _expand_components(observations, bio_by_code: dict):
    """Replace a panel row with one view per marker component it carries."""
    expanded = []
    for obs in observations:
        views = _component_views(obs, bio_by_code)
        if views:
            expanded.extend(views)
        else:
            expanded.append(obs)
    return expanded


def _class_label(b_def) -> str | None:
    """The biomarker's class-concept name (the displayed clinical grouping).

    Class membership lives on ``class_concept_id``; the retired ``category``
    property was only ever a read of ``class_concept.name``.
    """
    concept = getattr(b_def, "class_concept", None) if b_def is not None else None
    return concept.name if concept is not None else None


async def get_biomarker_trends(
    tenant_id: str,
    biomarker_codes: str | None = None,
    period: str = "last-6-months",
    aggregation: str | None = None,
    patient_id: str | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    db: AsyncSession = None,
) -> dict:
    if not db:
        return {"biomarkers": []}

    query = select(Observation).where(Observation.tenant_id == tenant_id)
    if patient_id:
        query = query.where(Observation.subject["reference"].as_string() == f"Patient/{patient_id}")

    from app.models.biomarker_model import Unit

    if biomarker_codes:
        codes = [c.strip() for c in biomarker_codes.split(",")]
        import uuid

        from sqlalchemy import or_

        # Resolve the requested codes/slugs against the definition catalog so we
        # can expand the filter to include the matched definitions' names,
        # aliases, and LOINC codes. This is essential for catching UNMAPPED
        # observations (biomarker_id is NULL) whose stored code.text is the raw
        # lab label (e.g. "WBC", "Leukocytes") rather than the canonical slug.
        # Without this, the detail page shows "No historical data" even though
        # the unfiltered trends page resolves the same data via fallback.
        uuid_codes = []
        text_codes = []
        for c in codes:
            try:
                uuid.UUID(c)
                uuid_codes.append(c)
            except ValueError:
                text_codes.append(c)

        expanded_terms = list(text_codes)
        matched_def_ids = []
        matched_def_codes = set()

        def_filters = []
        if text_codes:
            def_filters.append(
                or_(
                    *[BiomarkerDefinition.slug.ilike(f"%{c}%") for c in text_codes],
                    *[BiomarkerDefinition.name.ilike(f"%{c}%") for c in text_codes],
                    *[BiomarkerDefinition.code.ilike(f"%{c}%") for c in text_codes],
                )
            )
        if uuid_codes:
            def_filters.append(BiomarkerDefinition.id.in_([uuid.UUID(u) for u in uuid_codes]))

        if def_filters:
            def_filter = or_(*def_filters)
            # Tenant isolation (BUG-003): only this tenant's overrides and the
            # global catalog may resolve a requested code/slug/name.
            def_res = await db.execute(
                select(BiomarkerDefinition).where(
                    def_filter,
                    (BiomarkerDefinition.tenant_id == tenant_id)
                    | BiomarkerDefinition.tenant_id.is_(None),
                )
            )
            for b in def_res.scalars().all():
                matched_def_ids.append(b.id)
                if b.code:
                    matched_def_codes.add(b.code)
                if b.name:
                    expanded_terms.append(b.name)
                if b.aliases:
                    expanded_terms.extend(a for a in b.aliases if a)

        # Deduplicate while preserving order
        seen = set()
        expanded_terms = [
            t for t in expanded_terms if not (t.lower() in seen or seen.add(t.lower()))
        ]

        # Join with BiomarkerDefinition to filter by slug (mapped observations)
        query = query.outerjoin(
            BiomarkerDefinition, Observation.biomarker_id == BiomarkerDefinition.id
        )

        filter_clauses = []
        # Match by expanded text terms (raw codes + definition names/aliases)
        for term in expanded_terms:
            filter_clauses.append(Observation.code["text"].as_string().ilike(f"%{term}%"))
        # Match by slug via the join (mapped observations)
        for code in text_codes:
            filter_clauses.append(BiomarkerDefinition.slug.ilike(f"%{code}%"))
        # BUG-013: a blood-pressure panel row carries its markers in
        # ``component[]`` and its top-level code is the panel LOINC code, so a
        # request filtered to the systolic/diastolic marker must still include
        # the panel row for the component expansion to run.
        requested_marker_codes = {
            code
            for code in (matched_def_codes | set(text_codes))
            if code in _BP_MARKER_CODES
        }
        if requested_marker_codes:
            from sqlalchemy import Text, cast

            for marker_code in requested_marker_codes:
                filter_clauses.append(
                    cast(Observation.component, Text).ilike(f'%"{marker_code}"%')
                )
        # Match by biomarker_id directly (mapped observations)
        if matched_def_ids:
            filter_clauses.append(Observation.biomarker_id.in_(matched_def_ids))

        query = query.where(or_(*filter_clauses))

    if start_date:
        query = query.where(Observation.effective_datetime >= start_date)
    if end_date:
        query = query.where(Observation.effective_datetime <= end_date)

    # Limit the total number of observations fetched to prevent massive unpaginated queries crashing the server
    # 2000 is usually enough for a single patient's trend history
    query = query.limit(2000)

    result = await db.execute(query)
    observations = result.scalars().all()

    # Fetch Biomarker Definitions and their Groups
    #
    # Tenant scope (BUG-003): a tenant may override a global definition while
    # sharing its LOINC code/slug/name. Reading every tenant's rows let a
    # foreign definition win the code/slug map and leak its slug, name and
    # ranges into this tenant's chart. Read only this tenant's rows plus the
    # global (NULL-tenant) catalog, tenant rows first so the override wins.
    bio_defs_query = (
        select(BiomarkerDefinition, Unit.symbol.label("unit_symbol"))
        .outerjoin(Unit, BiomarkerDefinition.preferred_unit_id == Unit.id)
        .where(
            (BiomarkerDefinition.tenant_id == tenant_id)
            | BiomarkerDefinition.tenant_id.is_(None)
        )
        # Tenant rows first (the override wins the first-wins maps below),
        # then a stable tiebreak: without it a catalog that holds two rows
        # for one code/slug resolves by physical row order, so the same
        # chart can flip series between requests.
        .order_by(
            BiomarkerDefinition.tenant_id.is_(None),
            BiomarkerDefinition.created_at,
            BiomarkerDefinition.id,
        )
        .options(selectinload(BiomarkerDefinition.reference_ranges))
        # allowed_states is needed to (a) detect STATE biomarkers and (b)
        # resolve display + is_normal for the trends response. Without this
        # eager load, every state observation would be silently dropped
        # (the numeric-only branch below returns None for them).
        .options(
            selectinload(BiomarkerDefinition.allowed_states).selectinload(
                BiomarkerAllowedState.state
            )
        )
    )
    bio_defs_res = await db.execute(bio_defs_query)
    bio_defs_rows = bio_defs_res.all()
    bio_map_def = {}
    for b, symbol in bio_defs_rows:
        # Attach symbol to the object dynamically for easier access in loop
        b.preferred_unit_symbol = symbol
        bio_map_def[b.id] = b

    # First-wins maps: the query returns the tenant row before the global row,
    # so a shared code/slug/name keeps the tenant override. Global rows still
    # fill names/aliases the tenant override does not declare.
    bio_slug_map = {}
    bio_name_map = {}
    for b in bio_map_def.values():
        slug = getattr(b, "slug", None)
        if slug and slug not in bio_slug_map:
            bio_slug_map[slug] = b
        name = (getattr(b, "name", "") or "").lower()
        if name and name not in bio_name_map:
            bio_name_map[name] = b
        for alias in getattr(b, "aliases", None) or []:
            alias_key = (alias or "").lower()
            if alias_key and alias_key not in bio_name_map:
                bio_name_map[alias_key] = b

    # BUG-013: a blood-pressure panel row stores its markers in ``component[]``
    # and has no top-level value. Expand it into one view per marker (resolved
    # by the component's LOINC code) so both the systolic and the diastolic
    # series render from the panel's single timestamp.
    bio_code_map = {}
    for b in bio_map_def.values():
        code = getattr(b, "code", None)
        if code and code not in bio_code_map:
            bio_code_map[code] = b
    observations = _expand_components(observations, bio_code_map)

    # Stratified reference ranges (audit B9/F3): load the patient once so the
    # fallback range below can be resolved by sex/age instead of using the
    # single global definition range (which gave wrong status for anyone
    # outside the "default" demographic).
    _patient_ctx = None
    if patient_id:
        import uuid as _uuid

        from app.models.fhir import Patient

        try:
            _pid = _uuid.UUID(str(patient_id))
        except ValueError:
            _pid = None
        if _pid is not None:
            _patient_ctx = (
                await db.execute(
                    select(Patient).where(
                        Patient.id == _pid, Patient.tenant_id == tenant_id
                    )
                )
            ).scalar_one_or_none()

    # ``applies_to`` (pregnancy/…) is honoured from the patient's active
    # clinical journeys, resolved once for the whole trends loop.
    _patient_conditions: set[str] = set()
    if _patient_ctx is not None:
        _condition_map = await active_condition_tags(
            db, {_patient_ctx.id}, tenant_id=tenant_id
        )
        _patient_conditions = _condition_map.get(_patient_ctx.id, set())

    # Fetch clinical groups via concept_edges (MEMBER_OF) — replaces the old
    # BiomarkerGroup/BiomarkerGroupMember tables. A biomarker may belong to one
    # or more panel concepts; we group by the destination concept's name.
    from app.models.concept_model import Concept, ConceptEdge
    from app.models.enums import (
        ConceptRelationType,
        EdgeApprovalStatus,
        EdgeEndpointType,
    )

    edges_res = await db.execute(
        select(ConceptEdge).where(
            ConceptEdge.src_type == EdgeEndpointType.BIOMARKER,
            ConceptEdge.relation == ConceptRelationType.MEMBER_OF,
            ConceptEdge.status == EdgeApprovalStatus.APPROVED,
        )
    )
    all_edges = edges_res.scalars().all()
    panel_ids = {e.dst_id for e in all_edges}

    panel_name_map: dict = {}
    if panel_ids:
        panel_res = await db.execute(
            select(Concept.id, Concept.name).where(Concept.id.in_(panel_ids))
        )
        panel_name_map = dict(panel_res.all())

    # Map biomarker_id to list of group (panel) names
    bio_to_groups = {}
    for edge in all_edges:
        g_name = panel_name_map.get(edge.dst_id)
        if g_name:
            bio_to_groups.setdefault(edge.src_id, []).append(g_name)

    # Optimize queries by fetching everything we need for exam info in one go
    # Only fetch doc_ids we actually care about
    doc_ids = list({obs.document_id for obs in observations if obs.document_id})
    exam_info_map = {}

    if doc_ids:
        from app.models.concept_model import Concept as _Concept

        # Do it in chunks if there are too many documents
        chunk_size = 500
        for i in range(0, len(doc_ids), chunk_size):
            chunk = doc_ids[i : i + chunk_size]
            doc_query = await db.execute(
                select(
                    DocumentModel.id,
                    ExaminationModel.id.label("exam_id"),
                    ExaminationModel.examination_date,
                    _Concept.name.label("exam_category"),
                    DocumentModel.entities,
                )
                .outerjoin(
                    ExaminationModel,
                    DocumentModel.examination_id == ExaminationModel.id,
                )
                .outerjoin(
                    _Concept,
                    ExaminationModel.category_concept_id == _Concept.id,
                )
                .where(DocumentModel.id.in_(chunk))
            )
            for row in doc_query.all():
                doc_id = row[0]
                exam_id = row[1]
                exam_date = row[2]
                exam_cat = row[3]
                entities = row[4]

                category = "other"
                if entities and "document_category" in entities:
                    from app.core.constants import DOCUMENT_CATEGORIES

                    cat_name = entities["document_category"].lower()
                    for cat in DOCUMENT_CATEGORIES:
                        if cat["name"].lower() in cat_name or cat["id"] in cat_name:
                            category = cat["id"]
                            break

                exam_info_map[doc_id] = {
                    "date": exam_date,
                    "category": category,
                    "exam_id": str(exam_id) if exam_id else None,
                    "exam_name": exam_cat or "General Visit",
                }

    trends = {}
    # BUG-013: one reading must not be counted twice when a source sends both a
    # panel row and its separate component rows. The key is
    # (patient, marker, timestamp) — the grouped rows and the panel share the
    # same single timestamp after ``group_blood_pressure_readings``.
    bp_reading_seen: set[tuple] = set()
    from datetime import datetime

    for obs in observations:
        name = obs.code.get("text", "Unknown")
        # Get definition info
        b_def = bio_map_def.get(obs.biomarker_id)

        # Use slug as key if available, otherwise fallback to lowercase name
        if b_def and b_def.slug:
            key = b_def.slug
        else:
            key = name.lower()
            # If we don't have a direct b_def by ID, try to find it by slug or name/alias
            if not b_def:
                # Try by slug
                b_def = bio_slug_map.get(key)
                if not b_def:
                    # Try by direct name/alias match
                    b_def = bio_name_map.get(key)

                # Try variants (e.g. "White Blood Cell (WBC)" -> "White Blood Cell")
                if not b_def and "(" in key:
                    stripped = re.sub(r"\(.*?\)", "", key).strip()
                    b_def = bio_name_map.get(stripped) or bio_slug_map.get(stripped)

                # Try stripping plural
                if not b_def and key.endswith("s"):
                    b_def = bio_name_map.get(key[:-1]) or bio_slug_map.get(key[:-1])

                if b_def:
                    # Update key to the official slug
                    key = b_def.slug

        # Prefer the canonical biomarker definition name (clean, standardized)
        # over the raw observation code.text, which may be unformatted lab/OCR
        # output (e.g. "GLUCOSE (FASTING)"). Keeps the list consistent with the
        # biomarker detail page, which shows the definition name.
        if b_def and b_def.name:
            name = b_def.name

        if key not in trends:
            trends[key] = []

        technical_category = _class_label(b_def) or "other"

        # Clinical Groups mapping with fallback to technical category
        clinical_groups = bio_to_groups.get(obs.biomarker_id) if obs.biomarker_id else None
        if not clinical_groups and b_def:
            clinical_groups = bio_to_groups.get(b_def.id)

        if not clinical_groups:
            fallback = _class_label(b_def)
            clinical_groups = [fallback] if fallback else ["Uncategorized"]

        # STATE biomarkers carry their value in valueCodeableConcept (the
        # numeric columns are NULL by design — see fhir_service.create_observation).
        # Resolve to a (display, code, is_normal) tuple so the trends response
        # has the same richness as the QUANTITY path. Falls through to the
        # numeric branch when the coding can't be parsed (defensive — shouldn't
        # happen for validated writes).
        state_display: str | None = None
        state_code: str | None = None
        state_system: str | None = None
        state_is_normal: bool | None = None
        is_state_biomarker = (
            b_def is not None and getattr(b_def, "value_type", None) == BiomarkerValueType.STATE
        )
        if is_state_biomarker:
            from app.services.biomarkers.observation_value_validator import _extract_coding_pair

            pair = _extract_coding_pair(obs.value_codeable_concept)
            if pair is not None:
                state_code, state_system = pair
                # Resolve display + is_normal from the biomarker's allowed_states.
                for allowed in b_def.allowed_states or []:
                    if (
                        allowed.state is not None
                        and allowed.state.code == state_code
                        and allowed.state.system == state_system
                    ):
                        state_display = allowed.state.display or state_code
                        state_is_normal = bool(allowed.is_normal)
                        break
                if state_display is None:
                    # Fall back to the coding's own display, then the bare code.
                    coding = (
                        obs.value_codeable_concept.get("coding")
                        if isinstance(obs.value_codeable_concept, dict)
                        else None
                    )
                    if isinstance(coding, list) and coding and isinstance(coding[0], dict):
                        state_display = coding[0].get("display") or state_code
                    else:
                        state_display = state_code
                # Use the display string as ``val`` so downstream consumers
                # (KPI strip, history table) that expect a value get something
                # meaningful. The dedicated state_* fields carry the
                # machine-readable contract.
                val = state_display
            else:
                val = None
        else:
            val = getattr(obs, "normalized_value", None)
            if val is None:
                val = getattr(obs, "raw_value", None)
            if val is None and obs.value_quantity:
                val = obs.value_quantity.get("value")

        if val is not None:
            obs_date = obs.effective_datetime
            source_category = "other"
            exam_id = None
            exam_name = None

            # A row the unit chokepoint could not convert (BUG-008) keeps its
            # printed unit. Its value must never be compared against a
            # catalog range expressed in the preferred unit.
            unit_unconverted = is_unit_unconverted(obs)

            # One resolver for both surfaces (BUG-015): printed lab range →
            # stratified catalog row (sex/age/unit/applies_to) → default.
            # A row the unit chokepoint could not convert (BUG-008) keeps its
            # printed unit, so its catalog range is not comparable — only its
            # own printed range may be used.
            rows = getattr(b_def, "reference_ranges", None) or [] if b_def else []
            # The compared value is the normalized value when present, which
            # the chokepoint converted to the catalog's preferred unit — so a
            # unit-scoped row must be matched against that unit, exactly as
            # ``resolve_for_observation`` does. Using the raw unit here made
            # trends and the observations API resolve different rows (BUG-015).
            resolved_unit_id = getattr(obs, "raw_unit_id", None)
            if getattr(obs, "normalized_value", None) is not None and b_def is not None:
                resolved_unit_id = getattr(b_def, "preferred_unit_id", None) or resolved_unit_id
            resolved = pick_reference_range(
                None if unit_unconverted else b_def,
                [] if unit_unconverted else rows,
                sex=getattr(_patient_ctx, "sex_at_birth", None)
                or getattr(_patient_ctx, "gender", None),
                age=getattr(_patient_ctx, "age", None),
                unit_id=resolved_unit_id,
                lab_range=lab_range_from_observation(obs),
                conditions=_patient_conditions,
            )
            ref_range_min = resolved.low if resolved is not None else None
            ref_range_max = resolved.high if resolved is not None else None
            ref_range_source = resolved.source if resolved is not None else None
            ref_range_unit = None
            if resolved is not None:
                ref_range_unit = resolved.unit_symbol or (
                    obs.value_quantity.get("unit") if obs.value_quantity else None
                )
            ref_range_id = resolved.reference_range_id if resolved is not None else None

            if resolved is not None and resolved.text:
                ref_range_text = resolved.text
            elif ref_range_min is not None and ref_range_max is not None:
                ref_range_text = f"{ref_range_min} - {ref_range_max}"
            elif ref_range_min is not None:
                ref_range_text = f"> {ref_range_min}"
            elif ref_range_max is not None:
                ref_range_text = f"< {ref_range_max}"
            else:
                ref_range_text = "--"

            # Score against the same resolved range the status uses, so the
            # stored/returned relative score and the badge agree.
            relative_score = (
                compute_relative_score(val, ref_range_min, ref_range_max)
                if not is_state_biomarker and isinstance(val, (int, float))
                else None
            )

            # Priority 1: Use direct examination_id if present
            exam_id = str(obs.examination_id) if obs.examination_id else None

            # Priority 2: Use document linkage if direct exam_id is missing
            if not exam_id and obs.document_id and obs.document_id in exam_info_map:
                info = exam_info_map[obs.document_id]
                exam_date = info["date"]
                source_category = info["category"]
                exam_id = info["exam_id"]
                exam_name = info["exam_name"]
                if exam_date:
                    obs_date = datetime.combine(exam_date, datetime.min.time(), tzinfo=UTC)
            elif exam_id:
                # If we have direct exam_id, we might still want the name from the map if it's there
                # Or we could fetch it, but for now we try to find it in the map
                for info in exam_info_map.values():
                    if info["exam_id"] == exam_id:
                        exam_name = info["exam_name"]
                        source_category = info["category"]
                        break

            # Determine source type and source name
            source_type = "unknown"
            source_name = "Manual Entry"
            source_id = None

            if exam_id:
                source_type = "examination"
                source_name = exam_name or "Clinical Examination"
            elif obs.document_id:
                source_type = "document"
                source_name = "Uploaded Document"
            elif obs.performer and isinstance(obs.performer, list) and len(obs.performer) > 0:
                p = obs.performer[0]
                if p.get("type") == "Integration":
                    source_type = "integration"
                    source_name = p.get("display") or "Integration"
                    ref = p.get("reference", "")
                    if ref.startswith("Integration/"):
                        source_id = ref.split("/")[1]
                    else:
                        source_id = source_name  # Fallback to domain if no UUID stored

            # For STATE biomarkers we already resolved (display, is_normal)
            # above; skip the numeric status computation (it would also try
            # to read obs.biomarker.allowed_states, which may not be eager-
            # loaded on the Observation relationship).
            if is_state_biomarker:
                status = (
                    "Normal"
                    if state_is_normal is True
                    else "Abnormal"
                    if state_is_normal is False
                    else "Unknown"
                )
            elif resolved is not None and isinstance(val, (int, float)):
                if ref_range_min is None and ref_range_max is None:
                    # Text-only range: nothing to compare against, so use the
                    # recorded interpretation the UI also falls back to.
                    status = _interpretation_status(getattr(obs, "interpretation", None))
                else:
                    # Compare against exactly the resolved bounds the response
                    # exposes — the same algorithm the UI badge runs.
                    status = range_status(val, ref_range_min, ref_range_max)
            else:
                status = (
                    "Unknown"
                    if unit_unconverted and ref_range_min is None and ref_range_max is None
                    else await _get_observation_status(name, val, obs, ref_range_min, ref_range_max)
                )

            marker_code = _blood_pressure_marker_code(obs.code)
            if marker_code is not None:
                # Key on the reading, not the timestamp: one reading's panel
                # and its marker row share a reading_id and must collapse,
                # while two separate readings of the same marker (minutes
                # apart, same canonical time after grouping) must both
                # survive.
                bp_key = (
                    str(getattr(obs, "patient_id", None)),
                    marker_code,
                    str(getattr(obs, "reading_id", None))
                    or (obs_date.isoformat() if obs_date else None),
                )
                if bp_key in bp_reading_seen:
                    continue
                bp_reading_seen.add(bp_key)

            trends[key].append(
                {
                    "observation_id": str(obs.id),
                    "date": obs_date.isoformat() if obs_date else "",
                    "value": val,
                    "unit": obs.value_quantity.get("unit", "") if obs.value_quantity else "",
                    "name": name,
                    "status": status,
                    "biomarker_id": str(obs.biomarker_id)
                    if obs.biomarker_id
                    else (str(b_def.id) if b_def else None),
                    "reference_range_min": ref_range_min,
                    "reference_range_max": ref_range_max,
                    "reference_range_text": ref_range_text,
                    # Resolved-range provenance (BUG-015): lab / stratified /
                    # default, the stratified row and the unit it is scoped to.
                    "reference_range_source": ref_range_source,
                    "reference_range_unit": ref_range_unit,
                    "reference_range_id": ref_range_id,
                    "relative_score": relative_score,
                    "source_type": source_type,
                    "source_name": source_name,
                    "source_id": source_id,
                    "source_category": source_category,
                    "technical_category": technical_category,
                    "clinical_groups": clinical_groups,
                    "examination_id": exam_id,
                    "examination_name": exam_name,
                    # STATE-only contract (mirrors the useBiomarkers
                    # observations path). QUANTITY rows leave these null so
                    # the frontend can branch on presence.
                    "value_type": "state" if is_state_biomarker else "quantity",
                    "state": state_code if is_state_biomarker else None,
                    "state_display": state_display if is_state_biomarker else None,
                    "state_system": state_system if is_state_biomarker else None,
                    "state_is_normal": state_is_normal if is_state_biomarker else None,
                }
            )

    # Telemetry Data Aggregation using TimescaleDB
    from datetime import datetime, timedelta

    from sqlalchemy import text

    now = datetime.now(UTC)

    PERIOD_MAPPING = {
        "last-1-hour": {"delta": timedelta(hours=1), "bucket": "1 minute"},
        "last-6-hours": {"delta": timedelta(hours=6), "bucket": "5 minutes"},
        "last-24-hours": {"delta": timedelta(days=1), "bucket": "15 minutes"},
        "last-7-days": {"delta": timedelta(days=7), "bucket": "1 hour"},
        "last-30-days": {"delta": timedelta(days=30), "bucket": "1 day"},
        "last-90-days": {"delta": timedelta(days=90), "bucket": "1 day"},
        "last-12-months": {"delta": timedelta(days=365), "bucket": "1 week"},
        "last-year": {"delta": timedelta(days=365), "bucket": "1 week"},
        "last-6-months": {"delta": timedelta(days=180), "bucket": "1 day"},
        "all-time": {"delta": timedelta(days=3650), "bucket": "1 month"},
    }

    config = PERIOD_MAPPING.get(period, PERIOD_MAPPING["last-6-months"])

    effective_start_date = start_date if start_date else (now - config["delta"])
    effective_end_date = end_date if end_date else now

    bucket = aggregation if aggregation else config["bucket"]
    if start_date and end_date and not aggregation:
        # Auto-calculate a sensible bucket if custom dates are provided without one
        delta_days = (effective_end_date - effective_start_date).days
        if delta_days <= 1:
            bucket = "15 minutes"
        elif delta_days <= 7:
            bucket = "1 hour"
        elif delta_days <= 90:
            bucket = "1 day"
        elif delta_days <= 365:
            bucket = "1 week"
        else:
            bucket = "1 month"

    telemetry_slugs = []
    telemetry_defs = {}
    for b in bio_map_def.values():
        if getattr(b, "is_telemetry", False):
            telemetry_slugs.append(b.slug)
            telemetry_defs[b.slug] = b

    if biomarker_codes:
        codes = [c.strip() for c in biomarker_codes.split(",")]
        import uuid

        uuid_codes = []
        text_codes = []
        for c in codes:
            try:
                uuid.UUID(c)
                uuid_codes.append(c)
            except ValueError:
                text_codes.append(c)

        if uuid_codes:
            # Resolve UUIDs to slugs for telemetry querying
            def_res = await db.execute(
                select(BiomarkerDefinition.slug).where(
                    BiomarkerDefinition.id.in_([uuid.UUID(u) for u in uuid_codes])
                )
            )
            text_codes.extend([s for s in def_res.scalars().all() if s])

        telemetry_to_query = [
            s for s in telemetry_slugs if any(c.lower() in s.lower() for c in text_codes)
        ]
    else:
        telemetry_to_query = telemetry_slugs

    for slug in telemetry_to_query:
        # Defense-in-depth: even though ``slug`` is now a bind parameter
        # (not an identifier/literal), refuse to query for obviously bogus
        # slugs. Schema validation should have prevented them at write time,
        # but rows may pre-date that guard or arrive via the AI pipeline /
        # import path.
        if not is_safe_slug(slug):
            logger.warning(
                "Skipping telemetry query for unsafe biomarker slug %r",
                slug,
            )
            continue

        # Long-format hypertable: pick the source table by requested bucket.
        # When the bucket exactly matches a continuous aggregate's resolution,
        # query the CAgg (pre-computed, fast on long horizons). Otherwise
        # fall back to the raw hypertable with live ``time_bucket_gapfill``.
        # The CAgg path covers every current and future telemetry biomarker
        # via ``WHERE slug = :slug`` — no per-metric branching.
        if bucket == "1 hour":
            table_name = "telemetry_hourly_scoped"
            time_col = "bucket"
            avg_expr = "AVG(avg_val)"
            max_expr = "MAX(max_val)"
            min_expr = "MIN(min_val)"
        elif bucket == "1 day":
            table_name = "telemetry_daily_scoped"
            time_col = "bucket"
            avg_expr = "AVG(avg_val)"
            max_expr = "MAX(max_val)"
            min_expr = "MIN(min_val)"
        elif bucket == "1 month":
            table_name = "telemetry_monthly_scoped"
            time_col = "bucket"
            avg_expr = "AVG(avg_val)"
            max_expr = "MAX(max_val)"
            min_expr = "MIN(min_val)"
        else:
            # Raw hypertable horizons (no matching continuous aggregate).
            # Read through the GUC-filtered scoped view, never the raw
            # ``telemetry_data`` hypertable: it cannot carry RLS (Timescale
            # refuses it on compressed hypertables), so the view plants the
            # context filter inside its definition (ADR 0054 phase 11).
            table_name = "telemetry_live_scoped"
            time_col = "timestamp"
            avg_expr = "AVG(value)"
            max_expr = "MAX(value)"
            min_expr = "MIN(value)"

        # Validate the bucket interval against a strict whitelist.
        # The value is interpolated into INTERVAL '{bucket}' (PostgreSQL
        # INTERVAL literals don't accept bind parameters). The default comes
        # from PERIOD_MAPPING but an API caller can pass aggregation=...,
        # so we must guard against arbitrary strings here.
        safe_bucket = bucket if bucket in _ALLOWED_TELEMETRY_BUCKETS else "1 hour"

        sql = f"""
            SELECT
                time_bucket_gapfill(
                    INTERVAL '{safe_bucket}',
                    {time_col},
                    CAST(:start_date AS timestamptz),
                    CAST(:end_date AS timestamptz)
                ) AS bucket,
                device_id,
                {avg_expr} as avg_val,
                {max_expr} as max_val,
                {min_expr} as min_val
            FROM {table_name}
            WHERE tenant_id = CAST(:tenant_id AS uuid)
              AND {time_col} >= CAST(:start_date AS timestamptz)
              AND {time_col} <= CAST(:end_date AS timestamptz)
              AND slug = :slug
            GROUP BY 1, device_id
            ORDER BY 1
        """

        try:
            res = await db.execute(
                text(sql),
                {
                    "tenant_id": tenant_id,
                    "start_date": effective_start_date,
                    "end_date": effective_end_date,
                    "slug": slug,
                },
            )
            rows = res.all()

            if rows:
                if slug not in trends:
                    trends[slug] = []

                b_def = telemetry_defs[slug]
                technical_category = _class_label(b_def) or "other"

                clinical_groups = bio_to_groups.get(b_def.id) if b_def else None
                if not clinical_groups:
                    fallback = _class_label(b_def)
                    clinical_groups = [fallback] if fallback else ["Telemetry"]

                for row in rows:
                    bucket_date = row.bucket
                    device_id = row.device_id
                    avg_val = row.avg_val
                    max_val = row.max_val
                    min_val = row.min_val

                    if avg_val is None:
                        continue  # Gapfill returned null

                    trends[slug].append(
                        {
                            "date": bucket_date.isoformat() if bucket_date else "",
                            "value": round(avg_val, 2),
                            "max_value": round(max_val, 2),
                            "min_value": round(min_val, 2),
                            "unit": getattr(b_def, "preferred_unit_symbol", ""),
                            "name": b_def.name if b_def else slug,
                            "status": "Normal",
                            "biomarker_id": str(b_def.id) if b_def else None,
                            "reference_range_min": b_def.reference_range_min if b_def else None,
                            "reference_range_max": b_def.reference_range_max if b_def else None,
                            "reference_range_text": f"{b_def.reference_range_min} - {b_def.reference_range_max}"
                            if b_def and b_def.reference_range_min
                            else "--",
                            "reference_range_source": "default" if b_def else None,
                            "reference_range_unit": getattr(b_def, "preferred_unit_symbol", None),
                            "reference_range_id": None,
                            "relative_score": None,
                            "source_type": "telemetry",
                            "source_name": device_id or "IoT Device",
                            "source_id": None,
                            "source_category": "telemetry",
                            "technical_category": technical_category,
                            "clinical_groups": clinical_groups,
                            "examination_id": None,
                            "examination_name": None,
                        }
                    )
        except Exception as e:
            logger.error(f"Failed to query telemetry data for '{slug}': {e}", exc_info=True)
            # If timescale is not perfectly configured or missing data, skip
            pass

    for key in trends:
        trends[key].sort(key=lambda x: x["date"])

    return {"biomarkers": trends}
