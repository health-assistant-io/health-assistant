"""Coding-system registry (plan 80 §5.15 / P2.7).

The registry is app-owned data: one row per system, one lookup module, no
second enum.  These tests pin the row shape, the id↔URI round-trip, the
legacy enum alias, the FHIR facade resolution and the widened column type.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.coding_systems import export_json
from app.facade import terminology
from app.models.biomarker_model import BiomarkerDefinition
from app.models.coding_system import (
    BY_ID,
    BY_URI,
    CODING_SYSTEMS,
    KINDS,
    CodingSystemType,
    CodingSystemValue,
    get_coding_system,
    is_registered,
    uri_for,
)
from app.models.enums import CodingSystem
from app.services.coding_systems import published_coding_systems

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = _REPO_ROOT / "contracts" / "coding-systems.json"
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def test_registry_ids_are_unique_lowercase_and_uri_unique():
    ids = [entry.id for entry in CODING_SYSTEMS]
    uris = [entry.uri for entry in CODING_SYSTEMS]
    assert len(ids) == len(set(ids))
    assert len(uris) == len(set(uris))
    assert all(entry.id == entry.id.lower() for entry in CODING_SYSTEMS)
    assert all(re.match(r"^[a-z][a-z0-9-]*$", entry.id) for entry in CODING_SYSTEMS)


def test_registry_rows_carry_the_full_shape():
    for entry in CODING_SYSTEMS:
        assert entry.label
        assert entry.uri
        assert entry.kind in KINDS
        assert entry.licence
        assert _HEX.match(entry.colour), entry
        assert entry.lookup_url is None or "{code}" in entry.lookup_url, entry
        assert isinstance(entry.fhir_published, bool)
        assert entry.notice_ref is None or entry.notice_ref.startswith("NOTICE")


def test_committed_contract_matches_the_python_registry(tmp_path):
    """The web client imports `contracts/coding-systems.json`; it cannot drift.

    The contract is the Python registry serialized by `export_json()`.  A new
    registry row (or a licence/notice edit) without regenerating the file turns
    this red, so a backend-only system can no longer render as unknown in the UI.
    """
    generated = tmp_path / "coding-systems.json"
    generated.write_text(export_json(), encoding="utf-8")
    assert _CONTRACT.is_file(), f"missing committed contract: {_CONTRACT}"
    assert _CONTRACT.read_bytes() == generated.read_bytes(), (
        "contracts/coding-systems.json is stale — regenerate with "
        "`cd backend && python -m app.core.coding_systems > ../contracts/coding-systems.json`"
    )


def test_every_notice_ref_names_the_shipped_notice_file():
    """A display reference must resolve; `NOTICE.md` does not exist."""
    for entry in CODING_SYSTEMS:
        if entry.notice_ref is None:
            continue
        target = entry.notice_ref.split("#", 1)[0]
        assert (_REPO_ROOT / target).is_file(), entry.notice_ref


def test_snomed_is_licensed_as_the_ips_terminology():
    """The pack ships SNOMED IPS 2024-12 under CC BY 4.0 (decision 0078 §8)."""
    snomed = BY_ID["snomed"]
    assert snomed.licence == "CC-BY-4.0"
    assert snomed.notice_ref == "NOTICE"


def test_id_and_uri_round_trip():
    for entry in CODING_SYSTEMS:
        assert get_coding_system(entry.id) is entry
        assert get_coding_system(entry.uri) is entry
        assert uri_for(entry.id) == entry.uri
        assert is_registered(entry.id)
        assert is_registered(entry.uri)


def test_unknown_values_are_not_registered():
    assert get_coding_system("not-a-system") is None
    assert get_coding_system("http://example.org/not-registered") is None
    assert uri_for("not-a-system") is None
    assert not is_registered("not-a-system")


def test_legacy_enum_resolves_through_the_registry():
    for member in (CodingSystem.LOINC, CodingSystem.SNOMED, CodingSystem.CUSTOM):
        assert member.fhir_system == BY_ID[member.value].uri


def test_mondo_is_the_new_system_fixture():
    """MONDO needs one registry row, no enum member, no migration."""
    mondo = get_coding_system("mondo")
    assert mondo is not None
    assert mondo.uri == "http://purl.obolibrary.org/obo/mondo"
    assert mondo.fhir_published is False
    assert CodingSystemValue("mondo").fhir_system == mondo.uri
    assert "mondo" not in CodingSystem.__members__


def test_published_vocabularies_come_from_the_registry():
    published = {entry.id for entry in published_coding_systems()}
    assert {"loinc", "snomed", "icd10", "icd10cm", "cvx", "hl7-v3"} <= published
    assert "custom" not in published


def test_fhir_facade_uses_the_registry_uri():
    icd10 = BY_ID["icd10"]
    codesystem = terminology._build_codesystem([])
    valueset = terminology._build_valueset([])
    assert codesystem["identifier"][0]["value"] == icd10.uri
    assert valueset["compose"]["include"][0]["system"] == icd10.uri


def test_widened_column_accepts_any_registered_id():
    column_type = BiomarkerDefinition.__table__.c.coding_system.type
    assert isinstance(column_type, CodingSystemType)
    assert column_type.impl.length == 50
    assert column_type.process_bind_param("mondo", None) == "MONDO"
    value = column_type.process_result_value("MONDO", None)
    assert isinstance(value, CodingSystemValue)
    assert value == "mondo"
    assert value.fhir_system == BY_URI["http://purl.obolibrary.org/obo/mondo"].uri


def test_the_pure_registry_imports_without_the_orm():
    """The pack gate imports the registry under an interpreter with no ORM."""
    script = (
        "import sys\n"
        "sys.modules['sqlalchemy'] = None\n"
        "from app.core.coding_systems import CODING_SYSTEMS, is_registered\n"
        "ids = {entry.id for entry in CODING_SYSTEMS}\n"
        "assert {'loinc', 'snomed', 'custom', 'mondo'} <= ids\n"
        "assert is_registered('loinc')\n"
        "assert 'app.models' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_the_orm_layer_reexports_the_pure_registry():
    """One data set: the model module only adds the column type."""
    from app.core import coding_systems as pure

    assert CODING_SYSTEMS is pure.CODING_SYSTEMS
    assert BY_ID is pure.BY_ID and BY_URI is pure.BY_URI
    assert get_coding_system is pure.get_coding_system
    assert is_registered is pure.is_registered and uri_for is pure.uri_for


def test_domain_schemas_accept_any_registered_system():
    """The three formerly-enumerated write/response schemas take registry ids."""
    from app.schemas.anatomy import AnatomyStructureUpdate
    from app.schemas.biomarker import BiomarkerCreate
    from app.schemas.clinical_event import ClinicalEventUpdate

    assert AnatomyStructureUpdate(standard_system="mondo").standard_system == "mondo"
    assert BiomarkerCreate(name="Rx probe", coding_system="rxnorm").coding_system == "rxnorm"
    assert ClinicalEventUpdate(coding_system="mondo").coding_system == "mondo"


def test_domain_schemas_refuse_an_unknown_coding_system():
    """A value that names no registered system is refused, not stored blind."""
    from app.schemas.anatomy import AnatomyStructureUpdate
    from app.schemas.biomarker import BiomarkerCreate
    from app.schemas.clinical_event import ClinicalEventUpdate

    with pytest.raises(ValidationError):
        AnatomyStructureUpdate(standard_system="not-a-system")
    with pytest.raises(ValidationError):
        BiomarkerCreate(name="Bad", coding_system="not-a-system")
    with pytest.raises(ValidationError):
        ClinicalEventUpdate(coding_system="not-a-system")


def test_assistance_schema_accepts_any_registered_system():
    """The AI anatomy-graph output schema takes registry ids too."""
    from app.ai.schemas.assistance import AnatomyImportNode as AssistanceNode

    node = AssistanceNode(
        slug="heart", name="Heart", class_concept_slug="organ", standard_system="mondo"
    )
    assert node.standard_system == "mondo"


def test_assistance_schema_refuses_an_unknown_coding_system():
    from app.ai.schemas.assistance import AnatomyImportNode as AssistanceNode

    with pytest.raises(ValidationError):
        AssistanceNode(
            slug="heart",
            name="Heart",
            class_concept_slug="organ",
            standard_system="not-a-system",
        )
