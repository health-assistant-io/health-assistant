/**
 * Coding systems — the single source of truth for clinical terminology
 * systems across the app (LOINC, SNOMED CT, CVX, ICD-10, ATC, RxNorm, MeSH,
 * FMA, MONDO, custom).
 *
 * Replaces the per-form hardcoded `<option>` lists + local `CODING_SYSTEMS`
 * arrays that had drifted (BiomarkerForm/VaccineForm/ClinicalEventForm used
 * inline options; AnatomyForm + ConceptForm each declared their own local
 * `CODING_SYSTEMS` constant). Every form now reads from this registry via
 * {@link CodingSystemSelect}.
 *
 * Display fields (label + canonical FHIR `system` URL) are derived from
 * `src/lib/codingSystems.ts`, which mirrors the backend registry — there is
 * no second map to drift. This module only adds the form hints and the
 * per-domain subsets.
 */

import {
  CODING_SYSTEMS as DISPLAY_CODING_SYSTEMS,
  type CodingSystemDisplay,
} from '../lib/codingSystems';

export interface CodingSystemDef {
  /** Stored value (lowercase registry id, e.g. `'loinc'`, `'cvx'`). */
  value: string;
  /** Human label shown in the dropdown. */
  label: string;
  /** Canonical FHIR `system` URL. */
  fhirSystem: string;
  /** Short description (shown as the option `title` tooltip). */
  hint?: string;
}

/** Form hints keyed by registry id (display fields come from `lib`). */
const HINTS: Record<string, string> = {
  loinc: 'Lab tests & clinical observations',
  snomed: 'Clinical terminology',
  cvx: 'Vaccine codes (HL7)',
  icd10: 'Disease / diagnosis classification',
  atc: 'Anatomical Therapeutic Chemical (drug classes)',
  rxnorm: 'Clinical drugs',
  mesh: 'Medical Subject Headings',
  fma: 'Foundational Model of Anatomy',
  mondo: 'Disease ontology',
  custom: 'User-defined code system',
};

export const CODING_SYSTEMS: CodingSystemDef[] = DISPLAY_CODING_SYSTEMS.map(
  (entry: CodingSystemDisplay) => ({
    value: entry.id,
    label: entry.label,
    fhirSystem: entry.uri,
    hint: HINTS[entry.id],
  }),
);

/**
 * The clinical domains that select a coding system. Each maps to the subset
 * of {@link CODING_SYSTEMS} relevant for that entity. Add a domain here (and
 * its value list) to extend — the selector picks it up automatically.
 */
export type CodingDomain =
  | 'biomarker'
  | 'vaccine'
  | 'clinical_event'
  | 'medication'
  | 'anatomy'
  | 'concept';

const DOMAIN_VALUES: Record<CodingDomain, string[]> = {
  biomarker: ['loinc', 'snomed', 'custom'],
  vaccine: ['cvx', 'snomed', 'custom'],
  clinical_event: ['loinc', 'snomed', 'custom'],
  medication: ['atc', 'rxnorm', 'snomed', 'custom'],
  anatomy: ['snomed', 'fma', 'custom'],
  // Concepts span every domain, so offer the full set.
  concept: CODING_SYSTEMS.map((s) => s.value),
};

const CODING_SYSTEMS_BY_VALUE = new Map(
  CODING_SYSTEMS.map((s) => [s.value, s]),
);

/** Resolve domain subsets once (single source = the master array above). */
export const CODING_SYSTEMS_BY_DOMAIN: Record<
  CodingDomain,
  CodingSystemDef[]
> = Object.fromEntries(
  Object.entries(DOMAIN_VALUES).map(([domain, values]) => [
    domain,
    values
      .map((v) => CODING_SYSTEMS_BY_VALUE.get(v))
      .filter((s): s is CodingSystemDef => Boolean(s)),
  ]),
) as Record<CodingDomain, CodingSystemDef[]>;

/** Look up a system definition by its stored value. */
export function getCodingSystem(
  value: string | null | undefined,
): CodingSystemDef | undefined {
  return value ? CODING_SYSTEMS_BY_VALUE.get(value) : undefined;
}

/** The systems available for a domain (falls back to all). */
export function getCodingSystemsForDomain(
  domain: CodingDomain,
): CodingSystemDef[] {
  return CODING_SYSTEMS_BY_DOMAIN[domain] ?? CODING_SYSTEMS;
}

/** Display label for a value (`'LOINC'`), falling back to uppercased value. */
export function getCodingSystemLabel(
  value: string | null | undefined,
): string {
  const def = getCodingSystem(value);
  return def ? def.label : value ? value.toUpperCase() : '—';
}
