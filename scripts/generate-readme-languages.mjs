#!/usr/bin/env node
// Generate the README "Languages" block from what a repo actually ships.
//
// Sources of truth:
//   - `scripts/translations/translations.toml` — which locales are shipped
//     (`[source].locale` plus either `[dictionaries].locales` or the
//     `<locale>.json` files in `[dictionaries].dir`);
//   - the vendored family catalog (`languages.json`) — English and native names.
//
// The README block is marker-managed, so the surrounding prose stays hand-written:
//
//   <!-- NEURONECTION:LANGUAGES:START -->
//   ...
//   <!-- NEURONECTION:LANGUAGES:END -->
//
// Usage (from the repo root):
//   node scripts/generate-readme-languages.mjs            # write the block
//   node scripts/generate-readme-languages.mjs --check    # fail when stale
//   node scripts/generate-readme-languages.mjs --config scripts/readme-languages.json
//
// Per-repo configuration lives in `scripts/readme-languages.json`:
//   { "readme": "README.md",
//     "translations": "scripts/translations/translations.toml",
//     "catalog": "src/i18n/catalogs/languages.json",
//     "layout": "inline" }
// The default table layout retains the optional intro and locale codes.
//
// No flag column on purpose: flags are countries, Windows renders flag emoji as
// letter pairs, Markdown cannot mark a cell decorative, and brand copy bans
// emoji. In the app the symbol is `aria-hidden`; a README table has no such
// escape hatch.

import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';

const START = '<!-- NEURONECTION:LANGUAGES:START -->';
const END = '<!-- NEURONECTION:LANGUAGES:END -->';

/** Family order first, then any extra locale alphabetically. */
const FAMILY_ORDER = ['en', 'el', 'es', 'de', 'fr', 'zh-Hans'];

const args = process.argv.slice(2);
const has = (flag) => args.includes(flag);
const value = (flag, fallback) => {
  const index = args.indexOf(flag);
  return index >= 0 && index + 1 < args.length ? args[index + 1] : fallback;
};

const configPath = value('--config', 'scripts/readme-languages.json');
const check = has('--check');

function fail(message) {
  console.error(`generate-readme-languages: ${message}`);
  process.exit(1);
}

function readJson(path) {
  try {
    return JSON.parse(readFileSync(path, 'utf8'));
  } catch (error) {
    fail(`cannot read ${path}: ${error.message}`);
  }
}

/** Minimal TOML reader for the two sections this generator needs. */
function readTranslations(path) {
  const text = readFileSync(path, 'utf8');
  const section = (name) => {
    const start = text.search(new RegExp(`^\\[${name}\\]\\s*$`, 'm'));
    if (start < 0) return '';
    const rest = text.slice(start).split('\n').slice(1);
    const end = rest.findIndex((line) => /^\s*\[/.test(line));
    return (end < 0 ? rest : rest.slice(0, end)).join('\n');
  };
  const scalar = (block, key) => {
    const match = new RegExp(`^\\s*${key}\\s*=\\s*"([^"]*)"`, 'm').exec(block);
    return match ? match[1] : null;
  };
  const array = (block, key) => {
    const match = new RegExp(`^\\s*${key}\\s*=\\s*\\[([^\\]]*)\\]`, 'm').exec(block);
    if (!match) return null;
    return [...match[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
  };

  const source = section('source');
  const dictionaries = section('dictionaries');
  const sourceLocale = scalar(source, 'locale') ?? 'en';
  const dir = scalar(dictionaries, 'dir');
  const listed = array(dictionaries, 'locales');
  return { sourceLocale, dir, listed };
}

function shippedLocales(config, repoRoot) {
  const tomlPath = resolve(repoRoot, config.translations);
  if (!existsSync(tomlPath)) fail(`missing ${tomlPath}`);
  const { sourceLocale, dir, listed } = readTranslations(tomlPath);

  let locales;
  if (listed && listed.length > 0) {
    locales = listed;
  } else {
    if (!dir) fail(`${tomlPath}: [dictionaries].dir is missing`);
    const dirPath = resolve(repoRoot, dir);
    if (!existsSync(dirPath)) fail(`missing dictionaries directory ${dirPath}`);
    locales = readdirSync(dirPath)
      .filter((name) => name.endsWith('.json'))
      .map((name) => name.slice(0, -'.json'.length));
  }

  const unique = [...new Set([sourceLocale, ...locales])];
  const rank = (code) => {
    const index = FAMILY_ORDER.indexOf(code);
    return index === -1 ? FAMILY_ORDER.length : index;
  };
  return unique.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

function catalogEntry(catalog, code) {
  const wanted = String(code).toLowerCase();
  const variants = catalog.variants ?? [];
  const exact = variants.find((entry) => entry.code.toLowerCase() === wanted);
  if (exact) return exact;
  const base = wanted.split('-')[0];
  const languages = catalog.languages ?? [];
  return (
    languages.find((entry) => entry.code.toLowerCase() === wanted) ??
    languages.find((entry) => entry.code.toLowerCase() === base) ??
    null
  );
}

function renderBlock(config, locales, catalog) {
  const entries = locales.map((code) => {
    const entry = catalogEntry(catalog, code);
    if (!entry) fail(`catalog has no entry for "${code}"`);
    return entry;
  });
  if (config.layout === 'inline') {
    const names = entries.map((entry) => entry.nativeName).join(' · ');
    return [START, '## Languages', '', names, END].join('\n');
  }
  if (config.layout && config.layout !== 'table') fail('layout must be inline or table');
  const rows = entries.map((entry) => {
    return `| ${entry.name} | ${entry.nativeName} | \`${entry.code}\` |`;
  });
  const intro = (config.intro ?? 'The interface ships in {count} languages.').replace(
    /\{count\}/g,
    String(locales.length),
  );
  return [
    START,
    '## Languages',
    '',
    intro,
    '',
    '| Language | Native name | Locale |',
    '| --- | --- | --- |',
    ...rows,
    END,
  ].join('\n');
}

function main() {
  const config = readJson(configPath);
  const repoRoot = dirname(resolve(configPath));
  // `--config scripts/...` is relative to the repo root; `dirname` of the
  // resolved path is `<repo>/scripts`, so step up once.
  const root = repoRoot.endsWith('/scripts') || repoRoot.endsWith('\\scripts')
    ? dirname(repoRoot)
    : repoRoot;

  const readmePath = resolve(root, config.readme ?? 'README.md');
  if (!existsSync(readmePath)) fail(`missing ${readmePath}`);
  const catalogPath = resolve(root, config.catalog);
  if (!existsSync(catalogPath)) fail(`missing catalog ${catalogPath}`);

  const catalog = readJson(catalogPath);
  const locales = shippedLocales(config, root);
  const block = renderBlock(config, locales, catalog);

  const readme = readFileSync(readmePath, 'utf8');
  const start = readme.indexOf(START);
  const end = readme.indexOf(END);
  if (start < 0 || end < 0 || end < start) {
    fail(`${readmePath} has no ${START} … ${END} block; add it where the section belongs`);
  }
  const current = readme.slice(start, end + END.length);

  if (check) {
    if (current !== block) {
      fail(`${readmePath} is out of date; run without --check and commit the result`);
    }
    console.log(`generate-readme-languages: up to date (${locales.length} locales)`);
    return;
  }

  writeFileSync(readmePath, readme.slice(0, start) + block + readme.slice(end + END.length));
  console.log(`generate-readme-languages: wrote ${config.readme} (${locales.length} locales)`);
}

main();
