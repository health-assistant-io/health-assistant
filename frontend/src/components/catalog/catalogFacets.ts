/**
 * Catalog facets for non-biomarker types. These types don't have dedicated
 * `features/` directories, so their facets live here alongside the registry.
 *
 * Fields are accessed via CatalogItem's index signature (`Record<string,
 * unknown>`) — the `strField` helper safely extracts string fields, and
 * boolean toggles use strict `=== true` comparison.
 *
 * See `local planning notes/modular-filter-system-2026-07-14.md` §2 Phase 6c.
 */
import type { FacetDefinition } from '../ui/filters';
import { deriveCountedOptions } from '../ui/filters';
import type { CatalogItem } from '../../types/catalog';
import { CONCEPT_KIND_LABELS, KIND_COLORS } from '../../types/concept';

function strField(field: string): (item: CatalogItem) => string | undefined {
  return (item) => {
    const v = item[field];
    return typeof v === 'string' ? v : undefined;
  };
}

/** Shared taxonomy-class facet for scope-tiered catalogs whose rows carry a
 * class concept (medication class, vaccine class, allergy class). Falls back
 * to the slug when a display name is hidden by visibility projection. */
function classValue(item: CatalogItem): string | undefined {
  const name = item.class_concept_name;
  if (typeof name === 'string' && name.trim()) return name.trim();
  const slug = item.class_concept_slug;
  return typeof slug === 'string' && slug.trim() ? slug.trim() : undefined;
}

export const catalogClassFacet: FacetDefinition<CatalogItem> = {
  id: 'class',
  label: 'Class',
  kind: 'multi',
  mode: 'client',
  icon: 'Layers',
  getOptions: (items) => deriveCountedOptions(items, classValue),
  predicate: (item, value) => {
    if (value.kind !== 'multi' || value.values.length === 0) return true;
    const cls = classValue(item);
    return cls !== undefined && value.values.includes(cls);
  },
};

// ── Allergy ──────────────────────────────────────────────────────────────

export const allergyCategoryFacet: FacetDefinition<CatalogItem> = {
  id: 'category',
  label: 'Category',
  kind: 'multi',
  mode: 'client',
  icon: 'ShieldAlert',
  getOptions: (items) => deriveCountedOptions(items, strField('category')),
  predicate: (item, value) => {
    if (value.kind !== 'multi' || value.values.length === 0) return true;
    const cat = strField('category')(item);
    return cat !== undefined && value.values.includes(cat);
  },
};

/** Ownership filter: `scope` is the one ownership representation (system
 * rows are shared; `tenant`/`user` rows are the caller's custom entries). */
export const allergyScopeFacet: FacetDefinition<CatalogItem> = {
  id: 'scope',
  label: 'Custom only',
  kind: 'toggle',
  mode: 'client',
  icon: 'Pencil',
  predicate: (item, value) => {
    if (value.kind !== 'toggle' || !value.on) return true;
    const scope = strField('scope')(item);
    return scope !== undefined && scope !== 'system';
  },
};

export const catalogAllergyFacets: FacetDefinition<CatalogItem>[] = [
  allergyCategoryFacet,
  catalogClassFacet,
];

// ── Vaccine ──────────────────────────────────────────────────────────────

export const vaccineCodingSystemFacet: FacetDefinition<CatalogItem> = {
  id: 'coding_system',
  label: 'Coding system',
  kind: 'multi',
  mode: 'client',
  icon: 'Barcode',
  getOptions: (items) => deriveCountedOptions(items, strField('coding_system'), (v) => v.toUpperCase()),
  predicate: (item, value) => {
    if (value.kind !== 'multi' || value.values.length === 0) return true;
    const cs = strField('coding_system')(item);
    return cs !== undefined && value.values.includes(cs);
  },
};

export const catalogVaccineFacets: FacetDefinition<CatalogItem>[] = [
  vaccineCodingSystemFacet,
  catalogClassFacet,
];

// ── Medication ───────────────────────────────────────────────────────────

export const medicationScopeFacet: FacetDefinition<CatalogItem> = {
  id: 'scope',
  label: 'Custom only',
  kind: 'toggle',
  mode: 'client',
  icon: 'Pencil',
  predicate: (item, value) => {
    if (value.kind !== 'toggle' || !value.on) return true;
    const scope = strField('scope')(item);
    return scope !== undefined && scope !== 'system';
  },
};

export const catalogMedicationFacets: FacetDefinition<CatalogItem>[] = [
  catalogClassFacet,
];

// ── Concept ──────────────────────────────────────────────────────────────

/**
 * Concept ``kind`` facet — server-side so it composes with pagination (the
 * backend filters ``concept_kind_tags`` before applying limit/offset). Static
 * options from the ``ConceptKind`` enum, so the dropdown is complete regardless
 * of which page is loaded (unlike client-derived options, which would only
 * reflect the current page).
 */
export const conceptKindFacet: FacetDefinition<CatalogItem> = {
  id: 'kind',
  label: 'Kind',
  kind: 'multi',
  mode: 'server',
  icon: 'Tags',
  options: Object.entries(CONCEPT_KIND_LABELS).map(([value, label]) => ({
    value,
    label,
    color: KIND_COLORS[value as keyof typeof KIND_COLORS] ?? null,
  })),
  serverParam: 'kind',
  serverValueSerializer: (value) => {
    if (value.kind !== 'multi' || value.values.length === 0) return undefined;
    return value.values;
  },
};

export const conceptStatusFacet: FacetDefinition<CatalogItem> = {
  id: 'status',
  label: 'Status',
  kind: 'multi',
  mode: 'client',
  icon: 'CircleDot',
  getOptions: (items) => deriveCountedOptions(items, strField('status'), (v) => v.charAt(0).toUpperCase() + v.slice(1)),
  predicate: (item, value) => {
    if (value.kind !== 'multi' || value.values.length === 0) return true;
    const st = strField('status')(item);
    return st !== undefined && value.values.includes(st);
  },
};

export const catalogConceptFacets: FacetDefinition<CatalogItem>[] = [
  conceptKindFacet,
  conceptStatusFacet,
];
