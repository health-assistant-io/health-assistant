/**
 * Plan 0023 W3 — guarded evidence capture for clipping elimination, workspace
 * stability, DataTable/tab/modal responsive shells.
 *
 * Fail-closed gates:
 * - HA_CAPTURE_INSTANCE must equal neuronection_health_demo;
 * - GET /api/v1/config/public must report demo_mode === true;
 * - the seeded synthetic dataset marker (DEMO-####) patient must exist;
 * - the marker patient is pinned as the active patient context and every
 *   clinical scene record is resolved only from that patient's guarded reads;
 * - missing required records or non-DEMO usage patients fail the spec (never
 *   silently skipped);
 * - before every screenshot, identity/account/tenant/audit/integration-config/
 *   diagnostics-sensitive tokens are masked in the DOM in memory only, and
 *   token-shaped DOM substrings (Bearer/JWT/cookie/userinfo URL) fail closed;
 * - manifest/provenance/README/hashes/logs contain normalized route templates
 *   only (never raw UUID/ULID/email); secret env values and email/UUID patterns
 *   are scanned by the shared artifact guard;
 * - the full scene × viewport × theme matrix is asserted when capture knobs
 *   are unset.
 */
import { test, expect, type Page, type BrowserContext, type APIRequestContext } from '@playwright/test';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

import {
  API_URL,
  FRONTEND_URL,
  loginDemo,
  loginSystemAdmin,
  setDark,
  stabilizeForVisualAudit,
  writeGuardReportSnapshot,
  isGuardErrorDenied,
  guardDeniedSummary,
  setGuardDocumentDownloadIds,
} from './ux-helpers';
import {
  assertCapturePathContained,
  assertDemoMode,
  assertEvidenceDirScanned,
  assertNoSecretsInRecord,
  loadArtifactPatterns,
} from './artifact-guard.mjs';

test.use({ screenshot: 'off', video: 'off', trace: 'off' });

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const FRONTEND_ROOT = resolve(HERE, '..');
const DEFAULT_EVIDENCE_ROOT = resolve(
  FRONTEND_ROOT,
  '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w3-2026-12-30',
);
const DEMO_INSTANCE = 'neuronection_health_demo';
const SYNTHETIC_MARKER = /^DEMO-\d+$/;
const MASKED_FIELDS = [
  'patient.name',
  'patient.mrn',
  'patient.birth_date',
  'patient.age',
  'account.email',
  'account.name',
  'tenant.owner.email',
  'tenant.user.email',
  'tenant.user.name',
  'audit.actor.email',
  'audit.actor.name',
  'integration.config.leaf',
  'integration.secret.leaf',
  'integration.sync_history.error_message',
  'integration.push_status',
  'diagnostics.sensitive.leaf',
];
const MIN_MASK_TOKEN_LENGTH = 2;
const MONTHS_LONG = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];
const MONTHS_SHORT = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
];
const TOKEN_SHAPES = [
  /Bearer\s+[A-Za-z0-9._~+/=-]{8,}/,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b/,
  /\b(?:sessionid|session|token|access_token|refresh_token)=[A-Za-z0-9._-]{6,}/i,
  /\buserinfo\b|https?:\/\/[^/\s]+@[^/\s]+/i,
];

type Viewport = { name: string; width: number; height: number };
const VIEWPORTS: Viewport[] = [
  { name: 'phone-390', width: 390, height: 844 },
  { name: 'tablet-768', width: 768, height: 1024 },
  { name: 'laptop-1366', width: 1366, height: 768 },
  { name: 'desktop-1920', width: 1920, height: 1080 },
  { name: 'wide-2560', width: 2560, height: 1440 },
];
const THEMES = ['light', 'dark'] as const;

type CaptureScene = {
  name: string;
  path: string;
  route: string;
  state: string;
  system?: boolean;
  prepare?: (page: Page) => Promise<void>;
};

