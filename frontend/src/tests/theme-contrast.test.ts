/**
 * Plan 0022 W3 — contrast token consumption and app theme cleanup.
 *
 * Reads the real stylesheets (app theme.css/index.css + installed
 * @neuronection/assistant-ui styles), resolves the cascade, parses oklch /
 * hex / rgb with alpha, composites alpha over the declared background and
 * asserts the AA matrix in both themes. Negative fixtures prove the helper
 * catches known-bad pairs. A source scanner keeps low-contrast raw classes out
 * of app-owned TSX/TS files, and component source checks pin the contrast
 * fixes that carry behaviour (aria-pressed, handlers, read-only states).
 */
import React from 'react';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, extname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';

import i18n from '../i18n';
import { InfoSection } from '../components/ui/InfoSection';
import NotFoundPage from '../pages/NotFound/NotFoundPage';
import { SourceBadge } from '../components/notifications/notificationUi';
import { TenantSecurityPolicyCard } from '../pages/Admin/TenantSecurityPolicy';
import { DataCostTab } from '../components/settings/DataCostTab';
import { SettingsPanel } from '../components/settings/SettingsPanel';
import CreateMenu, { DEFAULT_CREATE_ITEMS } from '../components/ui/CreateMenu';
import { SidebarFooter } from '../components/layout/SidebarFooter';
import Security from '../pages/Settings/Security';
import { anatomyService } from '../services/anatomyService';
import {
  AnatomyDetail,
  FALLBACK_HUE,
  anatomyCategoryKeyOf,
  anatomyHue,
  categoryForeground,
} from '../components/anatomy/AnatomyDetail';
import { AnatomyGraphModal } from '../components/anatomy/AnatomyGraphModal';
import { AnatomyGraphView } from '../components/anatomy/AnatomyGraphView';
import { AnatomyExplorer } from '../pages/Anatomy/AnatomyExplorer';
import { CATEGORY_COLORS, type AnatomyCategory, type AnatomyStructure } from '../types/anatomy';
import { settingsService } from '../services/settingsService';
import * as aiConfig from '../api/aiConfig';
import * as securityPolicyService from '../services/securityPolicyService';
import * as sessionService from '../services/sessionService';
import * as mfaService from '../services/mfaService';
import en from '../locales/en.json';

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));
vi.mock('../api/aiConfig', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    getAICosts: vi.fn(),
    getAIPrices: vi.fn(),
    saveAIPrice: vi.fn(),
    deleteAIPrice: vi.fn(),
  };
});
vi.mock('../api/axios', () => ({
  default: {
    get: vi.fn(),
    patch: vi.fn(),
    put: vi.fn(),
    post: vi.fn(),
    delete: vi.fn(),
  },
}));
vi.mock('../services/sessionService', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    listMySessions: vi.fn(),
    changeMyPassword: vi.fn(),
    revokeMySession: vi.fn(),
    revokeOtherSessions: vi.fn(),
  };
});
vi.mock('../services/mfaService', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    getMyMfa: vi.fn(),
    enrollMyMfa: vi.fn(),
    confirmMyMfa: vi.fn(),
    disableMyMfa: vi.fn(),
  };
});
vi.mock('../services/securityPolicyService', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    getSecurityPolicy: vi.fn(),
    updateSecurityPolicy: vi.fn(),
  };
});

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..');
const FRONTEND = join(SRC, '..');
const LIB_DIST = join(FRONTEND, 'node_modules', '@neuronection', 'assistant-ui', 'dist');

type Rgba = { r: number; g: number; b: number; a: number };

function stripComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

/** Collect custom-property declarations from blocks whose selector list
 * contains `:root` or a dark selector (`.dark` / `[data-as-theme=dark]`). */
function parseTokenBlocks(css: string): {
  light: Record<string, string>;
  dark: Record<string, string>;
} {
  const light: Record<string, string> = {};
  const dark: Record<string, string> = {};
  const cleaned = stripComments(css);
  const blockRe = /([^{}]+)\{([^{}]*)\}/g;
  let m: RegExpExecArray | null;
  while ((m = blockRe.exec(cleaned))) {
    const selectors = m[1].trim().split(',').map((s) => s.trim());
    const isDark = selectors.some(
      (s) => s === '.dark' || s === ":root.dark" || /\[data-as-theme=['"]?dark['"]?\]/.test(s)
    );
    const isLight = selectors.includes(':root') && !isDark;
    if (!isLight && !isDark) continue;
    const target = isDark ? dark : light;
    const declRe = /(--[a-z0-9-]+)\s*:\s*([^;]+);/gi;
    let d: RegExpExecArray | null;
    while ((d = declRe.exec(m[2]))) {
      target[d[1].trim()] = d[2].trim();
    }
  }
  return { light, dark };
}

function resolveToken(name: string, tokens: Record<string, string>, depth = 0): string {
  if (depth > 12) throw new Error(`var() cycle at ${name}`);
  const raw = tokens[name];
  if (raw === undefined) throw new Error(`missing token ${name}`);
  return raw.replace(/var\(\s*(--[a-z0-9-]+)\s*(?:,\s*([^)]+))?\)/gi, (_full, ref: string, fallback?: string) => {
    if (tokens[ref] !== undefined) return resolveToken(ref, tokens, depth + 1);
    if (fallback !== undefined) return fallback.trim();
    throw new Error(`unresolved ${ref} referenced by ${name}`);
  });
}

function clamp01(v: number): number {
  return Math.max(0, Math.min(1, v));
}

function parseColor(input: string): Rgba {
  const value = input.trim().toLowerCase();
  if (value.startsWith('#')) {
    let hex = value.slice(1);
    if (hex.length === 3 || hex.length === 4) {
      hex = hex
        .split('')
        .map((c) => c + c)
        .join('');
    }
    const r = parseInt(hex.slice(0, 2), 16) / 255;
    const g = parseInt(hex.slice(2, 4), 16) / 255;
    const b = parseInt(hex.slice(4, 6), 16) / 255;
    const a = hex.length === 8 ? parseInt(hex.slice(6, 8), 16) / 255 : 1;
    return { r, g, b, a };
  }
  if (value.startsWith('oklch(')) {
    const inner = value.slice(6, -1).trim();
    const [main, alphaRaw] = inner.split('/').map((s) => s.trim());
    const parts = main.split(/\s+/);
    const parseL = (s: string) => (s.endsWith('%') ? parseFloat(s) / 100 : parseFloat(s));
    const parseC = (s: string) => (s.endsWith('%') ? (parseFloat(s) / 100) * 0.4 : parseFloat(s));
    const L = parseL(parts[0]);
    const C = parseC(parts[1]);
    const H = parseFloat(parts[2] ?? '0');
    const a = alphaRaw === undefined ? 1 : alphaRaw.endsWith('%') ? parseFloat(alphaRaw) / 100 : parseFloat(alphaRaw);
    const hr = (H * Math.PI) / 180;
    const ca = C * Math.cos(hr);
    const cb = C * Math.sin(hr);
    const l_ = L + 0.3963377774 * ca + 0.2158037573 * cb;
    const m_ = L - 0.1055613458 * ca - 0.0638541728 * cb;
    const s_ = L - 0.0894841775 * ca - 1.291485548 * cb;
    const l = l_ ** 3;
    const m2 = m_ ** 3;
    const s = s_ ** 3;
    const lr = 4.0767416621 * l - 3.3077115913 * m2 + 0.2309699292 * s;
    const lg = -1.2684380046 * l + 2.6097574011 * m2 - 0.3413193965 * s;
    const lb = -0.0041960863 * l - 0.7034186147 * m2 + 1.707614701 * s;
    const enc = (x: number) => {
      const clamped = clamp01(x);
      return clamped <= 0.0031308 ? 12.92 * clamped : 1.055 * Math.pow(clamped, 1 / 2.4) - 0.055;
    };
    return { r: enc(lr), g: enc(lg), b: enc(lb), a };
  }
  if (value.startsWith('rgb(') || value.startsWith('rgba(')) {
    const inner = value.slice(value.indexOf('(') + 1, -1).trim();
    const slashIndex = inner.indexOf('/');
    const main = slashIndex >= 0 ? inner.slice(0, slashIndex) : inner;
    const alphaRaw = slashIndex >= 0 ? inner.slice(slashIndex + 1).trim() : undefined;
    const parts = main.includes(',')
      ? main.split(',').map((s) => s.trim())
      : main.split(/\s+/).filter(Boolean);
    const ch = (s: string) => (s.endsWith('%') ? parseFloat(s) / 100 : parseFloat(s) / 255);
    const a = alphaRaw !== undefined ? (alphaRaw.endsWith('%') ? parseFloat(alphaRaw) / 100 : parseFloat(alphaRaw)) : 1;
    return { r: clamp01(ch(parts[0])), g: clamp01(ch(parts[1])), b: clamp01(ch(parts[2])), a };
  }
  if (value === 'white') return { r: 1, g: 1, b: 1, a: 1 };
  if (value === 'black') return { r: 0, g: 0, b: 0, a: 1 };
  throw new Error(`Unsupported color: ${input}`);
}

function composite(fg: Rgba, bg: Rgba): Rgba {
  return {
    r: fg.r * fg.a + bg.r * (1 - fg.a),
    g: fg.g * fg.a + bg.g * (1 - fg.a),
    b: fg.b * fg.a + bg.b * (1 - fg.a),
    a: 1,
  };
}

function overSurface(color: Rgba, surface: Rgba): Rgba {
  if (color.a >= 1) return color;
  return composite(color, surface);
}

function luminance(c: Rgba): number {
  const lin = (x: number) => (x <= 0.03928 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4));
  return 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b);
}

