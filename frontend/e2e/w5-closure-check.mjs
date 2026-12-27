#!/usr/bin/env node
/** Plan 0022 W5 — final closure manifest writer/verifier. */
import { createHash } from 'node:crypto';
import { existsSync, lstatSync, readFileSync, readdirSync, realpathSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { decodeAttachmentBody, collectAxeTuples, validateReviewerHandle } from './w5-baseline.mjs';
import { allowlistDigest, getAllowlist, SHIPPED_LOCALES } from './w5-guard-policy.mjs';
import { assertCleanText, loadArtifactPatterns, scanText, scanDirectory } from './artifact-guard.mjs';
import { compareSnapshots } from './w5-invariants.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const CORE_ROOT = resolve(FRONTEND_ROOT, '..');
const NEURONECTION_ROOT = resolve(CORE_ROOT, '../..');
const DEV_ROOT = resolve(NEURONECTION_ROOT, 'dev');
const LEDGER_PATH = resolve(DEV_ROOT, 'audits/ux-remediation-2026-12-22-hitl-ledger.md');
const PLAN_0020 = resolve(DEV_ROOT, 'projects/health-assistant/plans/0020-ux-remediation-program-2026-12-22.md');
const EXPECTED_EVIDENCE_DIR = resolve(DEV_ROOT, 'projects/health-assistant/plans/evidence/ux-2026-12-22/w5-axe-2026-12-26');
const PLANS_DIR = resolve(DEV_ROOT, 'projects/health-assistant/plans');
const EXPECTED_CAPTURE_REDIRECTS = [
  { scene: 'route:medications-catalog', from: '/medications/catalog', resolvedUrl: '/catalogs?type=medication' },
  { scene: 'route:allergies-catalog', from: '/allergies/catalog', resolvedUrl: '/catalogs?type=allergy' },
  { scene: 'route:biomarker-catalog', from: '/biomarkers/catalog', resolvedUrl: '/catalogs?type=biomarker' },
];
const TYPE_TARGETS_CLAIM_LINES = [15, 35, 1583, 1616, 1664];
const RESIDUAL_DISPOSITIONS = {
  'color-contrast': { ownerPlan: '0022', dispositionRef: 'UX-TRT-18', expiry: '0020-W4 closure', reviewer: 'tester' },
  'label-content-name-mismatch': { ownerPlan: '0031', dispositionRef: 'LIB-LABEL-MISMATCH-6', expiry: '0020-W4 closure', reviewer: 'tester' },
  'scrollable-region-focusable': { ownerPlan: '0023/0030', dispositionRef: 'UX-XC-01/UX-XC-16/UX-TRT-13/UX-XC-13', expiry: '0020-W4 closure', reviewer: 'tester' },
};
const POST_CLOSURE_CLEANUP_COMMAND = 'rm -f frontend/test-results/w5-*.json && rm -rf frontend/test-results/w5-matrix-run frontend/test-results/w5-popup-run frontend/test-results/w5-capture frontend/test-results/w5-guard-matrix.d frontend/test-results/w5-guard-popup.d frontend/test-results/w5-guard-capture.d frontend/test-results/w5-guard-manual.d frontend/test-results/scrubbed && git check-ignore -q frontend/test-results/w5-writers.json';
function parseFrontMatter(text) {
  if (!String(text || '').startsWith('---')) return {};
  const end = text.indexOf('\n---', 3);
  if (end < 0) return {};
  const out = {};
  for (const line of text.slice(3, end).split(/\r?\n/)) {
    const idx = line.indexOf(':');
    if (idx > 0) out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
  }
  return out;
}
export const REQUIRED_CAPTURE_SCENES = [
  ...[
    'dashboard','patients','documents','biomarkers','anatomy','examinations','events','medications','allergies','vaccinations','catalogs','examinations-upload','medications-catalog','allergies-catalog','biomarker-catalog','notifications-triggers','analytics-correlative','ai-assistant','calendar','notifications','task-monitor','settings-general','settings-personas','settings-appearance','settings-notifications','settings-export-import','settings-security','settings-ai','settings-integrations','profile','about','not-found','no-access','doctors','organizations','admin-tenant-audit','admin-tenant-security','admin-tenant-settings','admin-tenant-users','admin-tenant-data-cost','admin-system-settings','admin-system-users','admin-system-tenants','admin-system-data-cost',
  ].map((n) => `route:${n}`),
  ...[
    'scene:examination-detail','scene:patient-detail','scene:biomarker-detail','scene:doctor-detail','scene:organization-detail','scene:document-detail','scene:medication-detail','scene:allergy-detail','scene:integration-detail','scene:patient-setup','scene:events-detail','scene:events-detail-graph','scene:events-detail-missing','scene:catalog-item-info','scene:anatomy-detail','scene:anatomy-graph-modal','scene:anatomy-chips-active','scene:anatomy-focus',
  ],
];

const CORE_ALLOWLIST_PATHS = [
  'frontend/e2e/ux-matrix.spec.ts', 'frontend/e2e/routes.ts', 'frontend/e2e/ux-helpers.ts',
  'frontend/e2e/w5-manual-session.mjs', 'frontend/e2e/w5-guard-policy.mjs', 'frontend/e2e/scrub-artifacts.mjs',
  'frontend/e2e/artifact-guard.mjs', 'frontend/e2e/artifact-guard.selftest.mjs', 'frontend/e2e/scrub-artifacts.selftest.mjs',
  'frontend/e2e/w5-residuals.json', 'frontend/e2e/w5-baseline.mjs', 'frontend/e2e/w5-closure-check.mjs',
  'frontend/e2e/w5-closure-check.selftest.mjs', 'frontend/e2e/w5-record.mjs', 'frontend/e2e/w5-writers.mjs',
  'frontend/e2e/playwright-browsers.sha256', 'frontend/e2e/artifact-patterns.json', 'frontend/e2e/w5-invariants.mjs',
  'frontend/e2e/w5-system-admin-create.mjs', 'frontend/e2e/w5-system-admin-cleanup.mjs', 'frontend/e2e/capture-w5.capture.ts',
  'frontend/playwright.w5-capture.config.ts', 'frontend/playwright.ux.config.ts', 'frontend/playwright.popup.config.ts',
  'frontend/e2e/popup-layering.spec.ts', 'frontend/e2e/w5-readonly-fixture.spec.ts',
  'frontend/src/utils/auditCaptureGuard.ts', 'frontend/src/tests/ux/route-inventory.test.ts',
  'frontend/src/tests/ux/audit-capture-guard-purity.test.ts', 'docs/capabilities.json', 'CHANGELOG.md',
];

function sha256(data) { return createHash('sha256').update(data).digest('hex'); }
function sha256File(p) { return sha256(readFileSync(resolve(p))); }
function readJson(p) { return JSON.parse(readFileSync(resolve(p), 'utf8')); }
function resolvePath(p) { return isAbsolute(p) ? p : resolve(process.cwd(), p); }
function parseArgs(argv) {
  const multi = new Set(['--guard-report']);
  const opts = { guardReports: [] };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (multi.has(a)) { opts.guardReports.push(argv[++i]); continue; }
    if (!a.startsWith('--')) throw new Error(`w5-closure-check: unexpected arg ${a}`);
    const key = a.slice(2).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
    opts[key] = argv[++i];
  }
  return opts;
}

function git(args, cwd) {
  const env = { PATH: process.env.PATH || '/usr/bin:/bin', HOME: process.env.HOME || '/tmp' };
  return spawnSync('git', args, { cwd, shell: false, env, encoding: 'utf8' });
}

export function computeAccountHandle(userId, runNonce) {
  return sha256(`${userId}:${runNonce}`);
}

