import type { AnatomyStructure } from '../types/anatomy';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type TranslateFn = (key: any, options: any) => any;

/**
 * Resolve an anatomy category label without leaking a raw i18n key
 * (`anatomy.categories.undefined`). Falls back to the projected class concept
 * name, then a neutral placeholder.
 */
export function anatomyCategoryLabel(
  t: TranslateFn,
  structure: Pick<AnatomyStructure, 'category' | 'class_concept_name' | 'name'> & {
    category?: string | null;
  },
): string {
  const category = structure?.category?.trim();
  if (category) {
    const key = `anatomy.categories.${category}`;
    const translated = t(`anatomy.categories.${category}`, { defaultValue: '' });
    if (translated && translated !== key) return translated;
  }
  if (structure?.class_concept_name) return structure.class_concept_name;
  return t('anatomy.categories.OTHER', { defaultValue: 'Other' });
}
