#!/usr/bin/env node
/** Plan 0022 W5 — Playwright base-matrix redactor + residual baseline extractor. */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const DROP_KEYS = new Set(['stdout', 'stderr', 'error', 'stack', 'message', 'snippet', 'errors', 'html', 'failureSummary', 'errorContext', 'trace', 'video', 'screenshot']);
const DROP_ATTACHMENTS = new Set(['error-context', 'screenshot', 'snapshot', 'trace', 'video']);

const OWNER_MAP = {
  'color-contrast': { ownerPlan: '0022', dispositionRef: 'UX-TRT-18', expiry: '0020-W4 closure', note: 'HITL-UX-12 A deferred contrast floor' },
  'scrollable-region-focusable': { ownerPlan: '0023/0030', dispositionRef: 'UX-XC-01/UX-XC-16/UX-TRT-13/UX-XC-13', expiry: '0020-W4 closure', note: 'scroll-region owner plans' },
  'label-content-name-mismatch': { ownerPlan: '0031', dispositionRef: 'LIB-LABEL-MISMATCH-6', expiry: '0020-W4 closure', note: '0031 W6 residual ledger' },
  'target-size': { ownerPlan: '0028', dispositionRef: 'UX-XC-09', expiry: '0020-W4 closure', note: '0028 W2 geometry owner' },
  'main-overflow': { ownerPlan: '0023', dispositionRef: 'UX-XC-01/UX-XC-16', expiry: '0020-W4 closure', note: 'overflow owner plan' },
};

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--redact') opts.redact = true;
    else if (a === '--in') opts.input = argv[++i];
    else if (a === '--out') opts.output = argv[++i];
    else if (a === '--base-json') opts.baseJson = argv[++i];
    else if (a === '--self-test') opts.selfTest = true;
    else throw new Error(`w5-baseline: unknown arg ${a}`);
  }
  return opts;
}

export function decodeAttachmentBody(att) {
  if (!att || typeof att.body !== 'string') return null;
  const body = att.body.trim();
  // Playwright stores attachment bodies base64-encoded in the JSON reporter.
  let text;
  try {
    const decoded = Buffer.from(body, 'base64').toString('utf8');
    if (decoded.trim().startsWith('[') || decoded.trim().startsWith('{')) text = decoded;
    else text = body;
  } catch { text = body; }
  try { return JSON.parse(text); } catch { return null; }
}

export function collectAxeTuples(report) {
  const rows = [];
  const visit = (node) => {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) { node.forEach(visit); return; }
    if (Array.isArray(node.attachments)) {
      for (const att of node.attachments) {
        if (att && att.name === 'axe-tuples') {
          const parsed = decodeAttachmentBody(att);
          if (Array.isArray(parsed)) rows.push(...parsed);
        }
      }
    }
    for (const v of Object.values(node)) visit(v);
  };
  visit(report);
  return rows;
}

export function redactReport(raw) {
  const redactString = (text) => String(text)
    .replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, '<id>')
    .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, '<redacted-email>')
    .replace(/Bearer\s+[A-Za-z0-9._~+/=-]{8,}/g, 'Bearer [redacted]');
  const scrub = (node, key = '') => {
    if (Array.isArray(node)) return node.map((v) => scrub(v, key));
    if (typeof node === 'string') return redactString(node);
    if (node && typeof node === 'object') {
      const out = {};
      for (const [k, v] of Object.entries(node)) {
        if (DROP_KEYS.has(k)) continue;
        if (k === 'attachments' && Array.isArray(v)) {
          out.attachments = v
            .filter((att) => att && att.name === 'axe-tuples')
            .map((att) => {
              const decoded = decodeAttachmentBody(att);
              if (decoded === null) return { name: 'axe-tuples', contentType: att.contentType || 'application/json', body: att.body };
              const body = Buffer.from(JSON.stringify(decoded), 'utf8').toString('base64');
              return { name: 'axe-tuples', contentType: 'application/json', body };
            });
          continue;
        }
        if (k === 'attachment' && v && DROP_ATTACHMENTS.has(String(v.name || ''))) continue;
        if (k === 'context' && typeof v === 'string' && /page snapshot|error-context/i.test(v)) continue;
        out[k] = scrub(v, k);
      }
      return out;
    }
    return node;
  };
  return scrub(raw);
}

