"""The app-owned coding-system registry (plan 80 §5.15).

A coding system is **data**, not an enum member.  One row per system carries
the stored id, the FHIR ``system`` URI, the display metadata and the licence
provenance.  Adding a system is one row here plus its notice; no migration and
no parser change.  Ids are immutable and lowercase; ``uri`` is the exact FHIR
``system`` value.

The :class:`app.models.enums.CodingSystem` enum remains as a compatibility
alias for the three built-ins (``loinc``, ``snomed``, ``custom``) so existing
call sites keep working; it resolves its URI through this registry instead of
hardcoding it.

``CodingSystemType`` is the column type for the three formerly-enumerated
columns.  It stores the uppercase names the Postgres enum held (so the
widening migration is value-preserving) and returns a lowercase registry id on
read.  ``CodingSystemValue`` keeps the historical ``.fhir_system`` attribute
available on a loaded column without forcing every consumer to import a
lookup helper.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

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
        notice_ref="NOTICE.md#loinc",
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
        licence="SNOMED-Affiliate",
        notice_ref="NOTICE.md#snomed-ips",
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
        notice_ref="NOTICE.md#icd-10",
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
        notice_ref="NOTICE.md#icd-10-cm",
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
        notice_ref="NOTICE.md#cvx",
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
        notice_ref="NOTICE.md#atc",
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
        notice_ref="NOTICE.md#rxnorm",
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
        notice_ref="NOTICE.md#mesh",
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
        notice_ref="NOTICE.md#fma",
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
        notice_ref="NOTICE.md#hl7-v3",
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
        notice_ref="NOTICE.md#hl7-v3",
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
        notice_ref="NOTICE.md#cdc-race-ethnicity",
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
        notice_ref="NOTICE.md#mondo",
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


class CodingSystemValue(str):
    """A stored coding-system id that keeps the historical enum-like API."""

    @property
    def value(self) -> str:
        return str(self)

    @property
    def fhir_system(self) -> str | None:
        return uri_for(self)


class CodingSystemType(TypeDecorator):
    """Store the uppercase enum names; read lowercase registry ids."""

    impl = String(50)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return str(value).upper()

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return CodingSystemValue(str(value).lower())


__all__ = [
    "BY_ID",
    "BY_URI",
    "CODING_SYSTEMS",
    "KINDS",
    "CodingSystemDef",
    "CodingSystemType",
    "CodingSystemValue",
    "get_coding_system",
    "is_registered",
    "uri_for",
]
