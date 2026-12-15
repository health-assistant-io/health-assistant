"""The app-owned coding-system registry data and lookups (plan 80 §5.15).

A coding system is **data**, not an enum member.  One row per system carries
the stored id, the FHIR ``system`` URI, the display metadata and the licence
provenance.  Adding a system is one row here plus its notice; no migration and
no parser change.  Ids are immutable and lowercase; ``uri`` is the exact FHIR
``system`` value.

This module is deliberately **stdlib-only**: it is the import point for the
pack contract validator (``app.core.seed_pack``), which runs under a plain
interpreter with no ORM installed.  The SQLAlchemy column type and the
str-subclass returned by a loaded column live in
:mod:`app.models.coding_system`, which re-exports everything here.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass

KINDS = ("identity", "classification", "mapping")


@dataclass(frozen=True, slots=True)
class CodingSystemDef:
    """One registry row."""

    id: str
    label: str
    uri: str
    lookup_url: str | None
    colour: str
    kind: str
    licence: str
    notice_ref: str | None
    fhir_published: bool


CODING_SYSTEMS: tuple[CodingSystemDef, ...] = (
    CodingSystemDef(
        id="loinc",
        label="LOINC",
        uri="http://loinc.org",
        lookup_url="https://loinc.org/{code}",
        colour="#2563eb",
        kind="classification",
        licence="LOINC-license",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="snomed",
        label="SNOMED CT",
        uri="http://snomed.info/sct",
        lookup_url=(
            "https://browser.ihtsdotools.org/?perspective=full&conceptId1={code}"
            "&edition=MAIN/SNOMEDCT&release=&languages=en"
        ),
        colour="#7c3aed",
        kind="identity",
        licence="CC-BY-4.0",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="icd10",
        label="ICD-10",
        uri="http://hl7.org/fhir/sid/icd-10",
        lookup_url="https://icd.who.int/browse10/2016/en#/{code}",
        colour="#dc2626",
        kind="classification",
        licence="WHO-ICD-10",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="icd10cm",
        label="ICD-10-CM",
        uri="http://hl7.org/fhir/sid/icd-10-cm",
        lookup_url="https://www.icd10data.com/ICD10CM/Codes/{code}",
        colour="#b91c1c",
        kind="classification",
        licence="Public-domain",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="cvx",
        label="CVX",
        uri="http://hl7.org/fhir/sid/cvx",
        lookup_url="https://www.hl7.org/fhir/valueset-vaccine-code.html#{code}",
        colour="#059669",
        kind="classification",
        licence="CC0-1.0",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="atc",
        label="ATC",
        uri="https://www.whocc.no/atc/",
        lookup_url="https://www.whocc.no/atc_ddd_index/?code={code}",
        colour="#d97706",
        kind="classification",
        licence="WHO-ATC",
        notice_ref="NOTICE",
        fhir_published=False,
    ),
    CodingSystemDef(
        id="rxnorm",
        label="RxNorm",
        uri="http://www.nlm.nih.gov/research/umls/rxnorm",
        lookup_url="https://rxnav.nlm.nih.gov/REST/rxcui/{code}",
        colour="#0891b2",
        kind="identity",
        licence="Public-domain",
        notice_ref="NOTICE",
        fhir_published=False,
    ),
    CodingSystemDef(
        id="mesh",
        label="MeSH",
        uri="https://id.nlm.nih.gov/mesh",
        lookup_url="https://meshb.nlm.nih.gov/record/ui?ui={code}",
        colour="#65a30d",
        kind="classification",
        licence="Public-domain",
        notice_ref="NOTICE",
        fhir_published=False,
    ),
    CodingSystemDef(
        id="fma",
        label="FMA",
        uri="http://purl.obolibrary.org/obo/fma",
        lookup_url=("https://bioportal.bioontology.org/ontologies/FMA/?p=classes&conceptid={code}"),
        colour="#9333ea",
        kind="identity",
        licence="CC-BY-3.0",
        notice_ref="NOTICE",
        fhir_published=False,
    ),
    CodingSystemDef(
        id="hl7-v3",
        label="HL7 v3",
        uri="http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
        lookup_url=None,
        colour="#475569",
        kind="classification",
        licence="CC0-1.0",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="hl7-data-absent-reason",
        label="HL7 DataAbsentReason",
        uri="http://terminology.hl7.org/CodeSystem/data-absent-reason",
        lookup_url=None,
        colour="#64748b",
        kind="classification",
        licence="CC0-1.0",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="cdc-race-ethnicity",
        label="CDC Race & Ethnicity",
        uri="urn:oid:2.16.840.1.113883.6.238",
        lookup_url=None,
        colour="#0d9488",
        kind="classification",
        licence="Public-domain",
        notice_ref="NOTICE",
        fhir_published=True,
    ),
    CodingSystemDef(
        id="mondo",
        label="MONDO",
        uri="http://purl.obolibrary.org/obo/mondo",
        lookup_url="https://www.ebi.ac.uk/ols4/ontologies/mondo/classes?obo_id=MONDO:{code}",
        colour="#e11d48",
        kind="identity",
        licence="CC-BY-4.0",
        notice_ref="NOTICE",
        fhir_published=False,
    ),
    CodingSystemDef(
        id="custom",
        label="Custom",
        uri="urn:uuid:health-assistant:custom-biomarker",
        lookup_url=None,
        colour="#6b7280",
        kind="identity",
        licence="App-owned",
        notice_ref=None,
        fhir_published=False,
    ),
    CodingSystemDef(
        id="custom-state",
        label="Custom state",
        uri="urn:uuid:health-assistant:custom-state",
        lookup_url=None,
        colour="#9ca3af",
        kind="identity",
        licence="App-owned",
        notice_ref=None,
        fhir_published=False,
    ),
)

BY_ID: dict[str, CodingSystemDef] = {entry.id: entry for entry in CODING_SYSTEMS}
BY_URI: dict[str, CodingSystemDef] = {entry.uri: entry for entry in CODING_SYSTEMS}


def export_payload() -> list[dict[str, object]]:
    """The registry as plain JSON-ready rows (the committed contract shape)."""
    return [asdict(entry) for entry in CODING_SYSTEMS]


def export_json() -> str:
    """The canonical serialization of :func:`export_payload`.

    ``contracts/coding-systems.json`` is this output verbatim; the web client
    imports it and ``test_coding_system_registry.py`` fails when it drifts.
    Regenerate from ``backend/`` with
    ``python -m app.core.coding_systems > ../contracts/coding-systems.json``.
    """
    return json.dumps(export_payload(), indent=2, ensure_ascii=False) + "\n"


def get_coding_system(value: str | None) -> CodingSystemDef | None:
    """Resolve a registry id or a FHIR ``system`` URI to its row."""
    if not value:
        return None
    return BY_ID.get(value) or BY_URI.get(value)


def uri_for(value: str | None) -> str | None:
    """The FHIR ``system`` URI for a registry id (or a URI, returned as-is)."""
    entry = get_coding_system(value)
    return entry.uri if entry else None


def is_registered(value: str | None) -> bool:
    """Whether ``value`` names a registered id or URI."""
    return get_coding_system(value) is not None


__all__ = [
    "BY_ID",
    "BY_URI",
    "CODING_SYSTEMS",
    "KINDS",
    "CodingSystemDef",
    "export_json",
    "export_payload",
    "get_coding_system",
    "is_registered",
    "uri_for",
]


if __name__ == "__main__":
    sys.stdout.write(export_json())