export function validateReviewerHandle(handle) {
  const s = String(handle || '').trim();
  if (!s || s.length > 60) throw new Error('w5-baseline: reviewer role/handle required');
  if (/@/.test(s)) throw new Error('w5-baseline: reviewer must be role/handle, not email');
  if (/\b[A-Z][a-z]+\s+[A-Z][a-z]+\b/.test(s) && !/\b(tester|ux-designer|ux-evaluator|security-reviewer|orchestrator)\b/i.test(s)) {
    throw new Error('w5-baseline: reviewer must be role/handle, not personal name');
  }
  return s;
}

export function tuplesToResiduals(rows, meta = {}) {
  const baseSha = meta.baseSha;
  const baseJsonSha256 = meta.baseJsonSha256;
  const reviewer = validateReviewerHandle(meta.reviewer ?? 'tester');
  if (!/^[0-9a-f]{40}$/.test(String(baseSha || ''))) throw new Error('w5-baseline: full 40-char baseSha required');
  if (!/^[0-9a-f]{64}$/.test(String(baseJsonSha256 || ''))) throw new Error('w5-baseline: baseJsonSha256 required');
  const grouped = new Map();
  for (const row of rows) {
    if (!row || !row.ruleId || !row.routeId || !row.viewport || !row.theme) continue;
    const key = `${row.ruleId}|${row.routeId}|${row.viewport}|${row.theme}`;
    const prev = grouped.get(key);
    const count = Number(row.nodeCount) || 0;
    if (count <= 0) continue;
    if (prev) prev.nodeCount += count;
    else grouped.set(key, { ruleId: row.ruleId, routeId: row.routeId, viewport: row.viewport, theme: row.theme, nodeCount: count, ruleHelp: row.ruleHelp || '' });
  }
  const entries = [];
  for (const v of [...grouped.values()].sort((a, b) => `${a.ruleId}|${a.routeId}|${a.viewport}|${a.theme}`.localeCompare(`${b.ruleId}|${b.routeId}|${b.viewport}|${b.theme}`))) {
    const map = OWNER_MAP[v.ruleId];
    if (!map) throw new Error(`w5-baseline: unowned new base residual rule=${v.ruleId} route=${v.routeId} ${v.viewport}/${v.theme} (must be handed to owning plan; never written into baseline)`);
    entries.push({
      ruleId: v.ruleId,
      routeId: v.routeId,
      viewport: v.viewport,
      theme: v.theme,
      nodeCount: v.nodeCount,
      ownerPlan: map.ownerPlan,
      dispositionRef: map.dispositionRef,
      reviewer,
      expiry: map.expiry,
      note: map.note,
    });
  }
  const overflow = entries.filter((e) => e.ruleId === 'main-overflow').map((e) => ({
    routeId: e.routeId, viewport: e.viewport, theme: e.theme, ownerPlan: e.ownerPlan, dispositionRef: e.dispositionRef, expiry: e.expiry, note: e.note,
  }));
  return {
    version: 1,
    baseSha,
    baseJsonSha256,
    entries: entries.filter((e) => e.ruleId !== 'main-overflow'),
    overflow,
  };
}

export function baselineFromFile(baseJsonPath, meta = {}) {
  const raw = readFileSync(baseJsonPath);
  const baseJsonSha256 = createHash('sha256').update(raw).digest('hex');
  const report = JSON.parse(raw.toString('utf8'));
  const rows = collectAxeTuples(report);
  return tuplesToResiduals(rows, { ...meta, baseJsonSha256 });
}

function writeJson(path, value) {
  mkdirSync(dirname(resolve(path)), { recursive: true });
  writeFileSync(resolve(path), JSON.stringify(value, null, 2) + '\n');
}

