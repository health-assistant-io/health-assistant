/**
 * BUG-020 — no hardcoded user-facing strings in the setup + reminder surfaces.
 *
 * The family translation gate compares dictionaries with each other; the i18n
 * audit resolves `t()` calls. Neither can see a literal string that bypasses
 * `t()` entirely. This is a *targeted* inventory of the components that the
 * feature audit flagged, not a global JSX parser: it scans the setup wizard
 * tree, the medication reminder card and the two claim-corrected UI surfaces
 * for (a) literal values on translatable attributes and (b) pure-text JSX
 * nodes. A new string there fails the test until it moves to `en.json`.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..');
const SETUP_DIR = join(SRC, 'components', 'setup');

const FIXED_TARGETS = [
  join(SRC, 'components', 'medications', 'MedicationReminders.tsx'),
  join(SRC, 'components', 'ui', 'SearchLauncher.tsx'),
  join(SRC, 'components', 'ui', 'UniversalCalendar.tsx'),
];

/** Non-translatable literals: keyboard hints, separators, brand strings. */
const ALLOWED = new Set(['esc']);

function collect(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      if (name === '__tests__' || name === 'node_modules') continue;
      out.push(...collect(full));
    } else if (/\.tsx$/.test(name) && !/\.test\.tsx$/.test(name)) {
      out.push(full);
    }
  }
  return out;
}

const SOURCES = [...collect(SETUP_DIR), ...FIXED_TARGETS];

/** `aria-label="..."`, `title="..."`, `placeholder="..."`, `alt="..."`. */
const ATTRIBUTE_LITERAL =
  /\b(?:aria-label|title|placeholder|alt)=(["'])([^"'{}]*[A-Za-z][^"'{}]*)\1/g;

/** A text node between `>` and `<` that begins with a letter. */
const JSX_TEXT = /(?<!=)>\s*([A-Za-z][A-Za-z0-9 ,.'’&%·\/\-–—:!?]*?)\s*</g;

interface Hit {
  file: string;
  line: number;
  value: string;
}

function hits(file: string): Hit[] {
  const source = readFileSync(file, 'utf8');
  const found: Hit[] = [];
  for (const [re, group] of [
    [ATTRIBUTE_LITERAL, 2],
    [JSX_TEXT, 1],
  ] as const) {
    for (const match of source.matchAll(re)) {
      const value = match[group];
      if (ALLOWED.has(value.trim())) continue;
      const index = match.index ?? 0;
      found.push({
        file: file.slice(SRC.length + 1),
        line: source.slice(0, index).split('\n').length,
        value: value.trim(),
      });
    }
  }
  return found;
}

describe('i18n inventory — setup/reminder surfaces contain no literal copy (BUG-020)', () => {
  it('covers the setup wizard and the flagged components', () => {
    expect(SOURCES.length).toBeGreaterThanOrEqual(12);
    expect(SOURCES.some((file) => file.endsWith('MedicationReminders.tsx'))).toBe(true);
    expect(SOURCES.some((file) => file.endsWith('UniversalCalendar.tsx'))).toBe(true);
  });

  it('has no hardcoded user-facing literal', () => {
    const found = SOURCES.flatMap(hits);
    expect(found.map((hit) => `${hit.file}:${hit.line} → "${hit.value}"`).sort()).toEqual([]);
  });
});