export function assertW3CaptureEnv(env = process.env) {
  const instance = String(env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (instance !== DEMO_INSTANCE) {
    throw new Error('capture-w3: HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  }
  if (!env.HA_FRONTEND_URL || !env.HA_API_URL) {
    throw new Error('capture-w3: HA_FRONTEND_URL and HA_API_URL are required');
  }
  return { instance };
}

export function assertW3SyntheticDataset(patients: Array<Record<string, any>>) {
  const marker = patients.find(
    (patient) => typeof patient?.mrn === 'string' && SYNTHETIC_MARKER.test(patient.mrn),
  );
  if (!marker) {
    throw new Error('capture-w3: seeded synthetic dataset marker (DEMO-####) not found');
  }
  if (typeof marker.mrn !== 'string' || !SYNTHETIC_MARKER.test(marker.mrn)) {
    throw new Error('capture-w3: marker MRN must match DEMO-####');
  }
  return marker;
}

export async function assertMarkerPatientContext(page: Page, marker: Record<string, any>): Promise<void> {
  const markerId = String(marker?.id ?? '');
  const markerMrn = String(marker?.mrn ?? '');
  if (!markerId || !SYNTHETIC_MARKER.test(markerMrn)) {
    throw new Error('capture-w3: marker patient id/MRN invalid');
  }
  const context = await page.evaluate(() => {
    let stored: any = null;
    try {
      stored = JSON.parse(localStorage.getItem('patient-storage') || 'null');
    } catch {
      stored = null;
    }
    const current = stored?.state?.currentPatient;
    const visible = Array.from(String(document.body?.innerText ?? '').matchAll(/DEMO-\d+/g)).map((m) => m[0]);
    return {
      currentId: current?.id != null ? String(current.id) : null,
      currentMrn: current?.mrn != null ? String(current.mrn) : null,
      visible,
    };
  });
  if (context.currentId !== markerId || context.currentMrn !== markerMrn) {
    throw new Error('capture-w3: marker patient context not pinned');
  }
  if (context.visible.some((mrn) => mrn !== markerMrn)) {
    throw new Error('capture-w3: non-marker DEMO patient visible');
  }
}

function patientName(patient: Record<string, any>): string {
  const given = Array.isArray(patient?.name?.given) ? patient.name.given.join(' ') : '';
  const family = patient?.name?.family ?? '';
  return `${given} ${family}`.trim() || String(patient?.name?.text ?? '').trim();
}

function addMaskToken(tokens: string[], value: unknown) {
  if (typeof value !== 'string') return;
  const trimmed = value.trim();
  if (trimmed.length >= MIN_MASK_TOKEN_LENGTH) tokens.push(trimmed);
}

export function assertPatientIdentityTokenized(patient: Record<string, any>, tokens: string[]) {
  const normalized = tokens.map((token) => token.trim().toLowerCase());
  const required = [patientName(patient), String(patient?.mrn ?? '')].filter(Boolean);
  for (const value of required) {
    if (!normalized.includes(value.toLowerCase())) {
      throw new Error('capture-w3: un-tokened patient name/MRN detected');
    }
  }
  return true;
}

function dateMaskTokens(raw: unknown): string[] {
  if (typeof raw !== 'string') return [];
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim());
  if (!match) return raw.trim() ? [raw.trim()] : [];
  const [, rawYear, rawMonth, rawDay] = match;
  const year = Number(rawYear);
  const month = Number(rawMonth);
  const day = Number(rawDay);
  const monthIndex = month - 1;
  const monthLong = MONTHS_LONG[monthIndex];
  const monthShort = MONTHS_SHORT[monthIndex];
  const date = new Date(Date.UTC(year, monthIndex, day));
  const tokens = [
    raw.trim(),
    `${year}/${rawMonth}/${rawDay}`,
    `${month}/${day}/${year}`,
    `${rawMonth}/${rawDay}/${year}`,
    `${rawDay}/${rawMonth}/${year}`,
  ];
  if (monthLong && monthShort) {
    tokens.push(
      `${monthLong} ${day}, ${year}`,
      `${monthShort} ${day}, ${year}`,
      `${day} ${monthShort} ${year}`,
    );
  }
  for (const locale of ['en-US', 'en-GB']) {
    try {
      tokens.push(date.toLocaleDateString(locale, { timeZone: 'UTC' }));
      tokens.push(date.toLocaleDateString(locale, { timeZone: 'UTC', month: 'long', day: 'numeric', year: 'numeric' }));
      tokens.push(date.toLocaleDateString(locale, { timeZone: 'UTC', month: 'short', day: 'numeric', year: 'numeric' }));
    } catch {
      /* ignore locale formatting failures */
    }
  }
  return tokens;
}

function ageMaskTokens(raw: unknown): string[] {
  if (typeof raw !== 'string' || !raw.trim()) return [];
  const birthDate = new Date(raw);
  if (Number.isNaN(birthDate.getTime())) return [];
  const today = new Date();
  let age = today.getFullYear() - birthDate.getFullYear();
  const monthDelta = today.getMonth() - birthDate.getMonth();
  if (monthDelta < 0 || (monthDelta === 0 && today.getDate() < birthDate.getDate())) age -= 1;
  if (age < 2) {
    const months = (today.getFullYear() - birthDate.getFullYear()) * 12 + (today.getMonth() - birthDate.getMonth());
    return [months === 1 ? '1 month' : `${months} months`];
  }
  return [`${age} years`];
}

export function collectPatientMaskTokens(patients: Array<Record<string, any>>): string[] {
  const tokens: string[] = [];
  for (const patient of patients) {
    const given = Array.isArray(patient?.name?.given) ? patient.name.given : [];
    const family = patient?.name?.family;
    addMaskToken(tokens, patientName(patient));
    addMaskToken(tokens, given.join(' '));
    for (const part of given) addMaskToken(tokens, part);
    addMaskToken(tokens, family);
    addMaskToken(tokens, patient?.name?.text);
    addMaskToken(tokens, patient?.mrn);
    if (typeof patient?.birth_date === 'string') {
      addMaskToken(tokens, patient.birth_date);
      for (const token of dateMaskTokens(patient.birth_date)) addMaskToken(tokens, token);
      for (const token of ageMaskTokens(patient.birth_date)) addMaskToken(tokens, token);
    }
  }
  return tokens;
}

function collectEmailAccountTokens(value: unknown, tokens: string[], keyHint = '') {
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return;
    if (trimmed.includes('@')) addMaskToken(tokens, trimmed);
    if (/email|name|owner|actor|user/i.test(keyHint) && !/status|role|id$/i.test(keyHint)) {
      addMaskToken(tokens, trimmed);
    }
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) collectEmailAccountTokens(item, tokens, keyHint);
    return;
  }
  if (value && typeof value === 'object') {
    for (const [key, entry] of Object.entries(value as Record<string, unknown>)) {
      collectEmailAccountTokens(entry, tokens, key);
    }
  }
}

function collectSensitiveLeafTokens(value: unknown, tokens: string[]): void {
  if (typeof value === 'string') {
    addMaskToken(tokens, value);
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) collectSensitiveLeafTokens(item, tokens);
    return;
  }
  if (value && typeof value === 'object') {
    for (const entry of Object.values(value as Record<string, unknown>)) {
      collectSensitiveLeafTokens(entry, tokens);
    }
  }
}

async function collectAccountMaskTokens(
  request: APIRequestContext,
  envEmails: Array<string | undefined>,
): Promise<string[]> {
  const tokens: string[] = [];
  for (const email of envEmails) addMaskToken(tokens, email);
  const res = await request.get(`${API_URL}/me/access`);
  if (!res.ok()) {
    throw new Error(`capture-w3: account access lookup failed (${res.status()})`);
  }
  collectEmailAccountTokens(await res.json(), tokens, 'account');
  return tokens;
}

function normalizeMaskTokens(tokens: string[]): string[] {
  const unique = new Map<string, string>();
  for (const token of tokens) {
    const lowered = String(token ?? '').trim().toLowerCase();
    if (lowered.length >= MIN_MASK_TOKEN_LENGTH) unique.set(lowered, lowered);
  }
  return [...unique.values()].sort((a, b) => b.length - a.length);
}