function runSelfTest() {
  const failures = [];
  const check = (name, fn) => { try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); } };
  const expectThrow = (name, fn) => { let threw = false; try { fn(); } catch { threw = true; } if (!threw) failures.push(`${name}: expected throw`); };
  const rows = [
    { ruleId: 'color-contrast', routeId: 'dashboard', viewport: 'phone-390', theme: 'light', nodeCount: 2 },
    { ruleId: 'label-content-name-mismatch', routeId: 'settings-personas', viewport: 'phone-390', theme: 'light', nodeCount: 1 },
  ];
  const report = {
    stdout: ['secret-output'],
    suites: [{ specs: [{ tests: [{ results: [{
      error: { message: 'secret-error' },
      attachments: [
        { name: 'axe-tuples', contentType: 'application/json', body: Buffer.from(JSON.stringify(rows)).toString('base64') },
        { name: 'error-context', contentType: 'text/markdown', body: Buffer.from('page snapshot secret').toString('base64') },
      ],
    }] }] }] }],
  };
  const redacted = redactReport(report);
  const serialized = JSON.stringify(redacted);
  if (serialized.includes('secret-output') || serialized.includes('secret-error') || serialized.includes('page snapshot')) failures.push('redaction leaked fields');
  let tupleAtt = null;
  const visit = (n) => { if (!n || typeof n !== 'object') return; if (Array.isArray(n)) { n.forEach(visit); return; } if (Array.isArray(n.attachments)) tupleAtt = n.attachments.find((a) => a.name === 'axe-tuples'); Object.values(n).forEach(visit); };
  visit(redacted);
  if (!tupleAtt || !Array.isArray(decodeAttachmentBody(tupleAtt))) failures.push('axe-tuples attachment not preserved/parseable');
  check('residuals', () => {
    const res = tuplesToResiduals(rows, { baseSha: '3dabdb364953743a23f0cd7bc58652f94bf81dfd', baseJsonSha256: 'a'.repeat(64), reviewer: 'tester' });
    if (res.entries.length !== 2) throw new Error('entries count');
  });
  expectThrow('bad-base-sha', () => tuplesToResiduals(rows, { baseSha: '5d033619', baseJsonSha256: 'a'.repeat(64), reviewer: 'tester' }));
  expectThrow('reviewer-email', () => tuplesToResiduals(rows, { baseSha: '3dabdb364953743a23f0cd7bc58652f94bf81dfd', baseJsonSha256: 'a'.repeat(64), reviewer: 'person@example.test' }));
  expectThrow('reviewer-personal', () => validateReviewerHandle('Jane Doe'));
  expectThrow('unowned-rule', () => tuplesToResiduals([{ ruleId: 'new-unowned-rule', routeId: 'dashboard', viewport: 'phone-390', theme: 'light', nodeCount: 1 }], { baseSha: '3dabdb364953743a23f0cd7bc58652f94bf81dfd', baseJsonSha256: 'a'.repeat(64), reviewer: 'tester' }));
  if (failures.length) {
    console.error('w5-baseline.selftest FAILED');
    for (const f of failures) console.error(' -', f);
    process.exit(1);
  }
  console.log('w5-baseline.selftest OK');
}

function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.selfTest) { runSelfTest(); return; }
  if (opts.redact) {
    if (!opts.input || !opts.output) throw new Error('w5-baseline: --redact needs --in and --out');
    const raw = JSON.parse(readFileSync(resolve(opts.input), 'utf8'));
    writeJson(opts.output, redactReport(raw));
    console.log(`w5-baseline: redacted -> ${opts.output}`);
    return;
  }
  if (opts.baseJson) {
    if (!opts.output) throw new Error('w5-baseline: --base-json needs --out');
    const baseSha = process.env.W5_BASE_SHA;
    const reviewer = process.env.W5_BASELINE_REVIEWER || 'tester';
    if (!baseSha) throw new Error('w5-baseline: W5_BASE_SHA required');
    const residuals = baselineFromFile(resolve(opts.baseJson), { baseSha, reviewer });
    writeJson(opts.output, residuals);
    console.log(`w5-baseline: residuals -> ${opts.output} (${residuals.entries.length} entries)`);
    return;
  }
  throw new Error('w5-baseline: choose --self-test | --redact --in --out | --base-json --out');
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try { main(); } catch (e) { console.error(e.message); process.exit(1); }
}
