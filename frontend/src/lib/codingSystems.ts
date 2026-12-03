/**
 * Coding-system display registry (plan 80 §5.15 / P2.7).
 *
 * The backend registry in `backend/app/models/coding_system.py` is the source
 * of truth for ids, URIs, licences and the seed gate. This module mirrors the
 * display fields the browser needs — label, colour and lookup template — so
 * `CodeBadge` renders a registered system (including one added after the
 * enum era, e.g. MONDO) without a local union drifting from the backend.
 *
 * A lookup template uses `{code}`; `null` means no stable public resolver.
 */

export type CodingSystemKind = 'identity' | 'classification' | 'mapping';

export interface CodingSystemDisplay {
  id: string;
  label: string;
  uri: string;
  lookup_url: string | null;
  colour: string;
  kind: CodingSystemKind;
  licence: string;
  notice_ref: string | null;
  fhir_published: boolean;
}

export const CODING_SYSTEMS: CodingSystemDisplay[] = [
  {
    id: 'loinc',
    label: 'LOINC',
    uri: 'http://loinc.org',
    lookup_url: 'https://loinc.org/{code}',
    colour: '#2563eb',
    kind: 'classification',
    licence: 'LOINC-license',
    notice_ref: 'NOTICE.md#loinc',
    fhir_published: true,
  },
  {
    id: 'snomed',
    label: 'SNOMED CT',
    uri: 'http://snomed.info/sct',
    lookup_url:
      'https://browser.ihtsdotools.org/?perspective=full&conceptId1={code}&edition=MAIN/SNOMEDCT&release=&languages=en',
    colour: '#7c3aed',
    kind: 'identity',
    licence: 'SNOMED-Affiliate',
    notice_ref: 'NOTICE.md#snomed-ips',
    fhir_published: true,
  },
  {
    id: 'icd10',
    label: 'ICD-10',
    uri: 'http://hl7.org/fhir/sid/icd-10',
    lookup_url: 'https://icd.who.int/browse10/2016/en#/{code}',
    colour: '#dc2626',
    kind: 'classification',
    licence: 'WHO-ICD-10',
    notice_ref: 'NOTICE.md#icd-10',
    fhir_published: true,
  },
  {
    id: 'icd10cm',
    label: 'ICD-10-CM',
    uri: 'http://hl7.org/fhir/sid/icd-10-cm',
    lookup_url: 'https://www.icd10data.com/ICD10CM/Codes/{code}',
    colour: '#b91c1c',
    kind: 'classification',
    licence: 'Public-domain',
    notice_ref: 'NOTICE.md#icd-10-cm',
    fhir_published: true,
  },
  {
    id: 'cvx',
    label: 'CVX',
    uri: 'http://hl7.org/fhir/sid/cvx',
    lookup_url: 'https://www.hl7.org/fhir/valueset-vaccine-code.html#{code}',
    colour: '#059669',
    kind: 'classification',
    licence: 'CC0-1.0',
    notice_ref: 'NOTICE.md#cvx',
    fhir_published: true,
  },
  {
    id: 'atc',
    label: 'ATC',
    uri: 'https://www.whocc.no/atc/',
    lookup_url: 'https://www.whocc.no/atc_ddd_index/?code={code}',
    colour: '#d97706',
    kind: 'classification',
    licence: 'WHO-ATC',
    notice_ref: 'NOTICE.md#atc',
    fhir_published: false,
  },
  {
    id: 'rxnorm',
    label: 'RxNorm',
    uri: 'http://www.nlm.nih.gov/research/umls/rxnorm',
    lookup_url: 'https://rxnav.nlm.nih.gov/REST/rxcui/{code}',
    colour: '#0891b2',
    kind: 'identity',
    licence: 'Public-domain',
    notice_ref: 'NOTICE.md#rxnorm',
    fhir_published: false,
  },
  {
    id: 'mesh',
    label: 'MeSH',
    uri: 'https://id.nlm.nih.gov/mesh',
    lookup_url: 'https://meshb.nlm.nih.gov/record/ui?ui={code}',
    colour: '#65a30d',
    kind: 'classification',
    licence: 'Public-domain',
    notice_ref: 'NOTICE.md#mesh',
    fhir_published: false,
  },
  {
    id: 'fma',
    label: 'FMA',
    uri: 'http://purl.obolibrary.org/obo/fma',
    lookup_url:
      'https://bioportal.bioontology.org/ontologies/FMA/?p=classes&conceptid={code}',
    colour: '#9333ea',
    kind: 'identity',
    licence: 'CC-BY-3.0',
    notice_ref: 'NOTICE.md#fma',
    fhir_published: false,
  },
  {
    id: 'hl7-v3',
    label: 'HL7 v3',
    uri: 'http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation',
    lookup_url: null,
    colour: '#475569',
    kind: 'classification',
    licence: 'CC0-1.0',
    notice_ref: 'NOTICE.md#hl7-v3',
    fhir_published: true,
  },
  {
    id: 'hl7-data-absent-reason',
    label: 'HL7 DataAbsentReason',
    uri: 'http://terminology.hl7.org/CodeSystem/data-absent-reason',
    lookup_url: null,
    colour: '#64748b',
    kind: 'classification',
    licence: 'CC0-1.0',
    notice_ref: 'NOTICE.md#hl7-v3',
    fhir_published: true,
  },
  {
    id: 'cdc-race-ethnicity',
    label: 'CDC Race & Ethnicity',
    uri: 'urn:oid:2.16.840.1.113883.6.238',
    lookup_url: null,
    colour: '#0d9488',
    kind: 'classification',
    licence: 'Public-domain',
    notice_ref: 'NOTICE.md#cdc-race-ethnicity',
    fhir_published: true,
  },
  {
    id: 'mondo',
    label: 'MONDO',
    uri: 'http://purl.obolibrary.org/obo/mondo',
    lookup_url:
      'https://www.ebi.ac.uk/ols4/ontologies/mondo/classes?obo_id=MONDO:{code}',
    colour: '#e11d48',
    kind: 'identity',
    licence: 'CC-BY-4.0',
    notice_ref: 'NOTICE.md#mondo',
    fhir_published: false,
  },
  {
    id: 'custom',
    label: 'Custom',
    uri: 'urn:uuid:health-assistant:custom-biomarker',
    lookup_url: null,
    colour: '#6b7280',
    kind: 'identity',
    licence: 'App-owned',
    notice_ref: null,
    fhir_published: false,
  },
  {
    id: 'custom-state',
    label: 'Custom state',
    uri: 'urn:uuid:health-assistant:custom-state',
    lookup_url: null,
    colour: '#9ca3af',
    kind: 'identity',
    licence: 'App-owned',
    notice_ref: null,
    fhir_published: false,
  },
];

const BY_ID = new Map(CODING_SYSTEMS.map((entry) => [entry.id, entry]));
const BY_URI = new Map(CODING_SYSTEMS.map((entry) => [entry.uri, entry]));

/** Resolve a registry id or a FHIR `system` URI. */
export function getCodingSystem(
  value: string | null | undefined,
): CodingSystemDisplay | undefined {
  if (!value) return undefined;
  return BY_ID.get(value) ?? BY_URI.get(value);
}

/** Fill a system's lookup template with a code, or `null` when it has none. */
export function lookupHrefFor(
  system: CodingSystemDisplay,
  code: string,
): string | null {
  return system.lookup_url
    ? system.lookup_url.replace('{code}', encodeURIComponent(code))
    : null;
}

/** Display label for a value, falling back to the uppercased raw value. */
export function getCodingSystemLabel(value: string | null | undefined): string {
  const def = getCodingSystem(value);
  if (def) return def.label;
  return value ? value.toUpperCase() : '—';
}