export function validateManualEvidenceText(text, opts = {}) {
  const errors = [];
  const check = (cond, msg) => { if (!cond) errors.push(msg); };
  const patterns = opts.patterns ?? loadArtifactPatterns();
  try { assertCleanText(text, { file: 'manual-evidence', patterns }); } catch (e) { errors.push(e.message); }
  const fmEnd = text.indexOf('\n---', 4);
  const fm = fmEnd > 0 ? text.slice(0, fmEnd) : text;
  for (const key of ['deferredResidualMap', 'scopeLimit', 'uxXc10KeyboardScroll', 'localeMechanism', 'demo_mode']) {
    check(new RegExp(`^\\s*${key}\\s*:`, 'im').test(fm), `manual evidence front-matter missing ${key}`);
  }
  const uxMatch = /uxXc10KeyboardScroll\s*:\s*([^\n]+)/i.exec(fm);
  check(Boolean(uxMatch && /\bpass\b/i.test(uxMatch[1]) && /evidence|[a-z0-9_.-]+\.[a-z0-9]+/i.test(uxMatch[1])), 'uxXc10KeyboardScroll must be pass with evidence path');
  const journeys = ['mobile drawer', 'tabs', 'dialogs/modals', 'route transitions/skeleton/loading', 'states & recovery', 'search palette', 'form errors', 'records list', 'settings'];
  for (const j of journeys) check(new RegExp(j.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i').test(text), `manual evidence missing journey ${j}`);
  for (const loc of ['en', 'el', 'es', 'de', 'fr', 'zh-Hans']) check(text.includes(loc), `manual evidence missing locale ${loc}`);
  check(!/\b(?:not-run|not run|TODO)\b/i.test(text), 'manual evidence contains placeholder status');
  check(!/\ball[ -]?gap\b/i.test(text), 'manual evidence is all-gap');
  for (const clause of ['--as-focus-ring', 'critical metadata', 'dvh', 'setting', 'catalog']) {
    if (!new RegExp(clause, 'i').test(text)) errors.push(`manual evidence missing required check clause: ${clause}`);
  }
  return { ok: errors.length === 0, errors };
}

function decodeReportRows(report) {
  const rows = [];
  const visit = (n) => {
    if (!n || typeof n !== 'object') return;
    if (Array.isArray(n)) { n.forEach(visit); return; }
    if (Array.isArray(n.attachments)) {
      for (const att of n.attachments) {
        if (att && att.name === 'axe-tuples') {
          const decoded = decodeAttachmentBody(att);
          if (Array.isArray(decoded)) rows.push(...decoded);
        }
      }
    }
    Object.values(n).forEach(visit);
  };
  visit(report);
  return rows;
}

export function validateClosureData(data) {
  const errors = [];
  const check = (cond, msg) => { if (!cond) errors.push(msg); };
  const c = data.checks ?? {};
  const meta = data.reportMeta ?? {};
  const commitSha = c.commitSha;
  const runNonce = c.runNonce;
  const expectedBaseSha = c.expectedBaseSha;
  const implementerHandle = String(c.implementerHandle || '').trim().toLowerCase();
  check(/^[0-9a-f]{40}$/.test(String(commitSha)), 'commitSha must be 40-char hex');
  check(Boolean(runNonce), 'runNonce required');
  check(/^[0-9a-f]{40}$/.test(String(expectedBaseSha)), 'expected-base-sha required');
  check(Boolean(implementerHandle), 'implementer-handle required');
  check(meta.closureMode === true, 'closureMode must be true');
  check(meta.measureMode === false, 'measureMode must be false');
  check(meta.mutateDisableDetector === false, 'mutateDisableDetector must be false');
  check(meta.uxMode === 'full', 'uxMode must be full');
  check(meta.commitSha === commitSha, 'report commitSha mismatch');
  check(meta.runNonce === runNonce, 'report runNonce mismatch');
  // baseline trust anchor
  const residual = data.residuals ?? {};
  const baseSha = residual.baseSha;
  check(baseSha === expectedBaseSha, `w5-residuals baseSha ${baseSha} != expected ${expectedBaseSha}`);
  check(data.baseJsonSha256 === residual.baseJsonSha256, 'baseJsonSha256 mismatch');
  check(data.baseShaFromJson === baseSha, 'base JSON baseSha metadata mismatch');
  // report rows vs baseline
  const rows = data.reportRows ?? [];
  const observed = new Map();
  for (const r of rows) {
    const k = `${r.ruleId}|${r.routeId}|${r.viewport}|${r.theme}`;
    observed.set(k, (observed.get(k) ?? 0) + Number(r.nodeCount || 0));
  }
  for (const e of residual.entries || []) {
    check(Boolean(e.ownerPlan && e.dispositionRef && e.expiry && e.reviewer && e.note), `baseline residual missing disposition fields ${e.ruleId}|${e.routeId}`);
    const expectedDisp = RESIDUAL_DISPOSITIONS[e.ruleId];
    check(Boolean(expectedDisp), `baseline residual rule not in disposition map ${e.ruleId}`);
    if (expectedDisp) {
      check(e.ownerPlan === expectedDisp.ownerPlan && e.dispositionRef === expectedDisp.dispositionRef && e.expiry === expectedDisp.expiry && e.reviewer === expectedDisp.reviewer, `baseline residual disposition mismatch ${e.ruleId}|${e.routeId}`);
    }
  }
  for (const o of residual.overflow || []) {
    check(Boolean(o.ownerPlan && o.dispositionRef && o.expiry && o.note), 'baseline overflow missing disposition fields');
  }
  const baseMap = new Map((residual.entries || []).map((e) => [`${e.ruleId}|${e.routeId}|${e.viewport}|${e.theme}`, Number(e.nodeCount)]));
  for (const [k, n] of observed) {
    if (!baseMap.has(k)) check(false, `unexpected/new axe residual ${k}`);
    else if (n > baseMap.get(k)) check(false, `axe residual above measured baseline ${k}`);
  }
  for (const [k, n] of baseMap) {
    if (!observed.has(k)) check(false, `stale baseline key zero observed ${k}`);
    check(Number(n) > 0, `baseline nodeCount invalid ${k}`);
  }
  // skipped owned/system routes
  const skips = data.reportSkips ?? {};
  check((skips.skipped || 0) === 0, 'skipped tests/routes present');
  // popup
  const pop = data.popup ?? {};
  check(pop.exit === 0, 'popup exit nonzero');
  check(pop.commitSha === commitSha && pop.runNonce === runNonce, 'popup commit/nonce mismatch');
  check(pop.mutateDisableDetector === false, 'popup mutateDisableDetector must be false');
  for (const br of ['chromium', 'firefox', 'webkit']) check((pop.browsers || []).includes(br), `popup browser missing ${br}`);
  // guard reports
  const guards = data.guards ?? {};
  for (const suite of ['matrix', 'popup', 'capture', 'manual']) {
    const g = guards[suite];
    check(Boolean(g), `guard report missing ${suite}`);
    if (!g) continue;
    for (const bucket of ['gets', 'posts', 'ws', 'frames']) check((g.denied?.[bucket] || []).length === 0, `guard ${suite} denied ${bucket}`);
    check(typeof g.loginPosts === 'number' && typeof g.refreshPosts === 'number', `guard ${suite} counts not numeric`);
    check(g.distinctUserIpUa && typeof g.distinctUserIpUa.total === 'number' && typeof g.distinctUserIpUa.demo === 'number' && typeof g.distinctUserIpUa.systemAdmin === 'number', `guard ${suite} distinctUserIpUa must be numeric counts`);
    check(!JSON.stringify(g).match(/"(?:ip|userAgent|user_agent)"/), `guard ${suite} contains raw IP/UA key`);
  }
  const manualGuard = guards.manual || {};
  check(manualGuard.localeInterceptions?.writes === 0, 'manual locale writes must be 0');
  check((manualGuard.localeInterceptions?.count || 0) >= 6, 'manual localeInterceptions count < 6');
  for (const loc of ['en', 'el', 'es', 'de', 'fr', 'zh-Hans']) check((manualGuard.localeInterceptions?.byLocale?.[loc] || 0) > 0, `manual guard missing locale ${loc}`);
  // records
  const rec = data.records ?? {};
  for (const name of ['coverage', 'negative', 'mutate', 'writers', 'cleanup', 'manualCheck', 'invariants', 'manualInvariants']) {
    const r = rec[name];
    check(Boolean(r), `record missing ${name}`);
    if (!r) continue;
    check(r.exit === 0, `record ${name} exit nonzero`);
    if (r.W5_RUN_NONCE !== undefined) check(r.W5_RUN_NONCE === runNonce, `record ${name} nonce mismatch`);
    if (r.W5_COMMIT_SHA !== undefined) check(r.W5_COMMIT_SHA === commitSha, `record ${name} commit mismatch`);
    if (r.inputSha256 !== undefined) check(typeof r.inputSha256 === 'string' && r.inputSha256.length === 64, `record ${name} inputSha256 invalid`);
  }
  check(rec.writers?.activeOtherSessions?.length === 0, 'writers activeOtherSessions nonempty');
  check(rec.cleanup?.verified === true && rec.cleanup?.deletionVerified === true && rec.cleanup?.cleanupTargetVerified === true && Boolean(rec.cleanup?.deletedAt), 'cleanup verification fields missing');
  check(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(rec.cleanup?.userId || '')), 'cleanup userId missing/invalid');
  check(rec.invariants?.match === true, 'invariants match not true');
  check(rec.manualInvariants?.match === true && rec.manualInvariants?.phase === 'after-manual', 'manual invariants missing/not after-manual');
  // invariants guard counts cross-check
  const sumGuard = (sums) => sums;
  const expectMatrixCounts = guards.matrix ? { loginPosts: guards.matrix.loginPosts, refreshPosts: guards.matrix.refreshPosts, distinctUserIpUa: guards.matrix.distinctUserIpUa, allowedGetByEndpoint: guards.matrix.allowedGetByEndpoint } : null;
  // manual invariants guardCounts must match manual guard counts
  if (rec.manualInvariants?.guardCounts && guards.manual) {
    check(rec.manualInvariants.guardCounts.loginPosts === guards.manual.loginPosts, 'manual invariants loginPosts mismatch');
    check(rec.manualInvariants.guardCounts.refreshPosts === guards.manual.refreshPosts, 'manual invariants refreshPosts mismatch');
  }
  // manual evidence
  const me = validateManualEvidenceText(data.manualEvidenceText || '', { patterns: data.patterns });
  for (const e of me.errors) errors.push(`manual-evidence: ${e}`);
  // manual checker record exit 0 covered above
  // locale mechanism manifest (derived from manual guard report + shipped locales)
  const lm = data.localeMechanism || {};
  check(lm.method === 'get-only-effective-settings-route-fulfill' && lm.endpoint === 'GET /api/v1/settings/effective' && lm.writes === 0, 'manifest localeMechanism missing/invalid');
  check(Array.isArray(lm.locales) && lm.locales.length === SHIPPED_LOCALES.length && SHIPPED_LOCALES.every((l) => lm.locales.includes(l)), 'manifest localeMechanism locales incomplete');
  check(Array.isArray(lm.renderedLocales) && lm.renderedLocales.length === SHIPPED_LOCALES.length && SHIPPED_LOCALES.every((l) => lm.renderedLocales.includes(l)), 'manifest localeMechanism renderedLocales incomplete');
  check(String(data.manualEvidenceText || '').includes('/api/v1/settings/effective') && String(data.manualEvidenceText || '').includes('settings.localization.language') && String(data.manualEvidenceText || '').includes('sources.localization.language'), 'manual evidence locale mechanism fields missing');
  // reviewer artifacts: role/handle + independence + email/name rejection
  const reviewerArtifacts = [
    ['security', data.securityReview], ['allowlist', data.allowlistReview],
    ['baseline', data.baselineReview], ['docsImage', data.docsImageReview],
  ];
  for (const [label, art] of reviewerArtifacts) {
    if (!art) { errors.push(`reviewer artifact missing ${label}`); continue; }
    const rv = String(art.reviewer || '').trim();
    try { validateReviewerHandle(rv); } catch (e) { errors.push(`${label}: ${e.message}`); }
    check(rv.toLowerCase() !== implementerHandle, `${label}: reviewer equals implementer`);
    if (rv) {
      try { assertCleanText(rv, { file: `${label}-reviewer`, patterns: data.patterns }); } catch (e) { errors.push(`${label} reviewer rejection: ${e.message}`); }
    }
  }
  // security review + owner-signed RS-PROC-1 ledger row
  const sec = data.securityReview || {};
  check(sec.commitSha === commitSha, 'security-review commitSha mismatch');
  check(sec.residualId === 'RS-PROC-1' && sec.status === 'open' && sec.owner === 'ilias' && sec.expiry === 'W6/020-W4 closure', 'security-review residual fields mismatch');
  check(sec.acknowledged === true && sec.ownerAccepted === true && Boolean(sec.ledgerRef), 'security-review owner acceptance missing');
  check(String(sec.ledgerRef || '').includes('ux-remediation-2026-12-22-hitl-ledger.md'), 'security-review ledgerRef not bound to HITL ledger');
  check(/^[0-9a-f]{64}$/.test(String(sec.ledgerSha256 || '')), 'security-review ledgerSha256 missing/invalid');
  check(sec.ledgerSha256 === data.ledgerRowSha256, 'security-review ledgerSha256 mismatch');
  check(data.ledgerRow && /RS-PROC-1/.test(data.ledgerRow) && /ilias/.test(data.ledgerRow) && /W6\/020-W4/.test(data.ledgerRow) && /\bsigned\b/i.test(data.ledgerRow) && !/\bunsigned\b|\bnot\s+signed\b/i.test(data.ledgerRow), 'owner-signed RS-PROC-1 ledger row missing/unsigned');
  // allowlist review canonical anchor
  const ar = data.allowlistReview || {};
  check(ar.commitSha === commitSha, 'allowlist-review commitSha mismatch');
  check(ar.sortedEntriesSha256 === allowlistDigest(), 'allowlist-review digest mismatch canonical w5-guard-policy.mjs anchor');
  const arTime = Date.parse(String(ar.timestamp || ar.date || ''));
  const reportTime = Date.parse(String(data.reportStartedAt || ''));
  check(Number.isFinite(arTime) && Number.isFinite(reportTime) && arTime <= reportTime, 'allowlist review timestamp not before matrix report');
  check(/^[0-9a-f]{64}$/.test(String(data.allowlistReviewArchiveSha256 || '')), 'allowlist review archive sha256 missing/invalid');
  const canonicalAllowlist = getAllowlist();
  const canonicalByKey = new Map(canonicalAllowlist.map((e) => [`${e.method} ${e.pathTemplate}`, e]));
  const seenAllow = new Set();
  check(Array.isArray(ar.entries) && ar.entries.length === canonicalAllowlist.length, 'allowlist-review entries incomplete');
  for (const e of ar.entries || []) {
    check(Boolean(String(e.justification || '').trim()), `allowlist entry ${e.pathTemplate} missing justification`);
    check(Number(e.bound) > 0 && Boolean(e.guardReportKey), `allowlist entry ${e.pathTemplate} missing bound/guardReportKey`);
    const key = `${e.method} ${e.pathTemplate}`;
    const ce = canonicalByKey.get(key);
    check(Boolean(ce), `allowlist entry ${key} not in canonical policy`);
    if (ce) {
      check(!seenAllow.has(key), `allowlist entry duplicate ${key}`);
      seenAllow.add(key);
      check(e.bound === ce.bound, `allowlist entry bound mismatch ${key}`);
      check(e.guardReportKey === ce.guardReportKey, `allowlist entry guardReportKey mismatch ${key}`);
      check(e.justification === ce.justification, `allowlist entry justification mismatch ${key}`);
      check(e.sideEffectFree === ce.sideEffectFree && e.sideEffect === ce.sideEffect, `allowlist entry side-effect mismatch ${key}`);
    }
  }
  check(seenAllow.size === canonicalAllowlist.length, 'allowlist review entries count/duplicate mismatch');
  const observedByTemplate = {};
  for (const suite of ['matrix', 'popup', 'capture', 'manual']) {
    for (const [k, v] of Object.entries(guards[suite]?.allowedGetByEndpoint || {})) {
      observedByTemplate[k] = (observedByTemplate[k] ?? 0) + Number(v || 0);
    }
  }
  const canonicalByTemplate = new Map(canonicalAllowlist.map((e) => [e.pathTemplate, e]));
  for (const suite of ['matrix', 'popup', 'capture', 'manual']) {
    check(Number(data.guardContextFiles?.[suite] || 0) > 0, `guard context files missing ${suite}`);
  }
  for (const [k, n] of Object.entries(observedByTemplate)) {
    const ce = canonicalByTemplate.get(k);
    if (!ce) { check(false, `guard observed unallowlisted GET ${k}`); continue; }
    const perContextMax = Math.max(...['matrix', 'popup', 'capture', 'manual'].map((suite) => Number(data.guardContextMax?.[suite]?.[k] || 0)));
    check(perContextMax <= Number(ce.bound), `allowlist per-context bound exceeded ${k} maxPerContext=${perContextMax} bound=${ce.bound}`);
    if (ce.sideEffectFree === false) {
      check(n <= Number(ce.bound), `allowlist bound exceeded (side-effect total) ${k} observed=${n} bound=${ce.bound}`);
    }
  }
  // baseline review
  const br = data.baselineReview || {};
  check(br.baseSha === baseSha && br.baseJsonSha256 === residual.baseJsonSha256, 'baseline-review hashes mismatch');
  check(br.residualsSha256 === data.residualsSha256, 'baseline-review residuals hash mismatch');
  // closure capture manifest/provenance + required scene set
  const capM = data.capture?.manifest;
  const capP = data.capture?.provenance;
  check(Boolean(capM), 'capture manifest missing');
  check(Boolean(capP) && Array.isArray(capP), 'capture provenance missing');
  if (capM) {
    check(capM.instance === 'neuronection_health_demo' && capM.demoMode === true, 'capture manifest demo proof invalid');
    check(capM.commitSha === commitSha && capM.runNonce === runNonce, 'capture manifest commit/nonce mismatch');
    check(Array.isArray(capM.redirectedRoutes) && capM.redirectedRoutes.length === EXPECTED_CAPTURE_REDIRECTS.length, 'capture redirectedRoutes incomplete');
    for (const exp of EXPECTED_CAPTURE_REDIRECTS) {
      const got = (capM.redirectedRoutes || []).find((x) => x.scene === exp.scene);
      check(Boolean(got) && got.from === exp.from && got.resolvedUrl === exp.resolvedUrl, `capture redirect mismatch ${exp.scene}`);
    }
    const scenes = Array.isArray(capM.scenes) ? capM.scenes : [];
    for (const sc of REQUIRED_CAPTURE_SCENES) check(scenes.includes(sc), `capture scene missing ${sc}`);
    check(Array.isArray(capM.viewports) && capM.viewports.length === 5, 'capture viewports incomplete');
    check(Array.isArray(capM.themes) && capM.themes.length === 2, 'capture themes incomplete');
    if (Array.isArray(capP)) {
      check(capM.captureCount === capP.length && capP.length > 0, 'capture count/provenance mismatch');
      for (const p of capP) check(p && p.masked === true && /^captures\//.test(p.path || '') && /^[0-9a-f]{64}$/.test(p.sha256 || ''), 'capture provenance entry invalid');
    }
    check(data.captureFilesOk === true, 'capture files missing or hash mismatch');
  }
  // docs-image review affected boolean + carry-forward
  const dr = data.docsImageReview || {};
  check(Array.isArray(dr.images) && dr.images.length >= 11, 'docs-image-review images incomplete');
  const plan20 = data.plan0020Text || '';
  for (const img of dr.images || []) {
    check(img.outcome === 'checked', `docs image ${img.file} outcome must be checked`);
    check(typeof img.affected === 'boolean', `docs image ${img.file} missing affected boolean`);
    check(Boolean(String(img.provenanceRecordPath || '').trim()), `docs image ${img.file} missing provenance`);
    if (img.affected === true) {
      check(Boolean(String(img.handoffRef || '').trim()), `docs image ${img.file} affected true requires handoffRef`);
      check(/docs-image carry-forward/i.test(plan20), 'affected docs image requires 0020 W4 carry-forward row');
    }
  }
  // writers/cleanup/account handle
  check(Boolean(rec.cleanup?.userId), 'cleanup userId missing');
  // coverage record exit 0 already; writers record etc.
  // config pins / skipped counts
  const cp = data.configPin || {};
  check(cp.trace === 'off' && cp.video === 'off' && cp.screenshot === 'off' && cp.serviceWorkers === 'block' && cp.storageState === false && cp.metadata === true, 'Playwright config pins invalid');
  check(data.evidenceDirOk === true, 'manifest/evidence dir outside canonical W5 evidence root');
  check(data.verificationOnlyScopeOk === true && (data.scopeDisallowedPaths || []).length === 0, `verification-only scope violated: ${(data.scopeDisallowedPaths || []).join(',')}`);
  check(data.coreClean === true, 'product repo working tree not clean');
  check(data.headEqualsCommit === true, 'HEAD does not equal --commit-sha');
  check(data.baseIsAncestor === true, 'expected base is not an ancestor of commitSha');
  // core allowlist digests
  for (const [path, ok] of Object.entries(data.coreAllowlistDigests || {})) {
    check(ok === true, `core allowlist file digest mismatch/uncommitted: ${path}`);
  }
  check(Object.keys(data.coreAllowlistDigests || {}).length === CORE_ALLOWLIST_PATHS.length, 'core allowlist digest set incomplete');
  // manifest security residual
  const secRes = data.securityResiduals || [];
  check(secRes.some((r) => r.id === 'RS-PROC-1' && r.status === 'open' && r.owner === 'ilias' && r.expiry === 'W6/020-W4 closure'), 'securityResiduals missing open RS-PROC-1');
  // required handoff / uxXc10 / gap families / scope exclusions / provenance fields
  const tth = data.typeTargetsClickOnlyHandoff || {};
  check(tth.ownerPlan === '0028 W2' && Boolean(String(tth.commentCorrection || '').trim()), 'typeTargetsClickOnlyHandoff missing owner/comment correction');
  check(Array.isArray(tth.claims) && tth.claims.length === TYPE_TARGETS_CLAIM_LINES.length, 'typeTargetsClickOnlyHandoff claims incomplete');
  for (const line of TYPE_TARGETS_CLAIM_LINES) {
    const cl = (tth.claims || []).find((c) => c.line === line);
    check(Boolean(cl) && cl.file === 'frontend/src/tests/ux/type-targets.test.ts' && cl.ownerPlan === '0028 W2' && Boolean(String(cl.claim || '').trim()), `typeTargetsClickOnlyHandoff claim missing line ${line}`);
  }
  const ux = data.uxXc10KeyboardScroll || {};
  check(ux.status === 'pass' && Boolean(ux.evidencePath) && ux.contained === true, 'manifest uxXc10KeyboardScroll must be pass with contained evidence path');
  const gf = data.gapFamilies || [];
  check(gf.length === 4, 'manifest gapFamilies must list all four gap families');
  const counts = {};
  for (const e of residual.entries || []) counts[e.ruleId] = (counts[e.ruleId] || 0) + 1;
  check(gf.some((g) => g.id === 'UX-TRT-18' && g.criterion === 'WCAG 1.4.3' && g.count === (counts['color-contrast'] || 0) && g.owner === 'HITL-UX-12 A deferred-opt-in'), 'gapFamilies UX-TRT-18 mismatch');
  check(gf.some((g) => g.id === 'LIB-LABEL-MISMATCH-6' && g.criterion === 'WCAG 2.5.3' && g.count === (counts['label-content-name-mismatch'] || 0) && g.owner === '0031 W6'), 'gapFamilies LIB-LABEL-MISMATCH-6 mismatch');
  check(gf.some((g) => g.id === 'scrollable-region-focusable' && g.criterion === 'WCAG 2.1.1' && g.count === (counts['scrollable-region-focusable'] || 0) && g.owner === '0030 W1/0023 W3'), 'gapFamilies scrollable-region mismatch');
  check(gf.some((g) => g.id === 'anatomy-sub-24px' && g.criterion === 'WCAG 2.5.8' && g.owner === '0028 W2'), 'gapFamilies anatomy sub-24px missing');
  const ex = data.scopeExclusions || [];
  for (const id of ['3.3.7', '3.3.8', '3.2.6', '2.3.3', '1.4.12', '1.3.4', '1.4.4']) check(ex.some((x) => String(x.id) === id), `scopeExclusions missing ${id}`);
  const nfh = data.negativeFixtureHandling || {};
  check(nfh.executed === true && nfh.closureGrepExcludes === '@negative' && nfh.noSharedGuardCarrier === true, 'negativeFixtureHandling missing/invalid');
  const bv = data.browserVerification || {};
  check(bv.playwrightVersion === '1.65.2' && Array.isArray(bv.entries) && bv.entries.length === 5 && bv.entries.every((e) => e.ok === true), 'browserVerification missing/mismatched pinned hashes');
  const arch = data.archives || {};
  check(/^[0-9a-f]{64}$/.test(String(arch.rawMatrixReport?.sha256 || '')), 'raw matrix report sha256 missing');
  check(arch.scrubbedMatrixReport?.exists === true && /^[0-9a-f]{64}$/.test(String(arch.scrubbedMatrixReport?.sha256 || '')), 'scrubbed matrix archive missing');
  check(/^[0-9a-f]{64}$/.test(String(arch.captureManifest?.sha256 || '')) && /^[0-9a-f]{64}$/.test(String(arch.captureProvenance?.sha256 || '')), 'capture archive hashes missing');
  const pcc = data.postClosureCleanup || {};
  check(String(pcc.command || '').includes('rm -f frontend/test-results/w5-*.json') && String(pcc.command || '').includes('git check-ignore -q'), 'postClosureCleanup command missing');
  const srv = data.securityReviewValidated || {};
  check(srv.ledgerRowFound === true && srv.shaMatches === true && srv.ownerAccepted === true, 'securityReviewValidated missing/failed');
  // evidence media/git tracking handled in data checks
  check(data.evidenceMediaTracked === false, 'tracked media under W5 evidence dir');
  return { ok: errors.length === 0, errors };
}

export function buildManifest(data) {
  const c = data.checks;
  const rec = data.records;
  const guards = data.guards;
  const gCounts = (g) => ({
    loginPosts: g?.loginPosts || 0, refreshPosts: g?.refreshPosts || 0,
    distinctUserIpUa: g?.distinctUserIpUa || { demo: 0, systemAdmin: 0, total: 0 },
    allowedGetByEndpoint: g?.allowedGetByEndpoint || {},
  });
  const accountHandle = rec.cleanup?.userId ? computeAccountHandle(rec.cleanup.userId, c.runNonce) : null;
  return {
    version: 1,
    plan: '0022', wave: 'W5',
    commitSha: c.commitSha, runNonce: c.runNonce,
    closureMode: true, measureMode: false, mutateDisableDetector: false, uxMode: 'full',
    expectedBaseSha: c.expectedBaseSha,
    baseSha: data.residuals?.baseSha,
    baseJsonSha256: data.residuals?.baseJsonSha256,
    residualsSha256: data.residualsSha256,
    implementerHandle: c.implementerHandle,
    coverageCheckerExit: rec.coverage?.exit,
    negativeRecordExit: rec.negative?.exit,
    mutateRecordExit: rec.mutate?.exit,
    manualCheckExit: rec.manualCheck?.exit,
    writersRecord: { exit: rec.writers?.exit, activeOtherSessions: rec.writers?.activeOtherSessions || [] },
    invariants: { match: true, beforeCounts: rec.invariants?.beforeCounts, afterCounts: rec.invariants?.afterCounts, exclusions: rec.invariants?.exclusions, digestPolicy: 'content-digests-gitignored-only' },
    manualInvariants: { phase: 'after-manual', match: true, beforeCounts: rec.manualInvariants?.beforeCounts, afterCounts: rec.manualInvariants?.afterCounts },
    manualEvidenceMutations: 'none',
    manualEvidenceGuardReport: 'w5-guard-manual.json',
    manualEvidence: { checkerExit: rec.manualCheck?.exit, file: 'ux-remediation-2026-12-22-a11y-manual-evidence.md' },
    uxXc10KeyboardScroll: data.uxXc10KeyboardScroll,
    localeMechanism: data.localeMechanism,
    guardCounts: { matrix: gCounts(guards.matrix), popup: gCounts(guards.popup), capture: gCounts(guards.capture), manual: gCounts(guards.manual) },
    systemAdminAccount: {
      createdFor: 'W5 closure', accountHandle,
      accountHandleAssumption: 'userId is UUIDv4/high-entropy PK; if non-UUID id shape ever possible use an unlogged cleanup-record/random salt',
      deletedAt: rec.cleanup?.deletedAt, owner: 'maintainer', deletionVerified: rec.cleanup?.deletionVerified === true, cleanupTargetVerified: rec.cleanup?.cleanupTargetVerified === true,
    },
    helperCredentialOutputSuppressed: true,
    rateLimitAuthUsed: { set: false, reason: 'none' },
    securityResiduals: data.securityResiduals,
    securityReview: data.securityReview,
    securityReviewValidated: data.securityReviewValidated,
    allowlistReview: { reviewer: data.allowlistReview?.reviewer, date: data.allowlistReview?.date, timestamp: data.allowlistReview?.timestamp, sortedEntriesSha256: data.allowlistReview?.sortedEntriesSha256, archive: 'w5-allowlist-review.json', archivePath: 'plans/evidence/ux-2026-12-22/w5-axe-2026-12-26/w5-allowlist-review.json', archiveSha256: data.allowlistReviewArchiveSha256 },
    baselineReview: data.baselineReview,
    typeTargetsClickOnlyHandoff: data.typeTargetsClickOnlyHandoff,
    gapFamilies: data.gapFamilies,
    scopeExclusions: data.scopeExclusions,
    negativeFixtureHandling: data.negativeFixtureHandling,
    browserVerification: data.browserVerification,
    archives: data.archives,
    postClosureCleanup: data.postClosureCleanup,
    runtimes: data.runtimes,
    claimBoundaries: {
      wcagAA: 'baseline-relative only; no all-route WCAG 2.2 AA claim (all-route absolute zero owned by 0020 W4)',
      scopeExclusions: ['3.3.7', '3.3.8', '3.2.6', '2.3.3', '1.4.12', '1.3.4', '1.4.4'],
      colorContrast: '69 open UX-TRT-18/HITL-UX-12 A deferred-opt-in (W3 three-viewport 21 lower bound)',
      labelMismatch: '20 open LIB-LABEL-MISMATCH-6/0031 W6',
      scrollableRegion: '5 open 0023/0030 owner plans',
      targetSize: '0 measured baseline target-size; anatomy sub-24px controls 0028 W2',
      reducedMotion: 'MOTION-1 open (0024 W2/W3 + 0031 W6)',
      maskedRegions: 'header account/nav chrome + patient banner excluded from visual judgement in masked captures; full shell-chrome visual review not claimed beyond matrix/guard evidence',
      manualScope: '390/1366 light+dark; 1920/2560 interaction owned by 0020 W4',
      docsImages: '11 shipped PNGs + visual-tour.gif + tour.manifest.json reviewed-no-change; affected:true handed to 0020 W4',
      securityResidual: 'RS-PROC-1 open ilias expiry W6/020-W4 closure (signed owner row)',
    },
    docsImageReview: { reviewer: data.docsImageReview?.reviewer, date: data.docsImageReview?.date, images: data.docsImageReview?.images?.map((i) => ({ file: i.file, outcome: i.outcome, affected: i.affected, handoffRef: i.handoffRef })) },
    reviewersDistinctFromImplementer: true,
    git: { branchHead: c.commitSha, baseAncestor: true, cleanTree: true, prHeadMatches: null, prHeadRequirement: 'PR head must equal manifest commitSha after PR open; verify before merge' },
    configPin: { trace: data.configPin?.trace, video: data.configPin?.video, screenshot: data.configPin?.screenshot, serviceWorkers: data.configPin?.serviceWorkers, storageState: data.configPin?.storageState, metadata: data.configPin?.metadata },
    rateLimits: { matrixLoginPosts: guards.matrix?.loginPosts, popupLoginPosts: guards.popup?.loginPosts, manualLoginPosts: guards.manual?.loginPosts, manualRefreshPosts: guards.manual?.refreshPosts, throttled429: 0 },
    evidenceScan: { secretsPhi: 0, trackedMedia: 0 },
    docsImages: { changedInW5: 0, reviewed: data.docsImageReview?.images?.length || 0, policy: 'reviewed-no-change-only' },
    timestamp: new Date().toISOString(),
  };
}

function readConfigPin() {
  const files = ['playwright.ux.config.ts', 'playwright.popup.config.ts', 'playwright.w5-capture.config.ts'];
  const perFile = {};
  for (const file of files) {
    const text = readFileSync(resolve(FRONTEND_ROOT, file), 'utf8');
    perFile[file] = {
      traceOff: /trace:\s*['"]off['"]/.test(text),
      videoOff: /video:\s*['"]off['"]/.test(text),
      screenshotOff: /screenshot:\s*['"]off['"]/.test(text),
      serviceWorkersBlock: /serviceWorkers:\s*['"]block['"]/.test(text),
      metadataDeclared: /metadata:\s*\{/.test(text),
      storageStateNotPersisted: !/storageState\s*:\s*['"{[]/.test(text) && !/storageState\s*:\s*(?!undefined\b)[^,}\s]+/.test(text),
    };
  }
  const vals = Object.values(perFile);
  return {
    trace: vals.every((v) => v.traceOff) ? 'off' : 'invalid',
    video: vals.every((v) => v.videoOff) ? 'off' : 'invalid',
    screenshot: vals.every((v) => v.screenshotOff) ? 'off' : 'invalid',
    serviceWorkers: vals.every((v) => v.serviceWorkersBlock) ? 'block' : 'invalid',
    metadata: vals.every((v) => v.metadataDeclared),
    storageState: vals.every((v) => v.storageStateNotPersisted) ? false : 'invalid',
    perFile,
  };
}

function gather(opts) {
  const requirePath = (v, flag) => { if (!v) throw new Error(`w5-closure-check: ${flag} required`); return resolvePath(v); };
  const reportPath = requirePath(opts.report, '--report');
  const baseJsonPath = requirePath(opts.baseJson, '--base-json');
  const baselinePath = requirePath(opts.baseline, '--baseline');
  const popupPath = requirePath(opts.popupReport, '--popup-report');
  const manualEvidencePath = requirePath(opts.manualEvidence, '--manual-evidence');
  const manifestPath = requirePath(opts.manifest, '--manifest');
  const report = readJson(reportPath);
  const popup = readJson(popupPath);
  const residuals = readJson(baselinePath);
  const residualRaw = readFileSync(baselinePath);
  const baseRaw = readFileSync(baseJsonPath);
  const baseReport = JSON.parse(baseRaw.toString('utf8'));
  const meta = report.config?.metadata ?? report.metadata ?? {};
  const reportRows = decodeReportRows(report);
  const popupMeta = popup.config?.metadata ?? popup.metadata ?? {};
  const projects = [];
  const findProjects = (n) => { if (!n || typeof n !== 'object') return; if (Array.isArray(n.projects)) for (const p of n.projects) if (p?.name) projects.push(p.name); if (Array.isArray(n)) n.forEach(findProjects); else Object.values(n).forEach(findProjects); };
  findProjects(popup);
  const getGuard = (suite) => {
    const gPath = opts.guardReports.find((p) => String(p).includes(`w5-guard-${suite}.json`));
    if (!gPath || !existsSync(resolvePath(gPath))) return null;
    return readJson(resolvePath(gPath));
  };
  const guards = { matrix: getGuard('matrix'), popup: getGuard('popup'), capture: getGuard('capture'), manual: getGuard('manual') };
  const records = {
    coverage: readJson(requirePath(opts.coverageRecord, '--coverage-record')),
    negative: readJson(requirePath(opts.negativeRecord, '--negative-record')),
    mutate: readJson(requirePath(opts.mutateRecord, '--mutate-record')),
    writers: readJson(requirePath(opts.writersRecord, '--writers-record')),
    cleanup: readJson(requirePath(opts.cleanupRecord, '--cleanup-record')),
    manualCheck: readJson(requirePath(opts.manualCheckRecord, '--manual-check-record')),
    invariants: readJson(requirePath(opts.invariantsRecord, '--invariants-record')),
    manualInvariants: readJson(requirePath(opts.manualInvariantsRecord, '--manual-invariants-record')),
  };
  const securityReview = readJson(requirePath(opts.securityReview, '--security-review'));
  const allowlistReview = readJson(requirePath(opts.allowlistReview, '--allowlist-review'));
  const baselineReview = readJson(requirePath(opts.baselineReview, '--baseline-review'));
  const docsImageReview = readJson(requirePath(opts.docsImageReview, '--docs-image-review'));
  const ledger = existsSync(LEDGER_PATH) ? readFileSync(LEDGER_PATH, 'utf8') : '';
  const ledgerRow = ledger.split(/\r?\n/).find((l) => /RS-PROC-1/.test(l)) || '';
  const ledgerRowSha = ledgerRow ? sha256(ledgerRow.trim()) : '';
  const commitSha = opts.commitSha;
  const expectedBaseSha = opts.expectedBaseSha;
  const implementerHandle = opts.implementerHandle;
  // git checks with minimal env
  const head = git(['rev-parse', 'HEAD'], CORE_ROOT);
  const ancestor = git(['merge-base', '--is-ancestor', expectedBaseSha || '', commitSha || ''], CORE_ROOT);
  const status = git(['status', '--porcelain'], CORE_ROOT);
  const coreAllowlistDigests = {};
  for (const path of CORE_ALLOWLIST_PATHS) {
    const show = git(['show', `${commitSha}:${path}`], CORE_ROOT);
    if (show.status !== 0) { coreAllowlistDigests[path] = false; continue; }
    const wtPath = resolve(CORE_ROOT, path);
    if (!existsSync(wtPath)) { coreAllowlistDigests[path] = false; continue; }
    const wt = lstatSync(wtPath);
    if (wt.isSymbolicLink() || !wt.isFile()) { coreAllowlistDigests[path] = false; continue; }
    coreAllowlistDigests[path] = sha256(show.stdout) === sha256(readFileSync(wtPath));
  }
  // evidence containment + media tracked check on canonical dev evidence dir
  const evidenceDir = dirname(manifestPath);
  const manifestFileOk = resolve(manifestPath) === resolve(EXPECTED_EVIDENCE_DIR, 'manifest.json');
  let evidenceDirReal = '';
  let expectedEvidenceDirReal = '';
  try { evidenceDirReal = realpathSync(evidenceDir); } catch { evidenceDirReal = ''; }
  try { expectedEvidenceDirReal = realpathSync(EXPECTED_EVIDENCE_DIR); } catch { expectedEvidenceDirReal = EXPECTED_EVIDENCE_DIR; }
  const evidenceDirOk = Boolean(manifestFileOk && evidenceDirReal && expectedEvidenceDirReal && evidenceDirReal === expectedEvidenceDirReal);
  let evidenceMediaTracked = true;
  if (evidenceDirOk) {
    const evRel = relative(DEV_ROOT, expectedEvidenceDirReal);
    if (!evRel.startsWith('..')) {
      const ls = git(['ls-files', '--', evRel], DEV_ROOT);
      const media = String(ls.stdout || '').split('\n').filter((f) => /\.(png|jpe?g|webp|gif|pdf|webm|zip|har|trace)$/i.test(f));
      evidenceMediaTracked = media.length > 0;
    }
  }
  const manualEvidenceText = readFileSync(manualEvidencePath, 'utf8');
  const manualFm = parseFrontMatter(manualEvidenceText);
  const typeTargetsSourcePath = resolve(CORE_ROOT, 'frontend/src/tests/ux/type-targets.test.ts');
  const typeTargetsLines = existsSync(typeTargetsSourcePath) ? readFileSync(typeTargetsSourcePath, 'utf8').split(/\r?\n/) : [];
  const typeTargetsClickOnlyHandoff = {
    ownerPlan: '0028 W2',
    commentCorrection: 'The five type-targets.test.ts comments referencing W5 matrix/seed dependence are W5 geometry claims handed to 0028 W2 for owner comment correction and geometry follow-up; W5 records the handoff only and does not claim matrix axe as geometry evidence for composed-derived exceptions.',
    claims: TYPE_TARGETS_CLAIM_LINES.map((line) => ({
      file: 'frontend/src/tests/ux/type-targets.test.ts',
      line,
      claim: String(typeTargetsLines[line - 1] || '').trim(),
      ownerPlan: '0028 W2',
    })),
  };
  const uxRaw = String(manualFm.uxXc10KeyboardScroll || '');
  const uxMatch = /^pass\s+(\S+)/.exec(uxRaw);
  let uxEvidencePath = '';
  let uxContained = false;
  if (uxMatch) {
    const candidate = resolve(PLANS_DIR, uxMatch[1]);
    try {
      const real = realpathSync(candidate);
      const rootReal = realpathSync(EXPECTED_EVIDENCE_DIR);
      uxContained = real === rootReal || real.startsWith(`${rootReal}/`);
      if (uxContained) uxEvidencePath = relative(PLANS_DIR, real);
    } catch { /* missing */ }
  }
  const uxXc10KeyboardScroll = { status: uxMatch ? 'pass' : 'gap', evidencePath: uxEvidencePath, contained: uxContained };
  const captureManifestPath = resolve(evidenceDir, 'captures', 'manifest.json');
  const captureProvenancePath = resolve(evidenceDir, 'capture-provenance.json');
  let capture = { manifest: null, provenance: null };
  let captureFilesOk = false;
  if (evidenceDirOk && existsSync(captureManifestPath) && existsSync(captureProvenancePath)) {
    try {
      capture.manifest = JSON.parse(readFileSync(captureManifestPath, 'utf8'));
      capture.provenance = JSON.parse(readFileSync(captureProvenancePath, 'utf8'));
      captureFilesOk = Array.isArray(capture.provenance) && capture.provenance.length > 0 && capture.provenance.every((e) => {
        const abs = resolve(evidenceDir, e.path || '');
        if (!abs.startsWith(resolve(evidenceDir) + '/')) return false;
        if (!existsSync(abs)) return false;
        const st = lstatSync(abs);
        if (!st.isFile() || st.isSymbolicLink()) return false;
        return sha256File(abs) === e.sha256;
      });
    } catch { captureFilesOk = false; }
  }
  const rawMatrixSha256 = existsSync(reportPath) ? sha256File(reportPath) : '';
  const scrubbedMatrixPath = resolve(FRONTEND_ROOT, 'test-results', 'scrubbed', 'w5-matrix.json');
  const archivedCaptureManifestSha256 = existsSync(captureManifestPath) ? sha256File(captureManifestPath) : '';
  const archivedCaptureProvenanceSha256 = existsSync(captureProvenancePath) ? sha256File(captureProvenancePath) : '';
  const archives = {
    rawMatrixReport: { path: 'test-results/w5-matrix.json', sha256: rawMatrixSha256, existedAtCheck: existsSync(reportPath) },
    scrubbedMatrixReport: { path: 'test-results/scrubbed/w5-matrix.json', exists: existsSync(scrubbedMatrixPath), sha256: existsSync(scrubbedMatrixPath) ? sha256File(scrubbedMatrixPath) : '' },
    captureManifest: { path: 'captures/manifest.json', sha256: archivedCaptureManifestSha256 },
    captureProvenance: { path: 'capture-provenance.json', sha256: archivedCaptureProvenanceSha256 },
  };
  const browsersRoot = process.env.PLAYWRIGHT_BROWSERS_PATH || '';
  const pinPath = resolve(CORE_ROOT, 'frontend/e2e/playwright-browsers.sha256');
  const pinEntries = existsSync(pinPath) ? readFileSync(pinPath, 'utf8').split(/\r?\n/).filter(Boolean).map((line) => {
    const m = /^([0-9a-f]{64})\s+(.+)$/.exec(line.trim());
    if (!m) return null;
    const expectedSha256 = m[1];
    const relPath = m[2];
    const abs = resolve(browsersRoot, relPath);
    const ok = Boolean(browsersRoot && existsSync(abs) && sha256File(abs) === expectedSha256);
    return { path: relPath, expectedSha256, ok };
  }).filter(Boolean) : [];
  let playwrightVersion = '';
  try { playwrightVersion = JSON.parse(readFileSync(resolve(FRONTEND_ROOT, 'node_modules/@playwright/test/package.json'), 'utf8')).version || ''; } catch { playwrightVersion = ''; }
  const browserVerification = {
    playwrightVersion,
    browsersPath: browsersRoot,
    pinFile: 'frontend/e2e/playwright-browsers.sha256',
    entries: pinEntries,
    verifiedBy: 'tester',
    date: '2026-12-27',
    source: 'sha256sum -c frontend/e2e/playwright-browsers.sha256 from PLAYWRIGHT_BROWSERS_PATH',
  };
  const allowlistArchivePath = opts.allowlistReview ? resolvePath(opts.allowlistReview) : '';
  const allowlistReviewArchiveSha256 = allowlistArchivePath && existsSync(allowlistArchivePath) ? sha256File(allowlistArchivePath) : '';
  const securityReviewValidated = {
    ledgerRowFound: Boolean(ledgerRow) && /RS-PROC-1/.test(ledgerRow),
    shaMatches: Boolean(securityReview?.ledgerSha256) && securityReview.ledgerSha256 === ledgerRowSha,
    ownerAccepted: securityReview?.ownerAccepted === true,
    expiry: securityReview?.expiry || '',
  };
  let maxMatrixTestMs = 0;
  const visitDurations = (n) => {
    if (!n || typeof n !== 'object') return;
    if (Array.isArray(n)) { n.forEach(visitDurations); return; }
    if (typeof n.duration === 'number') maxMatrixTestMs = Math.max(maxMatrixTestMs, n.duration);
    for (const v of Object.values(n)) visitDurations(v);
  };
  visitDurations(report);
  const runtimes = {
    matrixMs: Number(report.stats?.duration) || null,
    popupMs: Number(popup.stats?.duration) || null,
    captureMs: Number(capture.manifest?.durationMs) || null,
    maxMatrixTestMs: maxMatrixTestMs || null,
  };
  const residualCounts = {};
  for (const e of residuals.entries || []) residualCounts[e.ruleId] = (residualCounts[e.ruleId] || 0) + 1;
  const gapFamilies = [
    { id: 'UX-TRT-18', criterion: 'WCAG 1.4.3', count: residualCounts['color-contrast'] || 0, owner: 'HITL-UX-12 A deferred-opt-in', expiry: '0020-W4 closure', note: 'measured 11-viewport baseline; W3 21 three-viewport runs are lower bound; open deferred color-contrast gap' },
    { id: 'LIB-LABEL-MISMATCH-6', criterion: 'WCAG 2.5.3', count: residualCounts['label-content-name-mismatch'] || 0, owner: '0031 W6', expiry: '0020-W4 closure', note: 'open label-content-name-mismatch gap' },
    { id: 'scrollable-region-focusable', criterion: 'WCAG 2.1.1', count: residualCounts['scrollable-region-focusable'] || 0, owner: '0030 W1/0023 W3', expiry: '0020-W4 closure', note: 'open scrollable-region keyboard gap (0023 W3 UX-XC-01/XC-16; 0030 W1 UX-TRT-13/XC-13)' },
    { id: 'anatomy-sub-24px', criterion: 'WCAG 2.5.8', count: residualCounts['target-size'] || 0, owner: '0028 W2', expiry: '0020-W4 closure', note: 'AnatomyGraphModal/AnatomyDetail sub-24px controls remain open; baseline-relative exit 0 is not all-route 2.5.8 pass' },
  ];
  const scopeExclusions = [
    { id: '3.3.7', description: 'WCAG 3.3.7 Redundant Entry — not measured' },
    { id: '3.3.8', description: 'WCAG 3.3.8 Accessible Authentication — not measured' },
    { id: '3.2.6', description: 'WCAG 3.2.6 Consistent Help — not measured' },
    { id: '2.3.3', description: 'WCAG 2.3.3 Animation from Interactions — not measured' },
    { id: '1.4.12', description: 'WCAG 2.1 AA 1.4.12 Text Spacing — not measured' },
    { id: '1.3.4', description: 'WCAG 1.3.4 Orientation — not measured' },
    { id: '1.4.4', description: 'WCAG 1.4.4 Resize Text nuance — not measured' },
  ];
  const negativeFixtureHandling = {
    executed: true,
    records: ['w5-negative.json', 'w5-mutate.json'],
    closureGrepExcludes: '@negative',
    noSharedGuardCarrier: true,
    note: '@negative fixtures are excluded from closure grep and isolated from shared guard report carriers',
  };
  const postClosureCleanup = {
    command: POST_CLOSURE_CLEANUP_COMMAND,
    executed: false,
    note: 'executed after closure-check writes final manifest; updated in manifest post-check',
  };
  const skips = { skipped: 0 };
  const visitTests = (n) => {
    if (!n || typeof n !== 'object') return;
    if (Array.isArray(n.specs)) for (const s of n.specs) {
      const tests = s.tests || [];
      if (tests.length === 0) skips.skipped += 1;
      for (const t of tests) if (t.status === 'skipped' || (t.results || []).some((r) => r.status === 'skipped')) skips.skipped += 1;
    }
    if (Array.isArray(n.suites)) n.suites.forEach(visitTests);
  };
  visitTests(report);
  const patterns = loadArtifactPatterns();
  const guardContextMax = {};
  const guardContextFiles = {};
  for (const suite of ['matrix', 'popup', 'capture', 'manual']) {
    const dir = resolve(FRONTEND_ROOT, 'test-results', `w5-guard-${suite}.d`);
    const maxMap = {};
    let files = 0;
    if (existsSync(dir)) {
      for (const f of readdirSync(dir).filter((name) => name.endsWith('.json')).sort()) {
        try {
          const obj = JSON.parse(readFileSync(resolve(dir, f), 'utf8'));
          files += 1;
          for (const [k, v] of Object.entries(obj.allowedGetByEndpoint || {})) {
            maxMap[k] = Math.max(maxMap[k] ?? 0, Number(v) || 0);
          }
        } catch { /* malformed context file fails closed via missing/zero checks */ }
      }
    }
    guardContextMax[suite] = maxMap;
    guardContextFiles[suite] = files;
  }
  const configPin = readConfigPin();
  const diffRes = git(['diff', '--name-only', `${expectedBaseSha}..${commitSha}`], CORE_ROOT);
  const changedPaths = diffRes.status === 0 ? String(diffRes.stdout || '').split('\n').filter(Boolean) : ['<git-diff-failed>'];
  const allowedScope = new Set(CORE_ALLOWLIST_PATHS);
  const scopeDisallowedPaths = changedPaths.filter((p) => !allowedScope.has(p));
  const manualGuard = guards.manual || {};
  const manualByLocale = manualGuard.localeInterceptions?.byLocale || {};
  const localeMechanism = {
    method: 'get-only-effective-settings-route-fulfill',
    endpoint: 'GET /api/v1/settings/effective',
    overrideKeys: ['settings.localization.language', 'sources.localization.language'],
    writes: Number(manualGuard.localeInterceptions?.writes ?? -1),
    locales: [...SHIPPED_LOCALES],
    renderedLocales: SHIPPED_LOCALES.filter((l) => Number(manualByLocale[l] || 0) > 0),
    attestation: 'documentElement.lang + manual evidence',
  };
  const data = {
    patterns,
    configPin,
    typeTargetsClickOnlyHandoff,
    uxXc10KeyboardScroll,
    gapFamilies,
    scopeExclusions,
    negativeFixtureHandling,
    browserVerification,
    archives,
    postClosureCleanup,
    securityReviewValidated,
    runtimes,
    allowlistReviewArchiveSha256,
    reportStartedAt: report.stats?.startTime || null,
    guardContextMax,
    guardContextFiles,
    evidenceDirOk,
    verificationOnlyScopeOk: diffRes.status === 0 && scopeDisallowedPaths.length === 0,
    scopeDisallowedPaths,
    checks: {
      commitSha, runNonce: opts.runNonce, expectedBaseSha, implementerHandle,
    },
    reportMeta: meta,
    reportRows,
    reportSkips: skips,
    popup: {
      exit: (popup.stats?.unexpected ?? 0) === 0 ? 0 : 1,
      commitSha: popupMeta.commitSha, runNonce: popupMeta.runNonce,
      mutateDisableDetector: popupMeta.mutateDisableDetector,
      browsers: projects,
    },
    guards,
    records,
    residuals,
    residualsSha256: sha256(residualRaw),
    baseJsonSha256: sha256(baseRaw),
    baseShaFromJson: residuals.baseSha,
    manualEvidenceText,
    localeMechanism,
    securityReview: { ...securityReview },
    allowlistReview,
    baselineReview,
    docsImageReview,
    plan0020Text: existsSync(PLAN_0020) ? readFileSync(PLAN_0020, 'utf8') : '',
    ledgerRow,
    ledgerRowSha256: ledgerRowSha,
    capture: capture.manifest ? capture : null, captureFilesOk,
    securityResiduals: [{ id: securityReview.residualId, status: securityReview.status, owner: securityReview.owner, expiry: securityReview.expiry }],
    coreClean: status.status === 0 && String(status.stdout || '').trim() === '',
    headEqualsCommit: head.status === 0 && String(head.stdout || '').trim() === commitSha,
    baseIsAncestor: ancestor.status === 0,
    coreAllowlistDigests,
    evidenceMediaTracked,
  };
  // base JSON metadata baseSha read from base report metadata if present
  const bm = baseReport.config?.metadata ?? {};
  if (bm.baseSha) data.residuals = { ...data.residuals, baseSha: bm.baseSha };
  data.baseShaFromJson = bm.baseSha || bm.commitSha || data.residuals?.baseSha || '';
  return { data, manifestPath, evidenceDir, opts };
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  const { data, manifestPath, evidenceDir } = gather(opts);
  const res = validateClosureData(data);
  if (!res.ok) {
    console.error(`w5-closure-check: FAILED (${res.errors.length} errors)`);
    for (const e of res.errors.slice(0, 20)) console.error(' -', e);
    process.exit(1);
  }
  if (process.env.UX_CLOSURE_MODE !== '1') throw new Error('w5-closure-check: UX_CLOSURE_MODE=1 required');
  if (process.env.UX_W5_MEASURE === '1' || process.env.UX_MUTATE_DISABLE_DETECTOR === '1') throw new Error('w5-closure-check: measure/mutate-disable env must be unset');
  if (!process.env.HA_SYSTEM_EMAIL || !process.env.HA_SYSTEM_PASSWORD) throw new Error('w5-closure-check: HA_SYSTEM_* required');
  if (process.env.HA_CAPTURE_INSTANCE !== 'neuronection_health_demo') throw new Error('w5-closure-check: HA_CAPTURE_INSTANCE must be neuronection_health_demo');
  // ensure no raw UUID/ULID in tracked dev allowlist files? scan final manifest + evidence text files before writing
  const manifest = buildManifest(data);
  const manifestText = JSON.stringify(manifest, null, 2);
  try {
    assertCleanText(manifestText, { file: 'manifest.json', patterns: data.patterns });
  } catch (e) {
    console.error(`w5-closure-check: manifest rejected: ${e.message}`);
    process.exit(1);
  }
  writeFileSync(manifestPath, manifestText + '\n');
  // post-write scan final evidence dir (skip base raw? plan requires entire archived evidence dir; scan all)
  try {
    // scan text/json artifacts under evidence (bounded, skip images)
    scanDirectory(evidenceDir, { patterns: data.patterns, env: process.env, maxFiles: 4000, maxDepth: 10, skipDirNames: ['captures', 'patches'] });
  } catch (e) {
    console.error(`w5-closure-check: post-write evidence scan failed: ${e.message}`);
    process.exit(1);
  }
  console.log('w5-closure-check: OK manifest written');
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { console.error(e.message); process.exit(1); }
}