export async function maskSensitiveIdentity(page: Page, tokens: string[]): Promise<{ marked: number }> {
  const normalized = normalizeMaskTokens(tokens);
  if (normalized.length === 0) {
    throw new Error('capture-w3: identity tokens unavailable; refusing to capture');
  }
  return page.evaluate(
    ({ values, tokenPatterns }: { values: string[]; tokenPatterns: string[] }) => {
      const matches = (value: string | null | undefined): boolean => {
        if (typeof value !== 'string' || !value) return false;
        const lower = value.toLowerCase();
        return values.some((token) => lower.includes(token));
      };
      const visibleWrapper = (el: Element): Element => {
        if (el.tagName === 'OPTION') return el.closest('select') ?? el.parentElement ?? el;
        return el;
      };
      const attrNames = ['title', 'alt', 'aria-label', 'aria-valuetext', 'placeholder'];
      const isInput = (el: Element): el is HTMLInputElement => el instanceof HTMLInputElement;
      const isTextArea = (el: Element): el is HTMLTextAreaElement => el instanceof HTMLTextAreaElement;
      const isSelect = (el: Element): el is HTMLSelectElement => el instanceof HTMLSelectElement;

      document.querySelectorAll('[data-w3-mask="true"]').forEach((el) => el.removeAttribute('data-w3-mask'));
      const toMark = new Set<Element>();
      const textWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (textWalker.nextNode()) {
        const node = textWalker.currentNode as Text;
        if (matches(node.nodeValue)) {
          const el = node.parentElement;
          if (el) toMark.add(visibleWrapper(el));
        }
      }
      for (const el of Array.from(document.body.querySelectorAll<HTMLElement>('*'))) {
        let matched = false;
        for (const attr of attrNames) {
          if (el.hasAttribute(attr) && matches(el.getAttribute(attr))) {
            matched = true;
            break;
          }
        }
        if (!matched && el.hasAttribute('value') && !isInput(el) && !isTextArea(el) && !isSelect(el)) {
          if (matches(el.getAttribute('value'))) matched = true;
        }
        if (!matched && isInput(el)) {
          if (matches(el.value) || matches(el.getAttribute('value'))) matched = true;
        } else if (!matched && isTextArea(el)) {
          if (matches(el.value) || matches(el.getAttribute('value'))) matched = true;
        } else if (!matched && isSelect(el)) {
          if (matches(el.value)) matched = true;
          if (!matched) {
            for (const option of Array.from(el.options)) {
              if (matches(option.text) || matches(option.value)) {
                matched = true;
                break;
              }
            }
          }
        }
        if (matched) toMark.add(visibleWrapper(el));
      }
      for (const el of toMark) el.setAttribute('data-w3-mask', 'true');
      const marked = document.querySelectorAll('[data-w3-mask="true"]').length;

      const leaks = new Set<string>();
      const isCovered = (el: Element | null): boolean => Boolean(el && el.closest('[data-w3-mask="true"]'));
      const emailPattern = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
      const tokenRes = tokenPatterns.map((pattern) => new RegExp(pattern));
      let emailLeak = false;
      let tokenLeak = false;
      let syntheticMrnLeak = false;
      const checkValue = (value: string | null | undefined, covered: boolean) => {
        if (typeof value !== 'string' || !value) return;
        if (!covered && emailPattern.test(value)) emailLeak = true;
        if (!covered && tokenRes.some((rx) => rx.test(value))) tokenLeak = true;
        if (!covered && /DEMO-\d+/.test(value)) syntheticMrnLeak = true;
      };
      const verifyWalker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (verifyWalker.nextNode()) {
        const node = verifyWalker.currentNode as Text;
        const covered = isCovered(node.parentElement);
        if (matches(node.nodeValue) && !covered) leaks.add('text');
        checkValue(node.nodeValue, covered);
      }
      for (const el of Array.from(document.body.querySelectorAll<HTMLElement>('*'))) {
        const covered = isCovered(el);
        for (const attr of attrNames) {
          if (el.hasAttribute(attr)) {
            const value = el.getAttribute(attr);
            if (matches(value) && !covered) leaks.add(`attr:${attr}`);
            checkValue(value, covered);
          }
        }
        if (el.hasAttribute('value')) {
          const value = el.getAttribute('value');
          if (matches(value) && !covered) leaks.add('attr:value');
          checkValue(value, covered);
        }
        if (isInput(el) || isTextArea(el)) {
          if (matches(el.value) && !covered) leaks.add('form:value');
          checkValue(el.value, covered);
        } else if (isSelect(el)) {
          if (matches(el.value) && !covered) leaks.add('form:select');
          checkValue(el.value, covered);
          for (const option of Array.from(el.options)) {
            if ((matches(option.text) || matches(option.value)) && !covered) leaks.add('form:option');
            checkValue(option.text, covered);
            checkValue(option.value, covered);
          }
        }
      }
      if (emailLeak) {
        throw new Error('capture-w3: unmasked email-like text detected');
      }
      if (tokenLeak) {
        throw new Error('capture-w3: token-shaped DOM substring detected');
      }
      if (syntheticMrnLeak) {
        throw new Error('capture-w3: un-tokened patient name/MRN detected');
      }
      if (leaks.size > 0) {
        throw new Error(`capture-w3: unmasked identity detected (${leaks.size} surface(s))`);
      }
      return { marked };
    },
    { values: normalized, tokenPatterns: TOKEN_SHAPES.map((rx) => rx.source) },
  );
}