function contrastFgBg(fgInput: string, bgInput: string): number {
  const bgRaw = parseColor(bgInput);
  const white: Rgba = { r: 1, g: 1, b: 1, a: 1 };
  const bg = overSurface(bgRaw, white);
  const fg = overSurface(parseColor(fgInput), bg);
  const l1 = luminance(fg);
  const l2 = luminance(bg);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

function resolvePair(tokens: Record<string, string>, fg: string, bg: string): number {
  return contrastFgBg(resolveToken(fg, tokens), resolveToken(bg, tokens));
}

const appThemeCss = readFileSync(join(SRC, 'theme.css'), 'utf8');
const appIndexCss = readFileSync(join(SRC, 'index.css'), 'utf8');
const mainTsx = readFileSync(join(SRC, 'main.tsx'), 'utf8');
const libStyles = readFileSync(join(LIB_DIST, 'styles.css'), 'utf8');
const libDark = readFileSync(join(LIB_DIST, 'themes', 'dark.css'), 'utf8');

const appTheme = parseTokenBlocks(appThemeCss);
const libTokens = parseTokenBlocks(libStyles);
const libDarkTokens = parseTokenBlocks(libDark);

// Effective cascade: layered library tokens, then unlayered app theme tokens.
const lightTokens = { ...libTokens.light, ...appTheme.light };
const darkTokens = { ...libTokens.light, ...libDarkTokens.light, ...libDarkTokens.dark, ...appTheme.light, ...appTheme.dark };

const REQUIRED_TOKENS = [
  '--as-primary',
  '--as-primary-fg',
  '--as-primary-tint',
  '--as-primary-on-tint',
  '--as-focus-ring',
  '--as-fg',
  '--as-muted-fg',
  '--as-surface',
  '--as-surface-raised',
  '--as-muted',
  '--as-secondary',
  '--as-secondary-fg',
  '--as-border',
  '--as-success',
  '--as-success-fg',
  '--as-warning',
  '--as-warning-fg',
  '--as-danger',
  '--as-danger-fg',
  '--as-ai',
  '--as-ai-fg',
  '--as-overlay',
];

const TEXT_PAIRS: Array<[string, string]> = [
  ['--as-fg', '--as-surface'],
  ['--as-fg', '--as-surface-raised'],
  ['--as-fg', '--as-muted'],
  ['--as-muted-fg', '--as-surface'],
  ['--as-muted-fg', '--as-surface-raised'],
  ['--as-muted-fg', '--as-muted'],
  ['--as-primary-fg', '--as-primary'],
  ['--as-primary', '--as-surface'],
  ['--as-primary', '--as-surface-raised'],
  ['--as-primary-on-tint', '--as-primary-tint'],
  ['--as-secondary-fg', '--as-secondary'],
  ['--as-success-fg', '--as-success'],
  ['--as-warning-fg', '--as-warning'],
  ['--as-danger-fg', '--as-danger'],
  ['--as-ai-fg', '--as-ai'],
];

describe('theme tokens and CSS cascade', () => {
  it('keeps the stylesheet import and layer contract', () => {
    expect(appIndexCss).toMatch(/@layer\s+theme,\s*base,\s*assistant-ui,\s*components,\s*utilities;/);
    expect(appIndexCss).toContain("@import '@neuronection/assistant-ui/styles.css' layer(assistant-ui);");
    expect(appIndexCss).not.toMatch(/assistant-ui\/themes\/dark\.css/);
    const reactflow = mainTsx.indexOf("reactflow/dist/style.css");
    const index = mainTsx.indexOf("./index.css");
    const theme = mainTsx.indexOf("./theme.css");
    expect(reactflow).toBeGreaterThanOrEqual(0);
    expect(index).toBeGreaterThan(reactflow);
    expect(theme).toBeGreaterThan(index);
    expect(theme).toBeGreaterThan(0);
    // Deferred login version link stays untouched by W3.
    const appVersion = readFileSync(join(SRC, 'components', 'ui', 'AppVersion.tsx'), 'utf8');
    expect(appVersion).not.toContain('text-muted-fg');
  });

  it('declares explicit tokens in both themes and keeps theme.css declaration-only', () => {
    for (const token of REQUIRED_TOKENS) {
      expect(appTheme.light, `light ${token}`).toHaveProperty(token);
      expect(appTheme.dark, `dark ${token}`).toHaveProperty(token);
    }
    const stripped = stripComments(appThemeCss);
    // Every top-level block must be a :root/.dark custom-property block.
    const selectors = [...stripped.matchAll(/([^{}]+)\{/g)].map((m) => m[1].trim());
    for (const selector of selectors) {
      expect(selector === ':root' || selector === '.dark', `unexpected theme.css selector: ${selector}`).toBe(true);
    }
    expect(stripComments(appThemeCss)).not.toContain('!important');
    // App values are unlayered and win over the layered library sheet.
    for (const token of ['--as-primary', '--as-primary-fg', '--as-primary-tint', '--as-primary-on-tint', '--as-muted-fg']) {
      expect(appTheme.light[token], `light ${token} explicit`).toBeTruthy();
      expect(appTheme.dark[token], `dark ${token} explicit`).toBeTruthy();
    }
    // Library canonical dark sheet is still installed and parsed (used as base).
    expect(libDarkTokens.dark['--as-primary']).toBeTruthy();
  });

  it('keeps the pre-fix cascade regression pinned: dark primary uses canonical light-blue + dark fg', () => {
    expect(contrastFgBg('#ffffff', 'oklch(0.623 0.214 259.815)')).toBeLessThan(4.5);
    expect(resolveToken('--as-primary', darkTokens)).toBe('oklch(0.74 0.11 258)');
    expect(resolveToken('--as-primary-fg', darkTokens)).toBe('oklch(0.15 0.01 258)');
    expect(resolveToken('--as-primary-on-tint', darkTokens)).toBe('oklch(0.88 0.06 258)');
    expect(contrastFgBg(resolveToken('--as-primary-fg', darkTokens), resolveToken('--as-primary', darkTokens))).toBeGreaterThanOrEqual(4.5);
  });

  it('replaces the raw dark focus outline with the token and fixes brand-cyan hover', () => {
    expect(appIndexCss).not.toMatch(/outline:\s*2px\s+solid\s+#3b82f6/);
    expect(appIndexCss).toContain('outline: 2px solid var(--as-focus-ring)');
    expect(appIndexCss).toContain('--color-brand-cyan: #0077b3;');
    expect(appIndexCss).toContain('--color-brand-cyan-hover: #006699;');
    expect(appIndexCss).not.toContain('--color-brand-cyanHover');
    expect(contrastFgBg('#ffffff', '#0077b3')).toBeGreaterThanOrEqual(4.5);
    expect(contrastFgBg('#ffffff', '#006699')).toBeGreaterThanOrEqual(4.5);
  });

  it.each([
    ['light', lightTokens],
    ['dark', darkTokens],
  ] as const)('meets AA text pairs in %s theme', (_theme, tokens) => {
    for (const [fg, bg] of TEXT_PAIRS) {
      const ratio = resolvePair(tokens, fg, bg);
      expect(ratio, `${fg} on ${bg} = ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(4.5);
    }
    for (const surface of ['--as-surface', '--as-surface-raised', '--as-muted']) {
      const ratio = resolvePair(tokens, '--as-focus-ring', surface);
      expect(ratio, `focus ring on ${surface} = ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(3);
    }
    // Danger text is also used by the library ErrorBanner on a 10% danger tint.
    for (const surfaceToken of ['--as-surface', '--as-surface-raised']) {
      const danger = parseColor(resolveToken('--as-danger', tokens));
      const surface = parseColor(resolveToken(surfaceToken, tokens));
      const tint = composite({ ...danger, a: 0.1 }, surface);
      const ratio = (Math.max(luminance(danger), luminance(tint)) + 0.05) /
        (Math.min(luminance(danger), luminance(tint)) + 0.05);
      expect(ratio, `danger on ${surfaceToken} 10% tint = ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(4.5);
    }
    // A single ring colour cannot simultaneously hit 3:1 against the dark
    // surface (~0.009 luminance) and the dark primary fill (~0.40); controls
    // isolate the ring from their own fill with a 2px offset so the ring sits
    // on the page surface. Brand-surface persona controls override the ring
    // token to white and are verified against brand cyan in the next test.
    expect(appIndexCss).toMatch(/outline:\s*2px solid var\(--as-focus-ring\);\s*outline-offset:\s*2px;/);
    expect(appTheme.dark['--as-focus-ring']).toBeTruthy();
  });

  it('parses percent/decimal oklch, hex, rgb and alpha compositing', () => {
    expect(contrastFgBg('#ffffff', '#ffffff')).toBeCloseTo(1, 5);
    expect(contrastFgBg('#000000', '#ffffff')).toBeCloseTo(21, 1);
    expect(contrastFgBg('oklch(100% 0 0)', 'oklch(0 0 0)')).toBeGreaterThan(19);
    expect(contrastFgBg('rgb(255 255 255)', 'rgb(0 0 0)')).toBeGreaterThan(19);
    // White at 95% over brand cyan passes 4.5; the old 72% value fails.
    expect(contrastFgBg('rgb(255 255 255 / 0.95)', '#0077b3')).toBeGreaterThanOrEqual(4.5);
    expect(contrastFgBg('rgb(255 255 255 / 0.72)', '#0077b3')).toBeLessThan(4.5);
  });

  it('fails known-bad pairs as negative fixtures', () => {
    expect(contrastFgBg('#99a1af', '#ffffff')).toBeLessThan(3);
    expect(contrastFgBg('#9ca3af', '#ffffff')).toBeLessThan(4.5);
    expect(contrastFgBg('#6b7280', '#1e293b')).toBeLessThan(4.5);
    expect(contrastFgBg('#0088cc', '#ffffff')).toBeLessThan(4.5);
    expect(contrastFgBg('oklch(0.623 0.214 259.815)', '#ffffff')).toBeLessThan(4.5);
  });

  it('keeps persona-switcher-on-brand scoped tokens AA over brand cyan', () => {
    const scope = appIndexCss.match(/\.persona-switcher-on-brand\s*\{([\s\S]*?)\}/);
    expect(scope).toBeTruthy();
    const declarations: Record<string, string> = {};
    for (const m of scope![1].matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) {
      declarations[m[1]] = m[2].trim();
    }
    const brand = '#0077b3';
    const surface = parseColor(brand);
    const bg = parseColor(declarations['--as-secondary']);
    const secondaryBg = composite(bg, surface);
    const secondaryBgCss = `rgb(${Math.round(secondaryBg.r * 255)} ${Math.round(secondaryBg.g * 255)} ${Math.round(secondaryBg.b * 255)})`;
    expect(contrastFgBg(declarations['--as-fg'], brand)).toBeGreaterThanOrEqual(4.5);
    expect(contrastFgBg(declarations['--as-muted-fg'], brand)).toBeGreaterThanOrEqual(4.5);
    expect(contrastFgBg(declarations['--as-secondary-fg'], secondaryBgCss)).toBeGreaterThanOrEqual(4.5);
    expect(contrastFgBg(declarations['--as-focus-ring'], brand)).toBeGreaterThanOrEqual(3);
  });
});

// ---------------------------------------------------------------------------
// Source scanner — keep low-contrast raw classes out of app source.
// ---------------------------------------------------------------------------

const LOW_CONTRAST_PATTERNS: Array<{ label: string; re: RegExp }> = [
  { label: 'base text-gray-300/400/500', re: /(?<![\w:-])text-gray-(?:300|400|500)\b(?![/])/ },
  {
    label: 'state variant text-gray-300/400/500',
    re: /(?<![\w:-])(?:hover|focus|active|group-hover):text-gray-(?:300|400|500)\b(?![/])/,
  },
  {
    label: 'dark text-gray-400/500/600/700',
    re: /dark:(?:(?:hover|focus|group-hover):)?text-gray-(?:400|500|600|700)\b(?![/])/,
  },
  {
    label: 'base raw semantic text-400/500',
    re: /(?<![\w:-])text-(?:blue|indigo|emerald|green|teal|amber|yellow|orange|red|rose|pink|purple|cyan|sky)-(?:400|500)\b(?![/])/,
  },
  {
    label: 'base failing semantic text-600',
    re: /(?<![\w:-])text-(?:emerald|green|teal|amber|yellow|orange|rose|pink|cyan|sky)-600\b(?![/])/,
  },
  { label: 'dark raw semantic text-400 alpha', re: /dark:text-[a-z]+-400\/\d+/ },
];

const SCANNER_ALLOWLIST = new Set([
  // Deferred under HITL-UX-12 A (UX-TRT-18 notification rules/admin feed):
  // these files are untouched by W3 and keep their base contrast classes.
  'components/notifications/NotificationRules.tsx',
  'components/notifications/AdminNotificationCenter.tsx',
]);

function isAllowlisted(rel: string): boolean {
  return SCANNER_ALLOWLIST.has(rel);
}

// Contrast-only sweep scope (plan 0022 W3 files/surfaces + the additional
// app-owned surfaces recorded in the W3 plan amendment). Deferred treatment
// and event state lives outside this set.
const SCAN_TARGETS = [
  'components/ui/CreateMenu.tsx',
  'components/ui/InfoSection.tsx',
  'components/ui/SummaryCardHeader.tsx',
  'components/layout',
  'components/settings',
  'components/notifications',
  'components/patients',
  'components/biomarkers',
  'components/catalog',
  'components/ai',
  'components/integrations',
  'components/admin',
  'components/account',
  'components/anatomy',
  'components/auth',
  'components/charts',
  'components/dashboard',
  'components/documents',
  'components/examinations',
  'components/instances',
  'components/records',
  'components/setup',
  'components/shared',
  'pages/NotFound',
  'pages/Settings',
  'pages/Account',
  'pages/Admin',
  'pages/Examinations',
  'pages/Biomarkers',
  'pages/Anatomy',
  'pages/Analytics',
  'pages/AI',
  'pages/Catalogs',
  'pages/Dashboard',
  'pages/Doctors',
  'pages/Documents',
  'pages/Organizations',
  'pages/Patients',
  'pages/Setup',
  'pages/Auth',
  'pages/NoAccess',
  'pages/TaskManager.tsx',
  'utils/biomarkerUtils.ts',
  'utils/cardStyles.ts',
  'utils/clinicalEventUtils.tsx',
  'utils/examinationUtils.ts',
  'utils/summaryModalUtils.tsx',
  'hooks/useBiomarkerChange.ts',
  'features/instances',
  'App.tsx',
];

function walkSource(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (entry === '__tests__' || entry === 'node_modules') continue;
    const st = statSync(full);
    if (st.isDirectory()) {
      walkSource(full, out);
    } else if (['.ts', '.tsx'].includes(extname(entry)) && !/\.test\.tsx?$/.test(entry)) {
      out.push(full);
    }
  }
  return out;
}

const SEMANTIC_700_RE =
  /(?<![\w:-])text-(red|green|emerald|amber|yellow|orange|rose|pink|teal|cyan|sky|blue|indigo|purple)-700\b(?![\w/-])/;
const SEMANTIC_600_RE = /(?<![\w:-])text-(blue|indigo|purple)-600\b(?![\w/-])/;
const FIXED_LIGHT_BG_RE =
  /(?<![\w:-])bg-(?:white|gray-(?:50|100)|(?:red|green|emerald|amber|yellow|orange|rose|pink|teal|cyan|sky|blue|indigo|purple)-(?:50|100))\b(?![\w/-])/;

function scanMissingDarkCompanions(source: string): string[] {
  const labels = new Set<string>();
  for (const line of source.split('\n')) {
    const fixedLightBg = FIXED_LIGHT_BG_RE.test(line) && !line.includes('dark:bg-');
    if (fixedLightBg) {
      if (/dark:text-[a-z]+-(?:100|200|300|400)\b/.test(line)) {
        labels.add('dark text on fixed light background');
      }
      continue;
    }
    if (SEMANTIC_700_RE.test(line)) {
      for (const match of line.matchAll(new RegExp(SEMANTIC_700_RE.source, 'g'))) {
        const color = match[1];
        if (!line.includes(`dark:text-${color}-`)) {
          labels.add(`semantic text-${color}-700 without dark companion`);
        }
      }
    }
    if (line.includes('dark:bg-') && SEMANTIC_600_RE.test(line)) {
      for (const match of line.matchAll(new RegExp(SEMANTIC_600_RE.source, 'g'))) {
        const color = match[1];
        if (!line.includes(`dark:text-${color}-`)) {
          labels.add(`semantic text-${color}-600 on dark-capable background without dark companion`);
        }
      }
    }
  }
  return [...labels];
}

function scanForLowContrast(source: string): string[] {
  return [
    ...LOW_CONTRAST_PATTERNS.filter((p) => p.re.test(source)).map((p) => p.label),
    ...scanMissingDarkCompanions(source),
  ];
}

describe('raw low-contrast class scanner', () => {
  it('flags positive fixtures and passes safe/allowlisted fixtures', () => {
    expect(scanForLowContrast('<div className="text-gray-400" />')).toContain('base text-gray-300/400/500');
    expect(scanForLowContrast('<div className="dark:text-gray-500" />')).toContain('dark text-gray-400/500/600/700');
    expect(scanForLowContrast('<div className="dark:text-gray-600" />')).toContain('dark text-gray-400/500/600/700');
    expect(scanForLowContrast('<div className="dark:hover:text-gray-400" />')).toContain('dark text-gray-400/500/600/700');
    expect(scanForLowContrast('<div className="hover:text-gray-500" />')).toContain('state variant text-gray-300/400/500');
    expect(scanForLowContrast('<div className="focus:text-gray-400" />')).toContain('state variant text-gray-300/400/500');
    expect(scanForLowContrast('<div className="group-hover:text-gray-400" />')).toContain('state variant text-gray-300/400/500');
    expect(scanForLowContrast('<div className="text-blue-500" />')).toContain('base raw semantic text-400/500');
    expect(scanForLowContrast('<span className="text-amber-600" />')).toContain('base failing semantic text-600');
    expect(scanForLowContrast('<span className="dark:text-blue-400/80" />')).toContain('dark raw semantic text-400 alpha');
    expect(scanForLowContrast('<div className="text-muted-fg dark:text-muted-fg" />')).toEqual([]);
    expect(scanForLowContrast('<div className="text-blue-600 dark:text-blue-400" />')).toEqual([]);
    expect(scanForLowContrast('<div className="hover:text-gray-600 dark:hover:text-gray-300" />')).toEqual([]);
    expect(scanForLowContrast('<div className="dark:text-gray-300" />')).toEqual([]);
    expect(scanForLowContrast('<div className="bg-white dark:bg-dark-surface text-red-700" />')).toContain(
      'semantic text-red-700 without dark companion'
    );
    expect(scanForLowContrast('<div className="dark:bg-dark-surface text-amber-700" />')).toContain(
      'semantic text-amber-700 without dark companion'
    );
    expect(scanForLowContrast('<div className="text-red-700 dark:text-red-400" />')).toEqual([]);
    expect(scanForLowContrast('<div className="text-emerald-700 dark:text-emerald-400" />')).toEqual([]);
    expect(scanForLowContrast('<span className="bg-green-100 text-green-700" />')).toEqual([]);
    expect(scanForLowContrast('<span className="bg-green-100 text-green-700 dark:text-green-400" />')).toContain(
      'dark text on fixed light background'
    );
    expect(scanForLowContrast('<button className="bg-blue-50 dark:bg-blue-900/20 text-blue-600" />')).toContain(
      'semantic text-blue-600 on dark-capable background without dark companion'
    );
    expect(
      scanForLowContrast('<button className="bg-blue-50 dark:bg-blue-900/20 text-blue-600 dark:text-blue-400" />')
    ).toEqual([]);
  });

  it('finds no forbidden classes across enumerated W3 source files', () => {
    const files = new Set<string>();
    for (const target of SCAN_TARGETS) {
      const full = join(SRC, target);
      const st = statSync(full);
      if (st.isDirectory()) {
        for (const file of walkSource(full)) {
          if (['.ts', '.tsx'].includes(extname(file))) files.add(file);
        }
      } else {
        files.add(full);
      }
    }
    const findings: string[] = [];
    for (const file of files) {
      const rel = relative(SRC, file).replace(/\\/g, '/');
      if (isAllowlisted(rel)) continue;
      const labels = scanForLowContrast(readFileSync(file, 'utf8'));
      if (labels.length) findings.push(`${rel}: ${labels.join(', ')}`);
    }
    expect(findings).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// Component checks for the W3-owned contrast fixes and preserved behaviour.
// ---------------------------------------------------------------------------

describe('W3 component contrast fixes and preserved behaviour', () => {
  it('NotFoundPage renders a readable decorative 404 with an h1 intact', () => {
    render(
      React.createElement(
        I18nextProvider,
        { i18n },
        React.createElement(
          MemoryRouter,
          null,
          React.createElement(NotFoundPage)
        )
      )
    );
    const numeral = screen.getByText('404');
    expect(numeral).toHaveAttribute('aria-hidden', 'true');
    expect(numeral.className).toContain('text-muted-fg');
    expect(screen.getAllByRole('heading', { level: 1 }).length).toBeGreaterThanOrEqual(1);
  });

  it('InfoSection uses the muted token and keeps toggle semantics', () => {
    render(
      React.createElement(
        MemoryRouter,
        null,
        React.createElement(
          InfoSection,
          {
            title: 'Meta',
            collapsible: true,
            defaultOpen: false,
          } as any,
          React.createElement('p', null, 'Body')
        )
      )
    );
    const button = screen.getByRole('button', { name: /Meta/i });
    expect(button.className).toContain('text-muted-fg');
    expect(button.className).not.toMatch(/text-gray-(?:300|400|500)/);
    expect(button).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });

  const sourceChecks: Array<{
    file: string;
    includes: string[];
    excludes?: string[];
  }> = [
    {
      file: 'components/settings/SettingsPanel.tsx',
      includes: ['text-muted-fg', 'text-purple-700', 'text-blue-700', 'dark:text-purple-300', 'dark:text-blue-300'],
      excludes: ['text-gray-400', 'dark:text-gray-500'],
    },
    {
      file: 'components/ui/CreateMenu.tsx',
      includes: ['bg-brand-cyan', 'hover:bg-brand-cyan-hover', 'text-muted-fg'],
      excludes: ['text-gray-400', 'text-gray-300'],
    },
    {
      file: 'components/layout/SidebarFooter.tsx',
      includes: ['text-rose-700', 'text-muted-fg'],
      excludes: ['text-gray-400', 'text-rose-600'],
    },
    {
      file: 'pages/Settings/Security.tsx',
      includes: ['bg-brand-cyan', 'hover:bg-brand-cyan-hover'],
      excludes: ['text-gray-400', 'text-gray-300'],
    },
    {
      file: 'components/settings/DataCostTab.tsx',
      includes: ['text-muted-fg', 'dark:text-amber-400', 'onClick={() => void remove(row.id)}'],
      excludes: ['text-gray-400', 'dark:text-gray-500'],
    },
    {
      file: 'pages/Admin/TenantSecurityPolicy.tsx',
      includes: [
        'aria-pressed={active}',
        'aria-pressed={draft.patient_sharing === allowed}',
        'aria-pressed={draft.manager_scope === scope}',
        'disabled={!canWrite}',
        "t('admin.policy.state_on')",
        "t('admin.policy.state_off')",
        "t('admin.policy.idle_placeholder')",
        "t('admin.policy.max_age_placeholder')",
        "t('admin.policy.concurrent_placeholder')",
        'data-testid="policy-save"',
      ],
      excludes: ['text-gray-400', 'text-gray-500'],
    },
  ];

  it.each(sourceChecks)('$file keeps AA classes and behaviour affordances', ({ file, includes, excludes = [] }) => {
    const source = readFileSync(join(SRC, file), 'utf8');
    for (const needle of includes) expect(source).toContain(needle);
    for (const needle of excludes) expect(source).not.toContain(needle);
  });
});


afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

function renderWithProviders(node: React.ReactElement) {
  return render(
    React.createElement(
      I18nextProvider,
      { i18n },
      React.createElement(MemoryRouter, null, node)
    )
  );
}

describe('W3 component DOM assertions', () => {
  it('SourceBadge renders AA tone classes for every notification source', () => {
    const sources = ['SYSTEM', 'INTEGRATION', 'AGENT', 'RULE', 'CLINICAL', 'SCHEDULED'] as const;
    for (const source of sources) {
      const { unmount } = render(React.createElement(SourceBadge, { source }));
      const badge = screen.getByTitle(`Source: ${source}`);
      expect(badge.textContent).toBe(source);
      expect(scanForLowContrast(badge.className)).toEqual([]);
      expect(badge.className).toMatch(/dark:text-/);
      unmount();
    }
  });

  it('SettingsPanel renders AA SourceBadges and keeps the reset-to-inherited handler', async () => {
    vi.spyOn(settingsService, 'getDefinitions').mockResolvedValue({
      definitions: [
        {
          key: 'appearance.show_reference_ranges',
          category: 'appearance',
          type: 'boolean',
          default: true,
          storage: 'tiered',
          allowed_levels: ['system', 'tenant', 'user'],
          label_key: 'settings.show_reference_ranges',
          description_key: 'settings.show_reference_ranges_desc',
          order: 1,
        },
        {
          key: 'appearance.theme',
          category: 'appearance',
          type: 'enum',
          default: 'light',
          storage: 'device',
          allowed_levels: ['user'],
          label_key: 'settings.theme',
          description_key: 'settings.theme_desc',
          options: [{ value: 'light' }, { value: 'dark' }],
          order: 2,
        },
        {
          key: 'localization.language',
          category: 'localization',
          type: 'enum',
          default: 'en',
          storage: 'tiered',
          allowed_levels: ['system', 'tenant', 'user'],
          label_key: 'settings.language',
          description_key: 'settings.language_desc',
          options: [{ value: 'en' }],
          order: 3,
        },
      ],
      categories: [
        { key: 'appearance', label_key: 'settings.category.appearance', description_key: null, order: 1 },
        { key: 'localization', label_key: 'settings.category_general', description_key: null, order: 2 },
      ],
    } as never);
    vi.spyOn(settingsService, 'getOverrides').mockResolvedValue({
      level: 'user',
      settings: { 'appearance.show_reference_ranges': false },
    } as never);
    vi.spyOn(settingsService, 'getEffective').mockResolvedValue({
      settings: { 'appearance.show_reference_ranges': false, 'localization.language': 'en' },
      sources: {},
    } as never);
    const resetSpy = vi.spyOn(settingsService, 'resetOverride').mockResolvedValue(undefined);

    renderWithProviders(
      React.createElement(SettingsPanel, { level: 'user', title: 'Appearance' })
    );

    const inherited = await screen.findByText('Inherited');
    expect(inherited.className).toContain('text-muted-fg');
    expect(screen.getByText('This device').className).toContain('text-purple-700');
    expect(screen.getAllByText('Me')[0].className).toContain('text-blue-700');
    const hint = screen.getByText(/Higher levels/);
    expect(hint.className).toContain('text-muted-fg');

    fireEvent.click(screen.getAllByLabelText(en.settings.reset_to_inherited)[0]);
    await waitFor(() =>
      expect(resetSpy).toHaveBeenCalledWith('user', 'appearance.show_reference_ranges')
    );
  });

  it('CreateMenu keeps the brand-cyan trigger and item selection handler', async () => {
    const onItemSelect = vi.fn();
    renderWithProviders(
      React.createElement(CreateMenu, {
        variant: 'primary',
        items: [{ ...DEFAULT_CREATE_ITEMS[0], requiresPatient: false }],
        onItemSelect,
      })
    );
    const trigger = screen.getByRole('button', { name: new RegExp(en.common.create_new, 'i') });
    expect(trigger.className).toContain('bg-brand-cyan');
    expect(trigger.className).toContain('hover:bg-brand-cyan-hover');
    expect(scanForLowContrast(trigger.className)).toEqual([]);
    fireEvent.click(trigger);
    const item = await screen.findByRole('menuitem');
    fireEvent.click(item);
    expect(onItemSelect).toHaveBeenCalledWith(expect.objectContaining({ id: 'examination' }));
  });

  it('SidebarFooter renders AA Fund/About actions and version text', () => {
    renderWithProviders(React.createElement(SidebarFooter, { collapsed: false }));
    const fund = screen.getByRole('button', { name: new RegExp(en.footer.fund, 'i') });
    expect(fund.className).toContain('text-rose-700');
    const about = screen.getByRole('button', { name: new RegExp(en.common.about, 'i') });
    expect(about.className).toContain('text-muted-fg');
    expect(scanForLowContrast(fund.className)).toEqual([]);
    expect(scanForLowContrast(about.className)).toEqual([]);
  });

  it('Security renders AA classes and keeps the change-password handler', async () => {
    vi.mocked(sessionService.listMySessions).mockResolvedValue([] as never);
    vi.mocked(mfaService.getMyMfa).mockResolvedValue({
      enabled: true,
      totp_enabled: true,
      passkey_enabled: false,
      passkey_count: 0,
      enforced: false,
      pending: false,
    } as never);
    renderWithProviders(React.createElement(Security));
    expect(await screen.findByText(en.settings.mfa_title)).toBeInTheDocument();
    const change = screen.getByRole('button', { name: en.common.edit });
    fireEvent.click(change);
    expect(await screen.findByLabelText(en.settings.change_password_current)).toBeInTheDocument();
  });

  it('DataCostTab exposes AA dark/light classes and preserves the delete-price handler', async () => {
    vi.mocked(aiConfig.getAICosts).mockResolvedValue({
      rows: [
        {
          provider: 'openai',
          model: 'gpt-4o',
          calls: 2,
          priced_calls: 2,
          unpriced_calls: 1,
          prompt_tokens: 100,
          completion_tokens: 50,
          cost_micros: 1500,
        },
      ],
    } as never);
    vi.mocked(aiConfig.getAIPrices).mockResolvedValue({
      overrides: [
        {
          id: 'p1',
          model: 'gpt-4o',
          provider_key: null,
          provider_ref: null,
          input_micros_per_million: 1000000,
          output_micros_per_million: 2000000,
        },
      ],
    } as never);
    const deleteMock = vi.mocked(aiConfig.deleteAIPrice).mockResolvedValue(undefined as never);
    renderWithProviders(React.createElement(DataCostTab, { tenantId: 't1', scope: 'tenant' }));
    expect(await screen.findByTestId('ai-data-cost')).toBeInTheDocument();
    expect(aiConfig.getAICosts).toHaveBeenCalledWith(30, 't1', 'tenant');
    expect(aiConfig.getAIPrices).toHaveBeenCalledWith('t1', 'tenant');
    const unpricedBadge = screen.getAllByText(/1 unpriced/).find((el) => el.className.includes('dark:text-amber-400'));
    expect(unpricedBadge).toBeTruthy();
    const del = await screen.findByRole('button', { name: /Delete price override for gpt-4o/i });
    expect(scanForLowContrast(del.className)).toEqual([]);
    fireEvent.click(del);
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith('p1'));
  });

  it('TenantSecurityPolicyCard renders explicit ON/OFF states, placeholders and preserves writes/read-only', async () => {
    const policy = {
      tenant_id: 't1',
      mfa_required_roles: ['ADMIN'],
      system_admin_mfa_required: true,
      session_idle_minutes: null,
      session_max_hours: 720,
      concurrent_session_limit: null,
      ip_allowlist: ['203.0.113.0/24'],
      patient_sharing: true,
      manager_scope: 'tenant',
      updated_at: '2026-11-09T10:00:00Z',
    };
    vi.mocked(securityPolicyService.getSecurityPolicy).mockResolvedValue(policy as never);
    const updateMock = vi.mocked(securityPolicyService.updateSecurityPolicy).mockResolvedValue(policy as never);

    const { unmount } = renderWithProviders(
      React.createElement(TenantSecurityPolicyCard, { tenantId: 't1', canWrite: true })
    );
    expect(await screen.findByTestId('security-policy-card')).toBeInTheDocument();
    const admin = screen.getByTestId('policy-mfa-ADMIN');
    expect(admin).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('policy-mfa-state-ADMIN')).toHaveTextContent(en.admin.policy.state_on);
    expect(screen.getByTestId('policy-mfa-state-ADMIN').className).toContain('text-white');
    expect(screen.getByTestId('policy-mfa-MANAGER')).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('policy-mfa-state-MANAGER')).toHaveTextContent(en.admin.policy.state_off);
    expect(screen.getByLabelText(en.admin.policy.idle_label)).toHaveAttribute(
      'placeholder',
      en.admin.policy.idle_placeholder
    );
    expect(screen.getByLabelText(en.admin.policy.max_age_label)).toHaveAttribute(
      'placeholder',
      en.admin.policy.max_age_placeholder
    );
    expect(screen.getByLabelText(en.admin.policy.concurrent_label)).toHaveAttribute(
      'placeholder',
      en.admin.policy.concurrent_placeholder
    );
    fireEvent.click(screen.getByTestId('policy-mfa-MANAGER'));
    fireEvent.click(screen.getByTestId('policy-save'));
    await waitFor(() =>
      expect(updateMock).toHaveBeenCalledWith('t1', { mfa_required_roles: ['ADMIN', 'MANAGER'] })
    );
    unmount();

    renderWithProviders(
      React.createElement(TenantSecurityPolicyCard, { tenantId: 't1', canWrite: false })
    );
    expect(await screen.findByTestId('security-policy-card')).toBeInTheDocument();
    expect(screen.getByText(en.admin.policy.read_only_badge)).toBeInTheDocument();
    expect(screen.queryByTestId('policy-save')).not.toBeInTheDocument();
    expect(screen.getByTestId('policy-mfa-ADMIN')).toBeDisabled();
    expect(screen.getByTestId('policy-mfa-MANAGER')).toBeDisabled();
  });
});

// ---------------------------------------------------------------------------
// W4 — Anatomy category-color contrast (HITL-UX-02 C pinned per-hue foreground)
// ---------------------------------------------------------------------------

const flowCapture = vi.hoisted(() => ({
  nodes: [] as Array<{ style?: { color?: string; background?: string } }>,
  edges: [] as Array<{ labelStyle?: { fill?: string }; labelBgStyle?: { fill?: string } }>,
}));

vi.mock('reactflow', () => {
  const ReactFlowMock = (props: {
    nodes?: Array<{ style?: { color?: string; background?: string } }>;
    edges?: Array<{ labelStyle?: { fill?: string }; labelBgStyle?: { fill?: string } }>;
  }) => {
    flowCapture.nodes = props.nodes ?? [];
    flowCapture.edges = props.edges ?? [];
    return null;
  };
  return {
    default: ReactFlowMock,
    Background: () => null,
    Controls: () => null,
    MiniMap: () => null,
    BackgroundVariant: { Dots: 'dots' },
  };
});
vi.mock('../components/anatomy/OrganPreview', () => ({ OrganPreview: () => null }));
vi.mock('../components/anatomy/AnatomySearchPopup', () => ({ AnatomySearchPopup: () => null }));
vi.mock('../components/anatomy/BodyMapSVG', () => ({ BodyMapSVG: () => null }));
vi.mock('../components/anatomy/AnatomyStructureForm', () => ({ AnatomyStructureForm: () => null }));
vi.mock('../components/anatomy/PositionEditor', () => ({ PositionEditor: () => null }));
vi.mock('../components/anatomy/atlas', () => ({
  useAnatomyAtlas: (selector: (s: unknown) => unknown) =>
    selector({ figures: {}, figureOrder: [], ensureLoaded: () => undefined }),
  getMarker: () => null,
  figuresByGroup: () => ({ Group: [{ slug: 'man-front', label: 'Man front' }] }),
  markerForStructure: () => ({ marker: null, figureSlug: '' }),
}));
vi.mock('../services/anatomyService', () => ({
  anatomyService: {
    list: vi.fn(async () => ({ items: [], total: 0 })),
    get: vi.fn(async () => null),
    getRelated: vi.fn(async () => ({ incoming: [], outgoing: [] })),
    getGraph: vi.fn(async () => ({
      nodes: [
        {
          id: 's1',
          category: null,
          class_concept_slug: 'system',
          name: 'Structure One',
          depth: 0,
        },
        {
          id: 's2',
          category: null,
          class_concept_slug: 'other-anatomy',
          name: 'Structure Two',
          depth: 1,
        },
      ],
      edges: [],
    })),
  },
}));

const PINNED_FG: Record<string, string> = {
  '#3b82f6': '#000000',
  '#22c55e': '#000000',
  '#ef4444': '#000000',
  '#f97316': '#000000',
  '#a855f7': '#000000',
  '#ec4899': '#000000',
  '#eab308': '#000000',
  '#14b8a6': '#000000',
  '#6b7280': '#ffffff',
};

const PINNED_RATIOS: Record<string, number> = {
  '#3b82f6': 5.71,
  '#22c55e': 9.22,
  '#ef4444': 5.58,
  '#f97316': 7.49,
  '#a855f7': 5.31,
  '#ec4899': 5.95,
  '#eab308': 10.95,
  '#14b8a6': 8.44,
  '#6b7280': 4.83,
};

function normalizeHex(color: string): string {
  const trimmed = color.trim();
  const hex = /^#([0-9a-fA-F]{6})$/.exec(trimmed);
  if (hex) return `#${hex[1]!.toLowerCase()}`;
  const rgb = /^rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)$/.exec(trimmed);
  if (rgb) {
    const alpha = rgb[4] === undefined ? 1 : Number(rgb[4]);
    if (alpha < 1) return trimmed;
    const toHex = (v: string) => Number(v).toString(16).padStart(2, '0');
    return `#${toHex(rgb[1]!)}${toHex(rgb[2]!)}${toHex(rgb[3]!)}`;
  }
  return trimmed;
}

function anatomyStructure(
  category: AnatomyCategory | null,
  classConceptSlug: string | null = null,
): AnatomyStructure {
  return {
    id: 's1',
    slug: 'structure-one',
    name: 'Structure One',
    category,
    class_concept_slug: classConceptSlug,
    class_concept_name: null,
    standard_code: null,
    standard_system: null,
    description: null,
    scope: 'system',
  } as unknown as AnatomyStructure;
}

function renderedCategorySurfaces(container: HTMLElement): Array<{ el: HTMLElement; bg: string; fg: string }> {
  return Array.from(container.querySelectorAll<HTMLElement>('[style]'))
    .map((el) => ({ el, bg: normalizeHex(el.style.background), fg: normalizeHex(el.style.color) }))
    .filter(({ bg }) => Object.values(CATEGORY_COLORS).includes(bg));
}

function renderInTheme(node: React.ReactElement, dark: boolean) {
  return renderWithProviders(
    dark ? React.createElement('div', { className: 'dark' }, node) : node,
  );
}

describe('W4 anatomy category-color contrast (HITL-UX-02 C)', () => {
  it('exports the pinned CATEGORY_COLORS hues and derives the pinned per-hue foreground polarity', () => {
    expect(Object.values(CATEGORY_COLORS).sort()).toEqual(Object.keys(PINNED_FG).sort());
    for (const [hue, fg] of Object.entries(PINNED_FG)) {
      expect(categoryForeground(hue), hue).toBe(fg);
    }
    for (const invalid of [undefined, null, 'rgb(1, 2, 3)', '#12345']) {
      expect(categoryForeground(invalid), String(invalid)).toBe('#ffffff');
      expect(
        contrastFgBg(categoryForeground(invalid), FALLBACK_HUE),
        `fallback pair for ${String(invalid)}`,
      ).toBeGreaterThanOrEqual(4.5);
    }
    expect(anatomyHue({ category: null, class_concept_slug: 'system' })).toBe('#3b82f6');
    expect(anatomyHue({ category: null, class_concept_slug: 'organ-part' })).toBe('#f97316');
    expect(anatomyHue({ category: null, class_concept_slug: 'unknown-slug' })).toBe(FALLBACK_HUE);
    expect(anatomyHue({ category: 'TISSUE' })).toBe('#a855f7');
    expect(anatomyCategoryKeyOf({ category: null, class_concept_slug: 'system' })).toBe('SYSTEM');
    expect(anatomyCategoryKeyOf({ category: null, class_concept_slug: 'unknown-slug' })).toBe('OTHER');
    expect(anatomyCategoryKeyOf({ category: 'CELL', class_concept_slug: 'system' })).toBe('CELL');
  });

  it('white-on-white and black-on-OTHER fail as negative fixtures for the fallback pair', () => {
    expect(contrastFgBg('#ffffff', '#ffffff')).toBeLessThan(4.5);
    expect(contrastFgBg('#000000', FALLBACK_HUE)).toBeLessThan(4.5);
    expect(Math.abs(contrastFgBg('#000000', FALLBACK_HUE) - 4.34)).toBeLessThan(0.05);
    expect(contrastFgBg('#ffffff', FALLBACK_HUE)).toBeGreaterThanOrEqual(4.5);
    expect(Math.abs(contrastFgBg('#ffffff', FALLBACK_HUE) - 4.83)).toBeLessThan(0.05);
  });

  it('renders category-less structures AA on tile/badge/View graph via the resolved hue (light and .dark)', () => {
    for (const dark of [false, true]) {
      for (const [slug, hue] of [
        ['system', '#3b82f6'],
        ['unknown-slug', FALLBACK_HUE],
      ] as const) {
        const { unmount } = renderInTheme(
          React.createElement(AnatomyDetail, {
            structure: anatomyStructure(null, slug),
            related: null,
            onSelectRelated: () => {},
            onViewGraph: () => {},
          }),
          dark,
        );
        const surfaces = renderedCategorySurfaces(document.body);
        expect(surfaces.length, `tile/badge/View graph ${slug} dark=${dark}`).toBeGreaterThanOrEqual(3);
        for (const surface of surfaces) {
          expect(surface.bg, slug).toBe(hue);
          expect(surface.fg, slug).toBe(categoryForeground(hue));
          expect(contrastFgBg(surface.fg, surface.bg), slug).toBeGreaterThanOrEqual(4.5);
        }
        const viewGraph = surfaces.map((surface) => surface.el).find((el) => el.tagName === 'BUTTON');
        expect(viewGraph).toBeDefined();
        expect(viewGraph!.className).not.toMatch(/brightness|hover:bg-|focus:bg-/);
        unmount();
      }
    }
  });

  it('computes each hue ratio once against its pinned foreground polarity (>=4.5:1, pinned table)', () => {
    for (const [hue, fg] of Object.entries(PINNED_FG)) {
      const ratio = contrastFgBg(fg, hue);
      expect(ratio, `${hue} vs ${fg}`).toBeGreaterThanOrEqual(4.5);
      expect(Math.abs(ratio - PINNED_RATIOS[hue]!), `${hue} pinned ratio`).toBeLessThan(0.05);
    }
  });

  it('holds the #a855f7 boundary fixture and fails the known-bad polarities as negatives', () => {
    expect(contrastFgBg('#000000', '#a855f7')).toBeGreaterThanOrEqual(4.5);
    expect(Math.abs(contrastFgBg('#000000', '#a855f7') - 5.31)).toBeLessThan(0.05);

    expect(contrastFgBg('#000000', '#6b7280')).toBeLessThan(4.5);
    expect(Math.abs(contrastFgBg('#000000', '#6b7280') - 4.34)).toBeLessThan(0.05);
    expect(contrastFgBg('#ffffff', '#14b8a6')).toBeLessThan(4.5);
    expect(Math.abs(contrastFgBg('#ffffff', '#14b8a6') - 2.49)).toBeLessThan(0.05);

    const whiteOnHue = Object.keys(PINNED_FG).filter((hue) => hue !== '#6b7280');
    for (const hue of whiteOnHue) {
      const ratio = contrastFgBg('#ffffff', hue);
      expect(ratio, `white on ${hue}`).toBeLessThan(4.5);
      expect(ratio).toBeGreaterThanOrEqual(1.9);
      expect(ratio).toBeLessThanOrEqual(4.0);
    }
  });

  it('AnatomyDetail renders the pinned inline pair on tile/badge/View graph in light and .dark, with a non-background hover', () => {
    for (const dark of [false, true]) {
      for (const [category, hue] of [['TISSUE', '#a855f7'], ['OTHER', '#6b7280']] as const) {
        const { unmount } = renderInTheme(
          React.createElement(AnatomyDetail, {
            structure: anatomyStructure(category),
            related: null,
            onSelectRelated: () => {},
            onViewGraph: () => {},
          }),
          dark,
        );
        const surfaces = renderedCategorySurfaces(document.body);
        expect(surfaces.length, `AnatomyDetail surfaces ${category} dark=${dark}`).toBeGreaterThanOrEqual(3);
        for (const surface of surfaces) {
          expect(surface.bg, category).toBe(hue);
          expect(surface.fg, category).toBe(PINNED_FG[hue]);
          expect(contrastFgBg(surface.fg, surface.bg)).toBeGreaterThanOrEqual(4.5);
        }
        const viewGraph = surfaces.map((surface) => surface.el).find((el) => el.tagName === 'BUTTON');
        expect(viewGraph).toBeDefined();
        expect(viewGraph!.className).toContain('hover:underline');
        expect(viewGraph!.className).not.toMatch(
          /brightness|hover:bg-|focus:bg-|active:bg-|hover:text-|focus:text-|active:text-/,
        );
        unmount();
      }
    }
  });

  it('AnatomyExplorer active chip renders the pinned pair while inactive chips keep the token classes (light and .dark)', async () => {
    for (const dark of [false, true]) {
      const { unmount } = renderInTheme(React.createElement(AnatomyExplorer), dark);
      const chips = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button[aria-pressed]'));
      expect(chips.length).toBeGreaterThanOrEqual(7);
      for (const chip of chips) {
        expect(chip.style.background, 'inactive chip must not carry an inline hue').toBe('');
      }
      fireEvent.click(chips[0]!);
      await waitFor(() => expect(normalizeHex(chips[0]!.style.background)).not.toBe(''));
      const active = chips[0]!;
      const hue = normalizeHex(active.style.background);
      expect(Object.values(CATEGORY_COLORS)).toContain(hue);
      expect(normalizeHex(active.style.color)).toBe(PINNED_FG[hue]);
      expect(contrastFgBg(normalizeHex(active.style.color), hue)).toBeGreaterThanOrEqual(4.5);
      unmount();
    }
  });

  it('AnatomyGraphModal Open button renders the resolved AA pair (light and .dark)', async () => {
    for (const dark of [false, true]) {
      for (const [slug, hue] of [
        ['system', '#3b82f6'],
        ['unknown-slug', FALLBACK_HUE],
      ] as const) {
        vi.mocked(anatomyService.getGraph).mockResolvedValueOnce({
          root_id: 's1',
          nodes: [
            {
              id: 's1',
              category: null,
              class_concept_slug: slug,
              name: 'Structure One',
              depth: 0,
            },
          ],
          edges: [],
        } as never);
        const { unmount } = renderInTheme(
          React.createElement(AnatomyGraphModal, {
            isOpen: true,
            onClose: () => {},
            initialStructure: anatomyStructure(null, slug),
            onNavigate: () => {},
          }),
          dark,
        );
        const openEl = await waitFor(() => {
          const found = Array.from(document.body.querySelectorAll('button')).find(
            (b) => normalizeHex(b.style.background) === hue,
          );
          expect(found, `Open button ${slug} dark=${dark}`).toBeDefined();
          return found!;
        });
        expect(normalizeHex(openEl.style.background), slug).toBe(hue);
        expect(normalizeHex(openEl.style.color), slug).toBe(categoryForeground(hue));
        expect(
          contrastFgBg(normalizeHex(openEl.style.color), normalizeHex(openEl.style.background)),
          slug,
        ).toBeGreaterThanOrEqual(4.5);
        for (const surface of renderedCategorySurfaces(document.body)) {
          expect(surface.bg, slug).toBe(hue);
          if (!surface.fg) {
            expect(
              Math.max(contrastFgBg('#ffffff', surface.bg), contrastFgBg('#000000', surface.bg)),
              `${slug} dot visibility`,
            ).toBeGreaterThanOrEqual(3);
            continue;
          }
          expect(contrastFgBg(surface.fg, surface.bg), slug).toBeGreaterThanOrEqual(4.5);
        }
        unmount();
      }
    }
  });

  it('AnatomyGraphView node labels and edge labels render AA pairs (light and .dark)', () => {
    for (const dark of [false, true]) {
      flowCapture.nodes = [];
      flowCapture.edges = [];
      const nodes = (Object.keys(CATEGORY_COLORS) as AnatomyCategory[]).map((category, index) => ({
        id: `n${index}`,
        category,
        name: category,
        depth: index === 0 ? 0 : 1,
      })) as never[];
      nodes.push({
        id: 'nx',
        category: null,
        class_concept_slug: 'unknown-slug',
        name: 'Category-less',
        depth: 1,
      } as never);
      const { unmount } = renderInTheme(
        React.createElement(AnatomyGraphView, {
          rootId: 'n0',
          nodes: nodes as never,
          edges: [{ source_id: 'n0', target_id: 'n1', relation_type: 'PART_OF' } as never],
          onSelectNode: () => {},
        }),
        dark,
      );
      expect(flowCapture.nodes.length).toBe(nodes.length);
      for (const node of flowCapture.nodes) {
        const bg = node.style?.background as string;
        expect(Object.values(CATEGORY_COLORS), bg).toContain(bg);
        expect(node.style?.color, bg).toBe(categoryForeground(bg));
        expect(contrastFgBg(node.style!.color!, bg), bg).toBeGreaterThanOrEqual(4.5);
      }
      expect(flowCapture.edges.length).toBe(1);
      for (const edge of flowCapture.edges) {
        const fill = edge.labelStyle?.fill as string;
        const labelBg = edge.labelBgStyle?.fill as string;
        expect(contrastFgBg(fill, labelBg)).toBeGreaterThanOrEqual(4.5);
      }
      unmount();
    }
  });
});
