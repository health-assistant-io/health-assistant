/**
 * Coding-system display registry (plan 80 §5.15 / P2.7).
 *
 * The backend registry in `backend/app/core/coding_systems.py` is the single
 * source of truth for ids, URIs, licences and the seed gate. It is exported
 * verbatim to `contracts/coding-systems.json`, which this module imports — so
 * a system added on the backend renders here without a second hand-maintained
 * table (the backend registry test fails if the contract drifts).
 *
 * A lookup template uses `{code}`; `null` means no stable public resolver.
 */

import registryJson from '../../../contracts/coding-systems.json';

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

export const CODING_SYSTEMS: CodingSystemDisplay[] =
  registryJson as CodingSystemDisplay[];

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