function sha256File(path: string): string {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

function itemsOf(payload: any): any[] {
  if (Array.isArray(payload)) return payload;
  if (Array.isArray(payload?.items)) return payload.items;
  if (Array.isArray(payload?.data)) return payload.data;
  return [];
}

async function getJson(request: APIRequestContext, path: string, label: string): Promise<any> {
  const res = await request.get(`${API_URL}${path}`);
  if (!res.ok()) throw new Error(`capture-w3: guarded GET failed for ${label}`);
  return res.json();
}

async function resolveCatalogId(
  request: APIRequestContext,
  kind: 'medications' | 'allergies',
  records: any[],
  label: string,
): Promise<string> {
  for (const record of records) {
    const text = String(
      record?.code?.text ??
      record?.code?.display ??
      record?.code?.coding?.[0]?.display ??
      record?.name ??
      '',
    ).trim();
    if (!text) continue;
    const searchRes = await request.get(`${API_URL}/${kind}/catalog?search=${encodeURIComponent(text)}`);
    if (!searchRes.ok()) continue;
    const entries = itemsOf(await searchRes.json());
    const lowered = text.toLowerCase();
    const match = entries.find((entry) => {
      const name = String(entry?.name ?? entry?.display_name ?? entry?.title ?? '').trim().toLowerCase();
      if (!name) return false;
      return name === lowered || lowered.includes(name) || name.includes(lowered);
    });
    if (!match?.id) continue;
    const id = String(match.id);
    const detailRes = await request.get(`${API_URL}/${kind}/catalog/${encodeURIComponent(id)}`);
    if (detailRes.ok()) return id;
  }
  throw new Error(`capture-w3: required DEMO marker ${label} missing`);
}

export function requireLinkedCatalogRecord(
  records: any[],
  catalogId: string,
  label: 'medication' | 'allergy',
): any {
  const linked = records.find(
    (record) => String(record?.code?.catalog_id ?? '') === String(catalogId),
  );
  if (!linked) {
    throw new Error(
      `capture-w3: linked ${label} fixture missing (marker record code.catalog_id must equal resolved catalog id)`,
    );
  }
  return linked;
}

async function seedMarkerPatient(context: BrowserContext, patient: Record<string, any>) {
  await context.addInitScript((p) => {
    try {
      localStorage.setItem('patient-storage', JSON.stringify({ state: { patients: [p], currentPatient: p }, version: 0 }));
    } catch {
      /* ignore */
    }
  }, patient);
}

async function clickTab(page: Page, selector: string, required = false): Promise<void> {
  const tab = page.locator(selector).first();
  if (required) {
    await expect(tab, `capture-w3: required tab missing (${selector})`).toHaveCount(1);
    await tab.waitFor({ state: 'visible', timeout: 20_000 });
  }
  if (await tab.count()) {
    await tab.click();
    await page.waitForTimeout(120);
    if (required) {
      await expect(tab, `capture-w3: required tab not selected (${selector})`).toHaveAttribute('aria-selected', 'true');
    }
  }
}

async function assertCaptureNoOverflow(page: Page, label: string): Promise<void> {
  const measurements = await page.evaluate(() => {
    const main = document.querySelector('main') || document.body;
    return {
      mainScrollWidth: main.scrollWidth,
      mainClientWidth: main.clientWidth,
      docScrollWidth: document.documentElement.scrollWidth,
      docClientWidth: document.documentElement.clientWidth,
    };
  });
  expect(measurements.mainScrollWidth, `${label} main overflow`).toBeLessThanOrEqual(measurements.mainClientWidth + 1);
  expect(measurements.docScrollWidth, `${label} document overflow`).toBeLessThanOrEqual(measurements.docClientWidth + 1);
}

async function assertCaptureTargets(page: Page, label: string): Promise<void> {
  await stabilizeForVisualAudit(page);
  const tooSmall = await page.evaluate(() => {
    const selectors = [
      '[data-as="data-table"] thead button',
      '[role="tab"]',
    ];
    const failures: string[] = [];
    for (const selector of selectors) {
      for (const el of Array.from(document.querySelectorAll<HTMLElement>(selector))) {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        if (rect.width === 0 || rect.height === 0) continue;
        if (style.visibility === 'hidden' || style.display === 'none') continue;
        if (rect.width < 23.5 || rect.height < 23.5) {
          failures.push(`${selector} ${Math.round(rect.width)}x${Math.round(rect.height)}`);
        }
      }
    }
    return failures;
  });
  expect(tooSmall, `${label} controls must meet >=24px target size`).toEqual([]);
}

async function assertCaptureTabsUnclipped(page: Page, label: string): Promise<void> {
  const clipped = await page.evaluate(() => {
    const failures: string[] = [];
    for (const list of Array.from(document.querySelectorAll<HTMLElement>('[role="tablist"]'))) {
      const listRect = list.getBoundingClientRect();
      if (listRect.width === 0 || listRect.height === 0) continue;
      const listStyle = window.getComputedStyle(list);
      if (listStyle.display === 'none' || listStyle.visibility === 'hidden') continue;
      for (const tab of Array.from(list.querySelectorAll<HTMLElement>('[role="tab"]'))) {
        const tabRect = tab.getBoundingClientRect();
        if (tabRect.width === 0 || tabRect.height === 0) continue;
        const tabStyle = window.getComputedStyle(tab);
        if (tabStyle.display === 'none' || tabStyle.visibility === 'hidden') continue;
        if (
          tabRect.left < listRect.left - 2 ||
          tabRect.right > listRect.right + 2 ||
          tab.scrollWidth > tab.clientWidth + 2
        ) {
          failures.push(`${tab.id || 'tab'} clipped`);
        }
      }
    }
    return failures;
  });
  expect(clipped, `${label} tab labels must not clip`).toEqual([]);
}

async function assertCaptureDetailDataTable(
  page: Page,
  label: string,
  width: number,
  { allowEmpty = false }: { allowEmpty?: boolean } = {},
): Promise<void> {
  await expect(page.locator('[data-as="data-table"]').first(), `${label} DataTable wrapper`).toHaveCount(1);
  const cards = page.locator('[data-as="data-table-card"]');
  const rows = page.locator('[data-as="data-table-table"] tbody tr');
  const emptyState = page.locator('[data-as="data-table-empty"]');
  if (width < 768) {
    const cardCount = await cards.count();
    if (cardCount > 0) {
      await expect(cards.first(), `${label} populated mobile cards visible`).toBeVisible();
    } else {
      expect(allowEmpty, `${label} populated mobile cards required`).toBe(true);
      await expect(emptyState.first(), `${label} empty state visible`).toBeVisible();
    }
  } else {
    const rowCount = await rows.count();
    if (rowCount > 0) {
      await expect(page.locator('[data-as="data-table-table"]').first(), `${label} populated table visible`).toBeVisible();
    } else {
      expect(allowEmpty, `${label} populated table required`).toBe(true);
      await expect(emptyState.first(), `${label} empty state visible`).toBeVisible();
    }
  }
}

test('capture-w3 guarded responsive/clipping evidence', async ({ browser, context, request }) => {
  test.setTimeout(60_000 * 90);
  const captureStartedAt = Date.now();
  const { instance } = assertW3CaptureEnv();
  const outRoot = process.env.HA_CAPTURE_OUT || DEFAULT_EVIDENCE_ROOT;
  mkdirSync(DEFAULT_EVIDENCE_ROOT, { recursive: true });
  const evidenceRoot = assertCapturePathContained(outRoot, DEFAULT_EVIDENCE_ROOT);
  mkdirSync(evidenceRoot, { recursive: true });

  const cfgRes = await request.get(`${API_URL}/config/public`);
  if (!cfgRes.ok()) throw new Error('capture-w3: config/public unavailable');
  const demo = assertDemoMode(await cfgRes.json(), { instance, env: process.env });

  await loginDemo(context, request);
  const sysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
  const sysOk = await loginSystemAdmin(sysContext, sysContext.request);
  if (!sysOk) throw new Error('capture-w3: HA_SYSTEM_* required');

  const patientsBody = await getJson(context.request, '/patients?limit=100', 'patients');
  const patients: Array<Record<string, any>> = itemsOf(patientsBody);
  const markerPatient = assertW3SyntheticDataset(patients);
  const markerId = String(markerPatient.id);
  if (!markerId) throw new Error('capture-w3: marker patient id missing');

  await seedMarkerPatient(context, markerPatient);
  await seedMarkerPatient(sysContext, markerPatient);

  const patientTokens = collectPatientMaskTokens(patients);
  const demoAccountTokens = await collectAccountMaskTokens(context.request, [process.env.HA_DEMO_EMAIL]);
  const systemAccountTokens = await collectAccountMaskTokens(sysContext.request, [process.env.HA_SYSTEM_EMAIL]);
  const sharedTokens: string[] = [
    ...patientTokens,
    ...demoAccountTokens,
    ...systemAccountTokens,
    process.env.HA_DEMO_EMAIL ?? '',
    process.env.HA_SYSTEM_EMAIL ?? '',
  ];
  assertPatientIdentityTokenized(markerPatient, sharedTokens);

  // Resolve all clinical detail records only from the marker patient's own reads.
  const examsBody = await getJson(
    context.request,
    `/examinations?patient_id=${encodeURIComponent(markerId)}&limit=20`,
    'examinations',
  );
  const markerExams = itemsOf(examsBody).filter((e) => String(e?.patient_id ?? markerId) === markerId);
  const examination = markerExams[0];
  if (!examination?.id) throw new Error('capture-w3: required DEMO marker examination missing');

  const documentsBody = await getJson(context.request, '/documents', 'documents');
  const markerDocuments = itemsOf(documentsBody).filter((d) => String(d?.patient_id) === markerId);
  const document = markerDocuments[0];
  if (!document?.id) throw new Error('capture-w3: required DEMO marker document missing');

  const trendsBody = await getJson(
    context.request,
    `/analytics/trends?patient_id=${encodeURIComponent(markerId)}`,
    'biomarker trends',
  );
  const biomarkerKeys = Object.keys(trendsBody?.biomarkers ?? {});
  const biomarkerSlug = biomarkerKeys[0];
  if (!biomarkerSlug) throw new Error('capture-w3: required DEMO marker biomarker missing');

  const medsBody = await getJson(
    context.request,
    `/medications/patient/${encodeURIComponent(markerId)}`,
    'patient medications',
  );
  const markerMeds = itemsOf(medsBody);
  if (markerMeds.length === 0) throw new Error('capture-w3: required DEMO marker medication missing');
  const medicationCatalogId = await resolveCatalogId(
    context.request,
    'medications',
    markerMeds,
    'medication catalog',
  );
  requireLinkedCatalogRecord(markerMeds, medicationCatalogId, 'medication');

  const allergiesBody = await getJson(
    context.request,
    `/allergies/patient/${encodeURIComponent(markerId)}`,
    'patient allergies',
  );
  const markerAllergies = itemsOf(allergiesBody);
  if (markerAllergies.length === 0) throw new Error('capture-w3: required DEMO marker allergy missing');
  const allergyCatalogId = await resolveCatalogId(
    context.request,
    'allergies',
    markerAllergies,
    'allergy catalog',
  );
  requireLinkedCatalogRecord(markerAllergies, allergyCatalogId, 'allergy');

  // Usage patients are cross-patient reads: collect every patient token and
  // fail closed on any non-DEMO patient (never silent skip).
  const medUsage = itemsOf(await getJson(
    context.request,
    `/medications/catalog/${encodeURIComponent(String(medicationCatalogId))}/usage`,
    'medication usage',
  ));
  const allergyUsage = itemsOf(await getJson(
    context.request,
    `/allergies/catalog/${encodeURIComponent(String(allergyCatalogId))}/usage`,
    'allergy usage',
  ));
  const usagePatients = [...medUsage, ...allergyUsage]
    .map((entry) => entry?.patient)
    .filter(Boolean) as Array<Record<string, any>>;
  for (const usagePatient of usagePatients) {
    if (typeof usagePatient?.mrn !== 'string' || !SYNTHETIC_MARKER.test(usagePatient.mrn)) {
      throw new Error('capture-w3: non-DEMO usage patient detected');
    }
  }
  sharedTokens.push(...collectPatientMaskTokens(usagePatients));
  const allergyUsageAllSynthetic = allergyUsage.every(
    (entry) => typeof entry?.patient?.mrn === 'string' && SYNTHETIC_MARKER.test(entry.patient.mrn),
  );

  const activeIntegrations = itemsOf(await getJson(
    context.request,
    `/integrations/active?patient_id=${encodeURIComponent(markerId)}`,
    'active integrations',
  ));
  const integration = activeIntegrations[0];
  if (!integration?.id) throw new Error('capture-w3: required seeded synthetic integration instance missing');
  const integrationId = String(integration.id);
  const integrationDetails = await getJson(
    context.request,
    `/integrations/instance/${encodeURIComponent(integrationId)}/details?patient_id=${encodeURIComponent(markerId)}`,
    'integration details',
  );
  if (integrationDetails?.user_config) collectSensitiveLeafTokens(integrationDetails.user_config, sharedTokens);
  if (integrationDetails?.config) collectSensitiveLeafTokens(integrationDetails.config, sharedTokens);
  if (integrationDetails?.instance_name) addMaskToken(sharedTokens, integrationDetails.instance_name);
  if (Array.isArray(integrationDetails?.sync_history)) {
    for (const log of integrationDetails.sync_history) {
      if (typeof log?.error_message === 'string') {
        collectSensitiveLeafTokens(log.error_message, sharedTokens);
      }
    }
  }
  if (integrationDetails?.push_status) collectSensitiveLeafTokens(integrationDetails.push_status, sharedTokens);
  const diagnosticsPayload = await getJson(
    context.request,
    `/integrations/instance/${encodeURIComponent(integrationId)}/diagnostics?patient_id=${encodeURIComponent(markerId)}`,
    'integration diagnostics',
  );
  collectSensitiveLeafTokens(diagnosticsPayload, sharedTokens);

  const tenantsBody = await getJson(sysContext.request, '/admin/tenants?limit=50', 'tenants');
  const tenants = itemsOf(tenantsBody);
  const tenant = tenants[0];
  if (!tenant?.id) throw new Error('capture-w3: required system tenant missing');
  const tenantId = String(tenant.id);
  const tenantDetail = await getJson(sysContext.request, `/admin/tenants/${encodeURIComponent(tenantId)}`, 'tenant detail');
  collectEmailAccountTokens(tenantDetail, sharedTokens, 'tenant');
  const tenantUsers = itemsOf(await getJson(sysContext.request, `/admin/tenants/${encodeURIComponent(tenantId)}/users?limit=100`, 'tenant users'));
  collectEmailAccountTokens(tenantUsers, sharedTokens, 'user');
  const tenantAudit = await getJson(sysContext.request, `/admin/tenants/${encodeURIComponent(tenantId)}/audit?limit=50`, 'tenant audit');
  collectEmailAccountTokens(tenantAudit, sharedTokens, 'audit');

  const auditBody = await getJson(context.request, '/admin/audit?limit=50', 'admin audit');
  if (itemsOf(auditBody).length === 0) throw new Error('capture-w3: required audit event missing');
  collectEmailAccountTokens(auditBody, sharedTokens, 'actor');

  if (normalizeMaskTokens(sharedTokens).length === 0) {
    throw new Error('capture-w3: identity tokens unavailable; refusing to capture');
  }

  const dataset = {
    instance,
    demoMode: demo.demoMode,
    synthetic: true,
    marker: 'DEMO-####',
    patientCount: patients.length,
    usagePatientCount: usagePatients.length,
  };
  setGuardDocumentDownloadIds(context, [document.id]);
  setGuardDocumentDownloadIds(sysContext, []);

  const clickTabIfPresent = async (p: Page, selector: string, required = false) => {
    await clickTab(p, selector, required);
  };

  const scrollExamTabIntoView = async (p: Page) => {
    const tablist = p.locator('[role="tablist"]').first();
    if (await tablist.count()) {
      await tablist.evaluate((el) => {
        const anchor = el.closest('[class*="scroll-mt-32"]') ?? el;
        anchor.scrollIntoView({ block: 'start' });
      });
      await p.waitForTimeout(160);
    }
  };

  const scrollFirstDataTableIntoView = async (p: Page) => {
    const table = p.locator('[data-as="data-table"]').first();
    if (await table.count()) {
      await table.evaluate((el) => el.scrollIntoView({ block: 'start' }));
      await p.waitForTimeout(160);
    }
  };

  const sceneSpecs: Array<CaptureScene & { conditional?: boolean }> = [
    { name: 'task-monitor', path: '/task-monitor', route: '/task-monitor', state: 'default' },
    {
      name: 'examination-detail',
      path: `/examinations/${examination.id}`,
      route: '/examinations/:id',
      state: 'overview',
      prepare: scrollExamTabIntoView,
    },
    {
      name: 'examination-biomarkers',
      path: `/examinations/${examination.id}/biomarkers`,
      route: '/examinations/:id/biomarkers',
      state: 'biomarkers',
      prepare: scrollExamTabIntoView,
    },
    {
      name: 'examination-imaging',
      path: `/examinations/${examination.id}/imaging`,
      route: '/examinations/:id/imaging',
      state: 'imaging',
      prepare: scrollExamTabIntoView,
    },
    {
      name: 'examination-documents',
      path: `/examinations/${examination.id}/documents`,
      route: '/examinations/:id/documents',
      state: 'documents',
      prepare: scrollExamTabIntoView,
    },
    { name: 'biomarker-history', path: `/biomarkers/details/${encodeURIComponent(biomarkerSlug)}/history`, route: '/biomarkers/details/:id', state: 'history' },
    { name: 'biomarker-trends', path: '/biomarkers', route: '/biomarkers', state: 'table' },
    { name: 'document-detail', path: `/documents/${document.id}`, route: '/documents/:id', state: 'detail' },
    { name: 'medication-detail', path: `/medications/details/${encodeURIComponent(String(medicationCatalogId))}`, route: '/medications/details/:id', state: 'auto-info-or-prescription' },
    {
      name: 'medication-detail-prescription',
      path: `/medications/details/${encodeURIComponent(String(medicationCatalogId))}`,
      route: '/medications/details/:id',
      state: 'prescription',
      prepare: async (p) => {
        await clickTabIfPresent(p, '#medication-tab-prescription', true);
        await scrollFirstDataTableIntoView(p);
      },
    },
    {
      name: 'allergy-detail',
      path: `/allergies/details/${encodeURIComponent(String(allergyCatalogId))}`,
      route: '/allergies/details/:id',
      state: 'info',
      prepare: async (p) => clickTabIfPresent(p, '#allergy-tab-info'),
    },
    ...(allergyUsageAllSynthetic
      ? [{
          name: 'allergy-detail-reactions',
          path: `/allergies/details/${encodeURIComponent(String(allergyCatalogId))}`,
          route: '/allergies/details/:id',
          state: 'reactions',
          prepare: async (p: Page) => clickTabIfPresent(p, '#allergy-tab-reactions', true),
        }]
      : []),
    { name: 'integration-detail', path: `/settings/integrations/${integrationId}`, route: '/settings/integrations/:id', state: 'overview' },
    {
      name: 'integration-detail-data',
      path: `/settings/integrations/${integrationId}`,
      route: '/settings/integrations/:id',
      state: 'data',
      prepare: async (p) => {
        await clickTabIfPresent(p, '#integration-detail-tabs-tab-data', true);
        await scrollFirstDataTableIntoView(p);
      },
    },
    { name: 'tenant-management', path: '/admin/system/tenants', route: '/admin/system/tenants', state: 'default', system: true },
    { name: 'tenant-detail', path: `/admin/system/tenants/${tenantId}`, route: '/admin/system/tenants/:id', state: 'overview', system: true },
    {
      name: 'tenant-detail-users',
      path: `/admin/system/tenants/${tenantId}`,
      route: '/admin/system/tenants/:id',
      state: 'users',
      system: true,
      prepare: async (p) => {
        await clickTabIfPresent(p, '#tenant-detail-tabs-tab-users', true);
        await p.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
        await p.waitForTimeout(160);
      },
    },
    {
      name: 'audit-viewer',
      path: '/admin/tenant/audit',
      route: '/admin/tenant/audit',
      state: 'default',
      prepare: async (p) => {
        const region = p.locator('main [data-as="scroll-region"]').first();
        if (await region.count()) {
          await region.evaluate((el) => el.scrollIntoView({ block: 'start' }));
          await p.waitForTimeout(160);
        }
      },
    },
    { name: 'allergy-list', path: '/allergies', route: '/allergies', state: 'default' },
    { name: 'vaccination-list', path: '/vaccinations', route: '/vaccinations', state: 'default' },
    { name: 'medication-list', path: '/medications', route: '/medications', state: 'default' },
    {
      name: 'workspace-examinations',
      path: '/examinations',
      route: '/examinations',
      state: 'split-480',
      prepare: async (p) => {
        await p.evaluate(() => {
          try {
            localStorage.setItem('ha-workspace-split:examinations', '480');
          } catch {
            /* ignore */
          }
        });
        await p.reload({ waitUntil: 'domcontentloaded', timeout: 45_000 });
        await p.locator('[data-workspace-layout="true"]').first().waitFor({ state: 'visible', timeout: 30_000 });
        await p.waitForTimeout(160);
      },
    },
  ];

  const activeViewports = process.env.W3_CAPTURE_VIEWPORT_LIMIT
    ? VIEWPORTS.slice(0, Number(process.env.W3_CAPTURE_VIEWPORT_LIMIT))
    : VIEWPORTS;
  const sceneFilter = process.env.W3_CAPTURE_SCENE_FILTER
    ? new RegExp(process.env.W3_CAPTURE_SCENE_FILTER)
    : null;
  const knobs = {
    sceneFilter: process.env.W3_CAPTURE_SCENE_FILTER ?? null,
    viewportLimit: process.env.W3_CAPTURE_VIEWPORT_LIMIT ?? null,
  };

  const provenance: Array<{
    path: string;
    sha256: string;
    scene: string;
    route: string;
    state: string;
    viewport: string;
    theme: string;
    masked: true;
    maskedFields: string[];
    maskedNodes: number;
  }> = [];
  const skippedScenes: Array<{
    scene: string;
    route: string;
    state: string;
    viewport: string;
    theme: string;
    reason: string;
  }> = [];
  const scenesCaptured = new Set<string>();

  for (const vp of activeViewports) {
    for (const theme of THEMES) {
      const cycleContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
      const cycleSysContext = await browser.newContext({ baseURL: FRONTEND_URL, serviceWorkers: 'block' });
      await loginDemo(cycleContext, cycleContext.request);
      const cycleSysOk = await loginSystemAdmin(cycleSysContext, cycleSysContext.request);
      if (!cycleSysOk) throw new Error('capture-w3: HA_SYSTEM_* required');
      await seedMarkerPatient(cycleContext, markerPatient);
      await seedMarkerPatient(cycleSysContext, markerPatient);
      setGuardDocumentDownloadIds(cycleContext, [document.id]);
      setGuardDocumentDownloadIds(cycleSysContext, []);
      const demoPage = await cycleContext.newPage();
      const sysPage = await cycleSysContext.newPage();
      for (const scene of sceneSpecs) {
        if (sceneFilter && !sceneFilter.test(scene.name)) continue;
        const p = scene.system ? sysPage : demoPage;
        await p.setViewportSize({ width: vp.width, height: vp.height });
        await p.goto(scene.path, { waitUntil: 'domcontentloaded', timeout: 45_000 });
        const readySelector = scene.name.startsWith('integration-detail') ? 'main [role="tablist"]' : 'main h1';
        const readyLocator = p.locator(readySelector).first();
        await readyLocator.waitFor({ state: 'visible', timeout: 30_000 });
        await p.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
        await readyLocator.waitFor({ state: 'visible', timeout: 30_000 });
        await p.waitForTimeout(220);
        await setDark(p, theme === 'dark');
        await p.waitForTimeout(120);
        if (scene.prepare) await scene.prepare(p);

        const isClinicalScene = !scene.system && scene.name !== 'audit-viewer';
        if (isClinicalScene) {
          await assertMarkerPatientContext(p, markerPatient);
        }

        let state = scene.state;
        if (scene.name === 'medication-detail') {
          const selectedTabId = await p
            .locator('[role="tab"][aria-selected="true"]')
            .first()
            .getAttribute('id')
            .catch(() => null);
          state = selectedTabId?.includes('prescription') ? 'prescription' : 'info';
        }

        const { marked } = await maskSensitiveIdentity(p, sharedTokens);
        await stabilizeForVisualAudit(p);
        const subdir = resolve(evidenceRoot, 'captures', `${vp.name}-${theme}`);
        mkdirSync(subdir, { recursive: true });
        const filename = `${scene.name}.png`;
        const abs = assertCapturePathContained(resolve(subdir, filename), evidenceRoot);
        await p.screenshot({
          path: abs,
          mask: marked > 0 ? [p.locator('[data-w3-mask="true"]')] : [],
        });
        provenance.push({
          path: `captures/${vp.name}-${theme}/${filename}`,
          sha256: sha256File(abs),
          scene: scene.name,
          route: scene.route,
          state,
          viewport: vp.name,
          theme,
          masked: true,
          maskedFields: MASKED_FIELDS,
          maskedNodes: marked,
        });
        scenesCaptured.add(scene.name);
      }
      writeGuardReportSnapshot(cycleContext, 'capture', `capture-w3-${vp.name}-${theme}-demo`);
      writeGuardReportSnapshot(cycleSysContext, 'capture', `capture-w3-${vp.name}-${theme}-system`);
      if (isGuardErrorDenied(cycleContext)) {
        throw new Error(`capture guard denied (${vp.name}/${theme}): ${guardDeniedSummary(cycleContext)}`);
      }
      if (isGuardErrorDenied(cycleSysContext)) {
        throw new Error(`capture system guard denied (${vp.name}/${theme}): ${guardDeniedSummary(cycleSysContext)}`);
      }
      await cycleContext.close();
      await cycleSysContext.close();
    }
  }

  const expectedMatrixSize = sceneSpecs.length * activeViewports.length * THEMES.length;
  if (!sceneFilter && !knobs.viewportLimit) {
    expect(provenance.length, 'full capture matrix coverage').toBe(expectedMatrixSize);
    expect(scenesCaptured.size, 'all scenes captured').toBe(sceneSpecs.length);
    for (const scene of sceneSpecs) {
      for (const vp of VIEWPORTS) {
        for (const theme of THEMES) {
          expect(
            provenance.some((entry) => entry.scene === scene.name && entry.viewport === vp.name && entry.theme === theme),
            `missing matrix cell ${scene.name}/${vp.name}/${theme}`,
          ).toBe(true);
        }
      }
    }
  }
  expect(sceneSpecs.some((scene) => scene.name === 'allergy-detail-reactions') || !allergyUsageAllSynthetic).toBe(true);

  const patterns = loadArtifactPatterns();
  const provenancePath = resolve(evidenceRoot, 'capture-provenance.json');
  assertNoSecretsInRecord(provenance, { file: 'capture-provenance.json', patterns });
  writeFileSync(provenancePath, `${JSON.stringify(provenance, null, 2)}\n`);
  const manifest = {
    spec: 'capture-w3.capture.ts',
    instance,
    demoMode: demo.demoMode,
    dataset,
    maskedFields: MASKED_FIELDS,
    scenes: [...scenesCaptured].sort(),
    sceneMeta: sceneSpecs.map((scene) => ({
      name: scene.name,
      route: scene.route,
      state: scene.state,
      system: Boolean(scene.system),
    })),
    skippedScenes,
    viewports: activeViewports,
    themes: THEMES,
    knobs,
    captureCount: provenance.length,
    durationMs: Date.now() - captureStartedAt,
    provenancePath: 'capture-provenance.json',
    noNetworkConsoleStorageDumps: true,
    timestamp: new Date().toISOString(),
  };
  assertNoSecretsInRecord(manifest, { file: 'manifest.json', patterns });
  writeFileSync(resolve(evidenceRoot, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`);
  assertEvidenceDirScanned(evidenceRoot, { requireFiles: true });

  writeGuardReportSnapshot(context, 'capture', 'capture-w3-demo');
  writeGuardReportSnapshot(sysContext, 'capture', 'capture-w3-system');
  if (isGuardErrorDenied(context)) throw new Error(`capture guard denied: ${guardDeniedSummary(context)}`);
  if (isGuardErrorDenied(sysContext)) throw new Error(`capture system guard denied: ${guardDeniedSummary(sysContext)}`);
  await sysContext.close();
});

test('capture-w3 populated detail DataTables browser assertions', async ({ context, page, request }) => {
  test.setTimeout(60_000 * 60);
  await loginDemo(context, request);
  const patients = itemsOf(await getJson(context.request, '/patients?limit=100', 'patients'));
  const markerPatient = assertW3SyntheticDataset(patients);
  const markerId = String(markerPatient.id);
  if (!markerId) throw new Error('capture-w3: marker patient id missing');
  await seedMarkerPatient(context, markerPatient);

  const meds = itemsOf(
    await getJson(context.request, `/medications/patient/${encodeURIComponent(markerId)}`, 'patient medications'),
  );
  if (meds.length === 0) throw new Error('capture-w3: required DEMO marker medication missing');
  const medicationCatalogId = await resolveCatalogId(context.request, 'medications', meds, 'medication catalog');
  requireLinkedCatalogRecord(meds, medicationCatalogId, 'medication');

  const allergies = itemsOf(
    await getJson(context.request, `/allergies/patient/${encodeURIComponent(markerId)}`, 'patient allergies'),
  );
  if (allergies.length === 0) throw new Error('capture-w3: required DEMO marker allergy missing');
  const allergyCatalogId = await resolveCatalogId(context.request, 'allergies', allergies, 'allergy catalog');
  requireLinkedCatalogRecord(allergies, allergyCatalogId, 'allergy');

  const activeIntegrations = itemsOf(
    await getJson(
      context.request,
      `/integrations/active?patient_id=${encodeURIComponent(markerId)}`,
      'active integrations',
    ),
  );
  const integration = activeIntegrations[0];
  if (!integration?.id) throw new Error('capture-w3: required seeded synthetic integration instance missing');
  const integrationId = String(integration.id);

  const detailViewports = [
    { name: 'phone-320', width: 320, height: 720, theme: 'light' },
    { name: 'phone-390', width: 390, height: 844, theme: 'light' },
    { name: 'tablet-768', width: 768, height: 1024, theme: 'light' },
    { name: 'dark-320', width: 320, height: 720, theme: 'dark' },
    { name: 'dark-390', width: 390, height: 844, theme: 'dark' },
    { name: 'dark-768', width: 768, height: 1024, theme: 'dark' },
    { name: 'laptop-1366', width: 1366, height: 768, theme: 'light' },
    { name: 'desktop-1920', width: 1920, height: 1080, theme: 'light' },
    { name: 'wide-2560', width: 2560, height: 1440, theme: 'light' },
  ] as const;

  let cells = 0;
  for (const vp of detailViewports) {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const themeDark = vp.theme === 'dark';

    const medicationLabel = `medication-detail-prescription@${vp.name}:${vp.theme}`;
    await page.goto(`/medications/details/${encodeURIComponent(medicationCatalogId)}`, { waitUntil: 'domcontentloaded' });
    await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 30_000 });
    await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
    await setDark(page, themeDark);
    await page.waitForTimeout(120);
    await assertMarkerPatientContext(page, markerPatient);
    await clickTab(page, '#medication-tab-prescription', true);
    await assertCaptureDetailDataTable(page, medicationLabel, vp.width);
    await assertCaptureNoOverflow(page, medicationLabel);
    await assertCaptureTargets(page, medicationLabel);
    await assertCaptureTabsUnclipped(page, medicationLabel);
    cells += 1;

    const allergyLabel = `allergy-detail-reactions@${vp.name}:${vp.theme}`;
    await page.goto(`/allergies/details/${encodeURIComponent(allergyCatalogId)}`, { waitUntil: 'domcontentloaded' });
    await page.locator('main h1').first().waitFor({ state: 'visible', timeout: 30_000 });
    await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
    await setDark(page, themeDark);
    await page.waitForTimeout(120);
    await assertMarkerPatientContext(page, markerPatient);
    await clickTab(page, '#allergy-tab-reactions', true);
    await assertCaptureDetailDataTable(page, allergyLabel, vp.width);
    await assertCaptureNoOverflow(page, allergyLabel);
    await assertCaptureTargets(page, allergyLabel);
    await assertCaptureTabsUnclipped(page, allergyLabel);
    cells += 1;

    const integrationLabel = `integration-detail-data@${vp.name}:${vp.theme}`;
    await page.goto(`/settings/integrations/${integrationId}`, { waitUntil: 'domcontentloaded' });
    await page.locator('main [role="tablist"]').first().waitFor({ state: 'visible', timeout: 30_000 });
    await page.waitForLoadState('networkidle', { timeout: 20_000 }).catch(() => undefined);
    await setDark(page, themeDark);
    await page.waitForTimeout(120);
    await clickTab(page, '#integration-detail-tabs-tab-data', true);
    await assertCaptureDetailDataTable(page, integrationLabel, vp.width, { allowEmpty: true });
    await assertCaptureNoOverflow(page, integrationLabel);
    await assertCaptureTargets(page, integrationLabel);
    await assertCaptureTabsUnclipped(page, integrationLabel);
    cells += 1;
  }

  expect(cells).toBe(detailViewports.length * 3);
  console.log(
    `capture-w3 populated detail assertions: ${cells} cells passed (medication-detail-prescription, allergy-detail-reactions, integration-detail-data across 9 detail viewports/themes)`,
  );
});

test('capture-w3 masking prove selftest on synthetic fixture', async ({ page }) => {
  const fixtureTokens = [
    ...collectPatientMaskTokens([
      {
        id: 'fixture-1',
        name: { given: ['Avery'], family: 'Synth' },
        mrn: 'DEMO-9001',
        birth_date: '1985-04-12',
      },
    ]),
    'avery@example.test',
    'Avery Synth',
    'clinic.owner@example.test',
    'secret-leaf-value-xyz',
  ];
  await page.setContent(`<!doctype html><html><body><main>
    <p id="full-name">Avery Synth</p>
    <p id="account-email">avery@example.test</p>
    <p id="mrn">DEMO-9001</p>
    <p id="secret-leaf">secret-leaf-value-xyz</p>
    <label>DOB <input id="dob-input" type="date" value="1985-04-12" /></label>
    <p id="non-matching">General settings</p>
  </main></body></html>`);

  const { marked } = await maskSensitiveIdentity(page, fixtureTokens);
  expect(marked).toBeGreaterThan(0);
  const markedIds = await page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-w3-mask="true"]')).map((el) => el.id),
  );
  expect(markedIds).toEqual(expect.arrayContaining([
    'full-name',
    'account-email',
    'mrn',
    'secret-leaf',
    'dob-input',
  ]));
  expect(markedIds).not.toContain('non-matching');
});

test('capture-w3 unmasked email-like and token-shaped DOM text fail closed', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><main><p id="unknown-email">unknown.person@example.test</p></main></body></html>');
  await expect(maskSensitiveIdentity(page, ['Sentry Token'])).rejects.toThrow(
    'capture-w3: unmasked email-like text detected',
  );
  await page.setContent('<!doctype html><html><body><main><p>Bearer abcdefghijklmnop</p></main></body></html>');
  await expect(maskSensitiveIdentity(page, ['Sentry Token'])).rejects.toThrow(
    'capture-w3: token-shaped DOM substring detected',
  );
  await page.setContent('<!doctype html><html><body><main><p id="uncovered-mrn">DEMO-9999</p></main></body></html>');
  await expect(maskSensitiveIdentity(page, ['Sentry Token'])).rejects.toThrow(
    'capture-w3: un-tokened patient name/MRN detected',
  );
});
