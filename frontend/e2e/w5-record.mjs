#!/usr/bin/env node
/** Plan 0022 W5 — shell-free record runner + atomic guard-report merger. */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, isAbsolute, join, relative, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const DEFAULT_RESULTS_DIR = resolve(FRONTEND_ROOT, 'test-results');
const NAMES = ['coverage', 'negative', 'mutate', 'manual-check', 'guard-merge', 'system-admin-cleanup', 'system-admin-cleanup-trap'];
const CLEANUP_NAMES = new Set(['system-admin-cleanup', 'system-admin-cleanup-trap']);

function parseArgs(argv) {
  const opts = { name: null, selfTest: false, child: [] };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--self-test') opts.selfTest = true;
    else if (a === '--name') opts.name = argv[++i];
    else if (a === '--') { opts.child = argv.slice(i + 1); break; }
    else throw new Error(`w5-record: unknown argument ${a}`);
  }
  return opts;
}

function resultsDir() {
  return process.env.W5_RECORD_TEST_DIR ? resolve(process.env.W5_RECORD_TEST_DIR) : DEFAULT_RESULTS_DIR;
}

export function recordPathFor(name, dir = resultsDir()) {
  if (!NAMES.includes(name)) throw new Error('w5-record: unknown record name');
  return resolve(dir, `w5-${name}.json`);
}

function sha256Text(s) { return createHash('sha256').update(s).digest('hex'); }
function sha256File(p) { return sha256Text(readFileSync(p)); }
function resolveFrom(cwd, p) { return isAbsolute(p) ? resolve(p) : resolve(cwd, p); }

function hashInput(name, childArgv, cwd) {
  try {
    if (name === 'coverage') {
      const trace = resolve(FRONTEND_ROOT, '../../../dev/projects/health-assistant/plans/ux-remediation-2026-12-22-traceability.md');
      if (existsSync(trace)) return sha256File(trace);
    }
    if (name === 'manual-check') {
      const idx = childArgv.indexOf('--file');
      if (idx >= 0 && childArgv[idx + 1]) {
        const p = resolveFrom(cwd, childArgv[idx + 1]);
        if (existsSync(p)) return sha256File(p);
      }
    }
    if (CLEANUP_NAMES.has(name)) {
      const idx = childArgv.indexOf('--identity-file');
      if (idx >= 0 && childArgv[idx + 1]) {
        const p = resolveFrom(cwd, childArgv[idx + 1]);
        if (existsSync(p)) return sha256File(p);
      }
    }
  } catch { /* fall through to argv digest */ }
  return sha256Text(JSON.stringify({ name, childArgv }));
}

export function deriveChildArgv(name, childArgv, recordPath, cwd = process.cwd()) {
  if (!CLEANUP_NAMES.has(name)) return { argv: [...childArgv], expectedOut: null };
  const idx = childArgv.indexOf('--out');
  const expected = resolve(recordPath);
  if (idx >= 0) {
    const out = resolveFrom(cwd, childArgv[idx + 1] || '');
    if (out !== expected) throw new Error('w5-record: cleanup --out path diverges from wrapper record path');
    return { argv: [...childArgv], expectedOut: expected };
  }
  let rel = relative(cwd, expected);
  if (rel.startsWith('..') || isAbsolute(rel)) rel = expected;
  return { argv: [...childArgv, '--out', rel], expectedOut: expected };
}

function atomicWriteJson(file, value) {
  mkdirSync(dirname(file), { recursive: true });
  const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
  writeFileSync(tmp, JSON.stringify(value, null, 2) + '\n');
  renameSync(tmp, file);
}

export function mergeGuardReports(dir = resultsDir()) {
  const suites = ['matrix', 'popup', 'capture', 'manual'];
  const merged = {};
  for (const suite of suites) {
    const d = resolve(dir, `w5-guard-${suite}.d`);
    if (!existsSync(d)) continue;
    const state = {
      loginPosts: 0,
      refreshPosts: 0,
      distinctUserIpUa: { demo: 0, systemAdmin: 0, total: 0 },
      refreshByContext: 0,
      allowedGetByEndpoint: {},
      localeInterceptions: { count: 0, byLocale: {}, writes: 0 },
      denied: { gets: [], posts: [], ws: [], frames: [] },
      sources: 0,
    };
    const files = readdirSync(d).filter((f) => f.endsWith('.json')).sort();
    for (const f of files) {
      const raw = readFileSync(join(d, f), 'utf8');
      const obj = JSON.parse(raw);
      const safe = { ...obj };
      state.sources += 1;
      state.loginPosts += Number(safe.loginPosts) || 0;
      state.refreshPosts += Number(safe.refreshPosts) || 0;
      for (const role of ['demo', 'systemAdmin', 'total']) {
        state.distinctUserIpUa[role] += Number(safe.distinctUserIpUa?.[role]) || 0;
      }
      state.refreshByContext += Number(safe.refreshByContext) || 0;
      for (const [k, v] of Object.entries(safe.allowedGetByEndpoint || {})) {
        state.allowedGetByEndpoint[k] = (state.allowedGetByEndpoint[k] ?? 0) + (Number(v) || 0);
      }
      const li = safe.localeInterceptions || {};
      state.localeInterceptions.count += Number(li.count) || 0;
      state.localeInterceptions.writes += Number(li.writes) || 0;
      for (const [loc, n] of Object.entries(li.byLocale || {})) {
        state.localeInterceptions.byLocale[loc] = (state.localeInterceptions.byLocale[loc] ?? 0) + (Number(n) || 0);
      }
      for (const bucket of ['gets', 'posts', 'ws', 'frames']) {
        state.denied[bucket].push(...(Array.isArray(safe.denied?.[bucket]) ? safe.denied[bucket] : []));
      }
    }
    const out = resolve(dir, `w5-guard-${suite}.json`);
    atomicWriteJson(out, { suite, ...state, timestamp: new Date().toISOString() });
    merged[suite] = { file: out, sources: state.sources, loginPosts: state.loginPosts };
  }
  return merged;
}

function runSelfTest() {
  const fails = [];
  if (NAMES.includes('nope')) fails.push('unexpected');
  if (recordPathFor('coverage', '/tmp/x') !== '/tmp/x/w5-coverage.json') fails.push('record path shape');
  const cov = deriveChildArgv('coverage', ['pnpm', 'run', 'test:ux:negative'], '/tmp/x/w5-coverage.json');
  if (JSON.stringify(cov.argv) !== JSON.stringify(['pnpm', 'run', 'test:ux:negative'])) fails.push('coverage argv mutated');
  const mut = deriveChildArgv('mutate', ['pnpm', 'run', 'test:ux:mutate'], '/tmp/x/w5-mutate.json');
  if (JSON.stringify(mut.argv) !== JSON.stringify(['pnpm', 'run', 'test:ux:mutate'])) fails.push('mutate argv mutated');
  const man = deriveChildArgv('manual-check', ['python3', 'check.py', '--file', 'x'], '/tmp/x/w5-manual-check.json');
  if (man.argv.includes('--out')) fails.push('manual-check got --out');
  const neg = deriveChildArgv('negative', ['pnpm', 'run', 'test:ux:negative'], '/tmp/x/w5-negative.json');
  if (neg.argv.includes('--out')) fails.push('negative got --out');
  const cleanup = deriveChildArgv('system-admin-cleanup', ['node', 'cleanup.mjs', '--identity-file', 'id'], '/tmp/x/w5-system-admin-cleanup.json', '/tmp');
  if (cleanup.argv[cleanup.argv.indexOf('--out') + 1] !== 'x/w5-system-admin-cleanup.json') fails.push('cleanup missing derived --out');
  try {
    deriveChildArgv('system-admin-cleanup', ['node', 'cleanup.mjs', '--out', 'other.json'], '/tmp/x/w5-system-admin-cleanup.json', '/tmp');
    fails.push('cleanup divergent --out accepted');
  } catch { /* expected */ }
  // spawn fixture: child argv observed
  const tmp = resolve('/tmp/opencode', `w5-record-selftest-${process.pid}`);
  try {
    rmSync(tmp, { recursive: true, force: true });
    mkdirSync(tmp, { recursive: true });
    const argvFixture = resolve(tmp, 'argv.json');
    const child = ['-e', `require('fs').writeFileSync(process.argv[1], JSON.stringify(process.argv.slice(2)))`, argvFixture, 'alpha', 'beta'];
    const res = spawnSync(process.execPath, child, { encoding: 'utf8' });
    if (res.status !== 0) fails.push('spawn fixture failed');
    const seen = JSON.parse(readFileSync(argvFixture, 'utf8'));
    if (JSON.stringify(seen) !== JSON.stringify(['alpha', 'beta'])) fails.push('spawn argv fixture changed');
    // cleanup child receives --out
    const cleanupArgvOut = resolve(tmp, 'cleanup-argv.json');
    const cleanupScript = resolve(tmp, 'fake-cleanup.mjs');
    writeFileSync(cleanupScript, `import { writeFileSync } from 'node:fs';\nwriteFileSync(${JSON.stringify(cleanupArgvOut)}, JSON.stringify(process.argv.slice(2)));\n`);
    const finalArgv = deriveChildArgv('system-admin-cleanup', [process.execPath, cleanupScript, '--identity-file', 'id'], resolve(tmp, 'w5-system-admin-cleanup.json'), tmp);
    const cr = spawnSync(finalArgv.argv[0], finalArgv.argv.slice(1), { cwd: tmp, encoding: 'utf8' });
    if (cr.status !== 0) fails.push('cleanup spawn failed');
    const seenCleanup = JSON.parse(readFileSync(cleanupArgvOut, 'utf8'));
    if (!seenCleanup.includes('--out') || !seenCleanup.includes('w5-system-admin-cleanup.json')) fails.push('cleanup --out not passed');
  } catch (e) {
    fails.push(`selftest exception: ${e.message}`);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
  if (fails.length) {
    console.error('w5-record.selftest FAILED');
    for (const f of fails) console.error(' -', f);
    process.exit(1);
  }
  console.log('w5-record.selftest OK');
}

function main() {
  let opts;
  try { opts = parseArgs(process.argv.slice(2)); } catch (e) { console.error(e.message); process.exit(2); }
  if (opts.selfTest) { runSelfTest(); return; }
  if (!opts.name || !NAMES.includes(opts.name)) {
    console.error('w5-record: --name <coverage|negative|mutate|manual-check|guard-merge|system-admin-cleanup|system-admin-cleanup-trap> required');
    process.exit(2);
  }
  const nonce = process.env.W5_RUN_NONCE;
  const commit = process.env.W5_COMMIT_SHA;
  if (!nonce || !commit) {
    console.error('w5-record: W5_RUN_NONCE and W5_COMMIT_SHA must be exported before running records');
    process.exit(2);
  }
  const cwd = process.cwd();
  const recordPath = recordPathFor(opts.name);
  const started = new Date().toISOString();
  const inputSha256 = hashInput(opts.name, opts.child, cwd);
  const wrapper = {
    name: opts.name,
    command: opts.child.length ? opts.child.join(' ') : 'guard-merge',
    exit: 0,
    timestamp: started,
    W5_RUN_NONCE: nonce,
    W5_COMMIT_SHA: commit,
    inputSha256,
  };
  if (opts.name === 'guard-merge' && opts.child.length === 0) {
    try {
      const merged = mergeGuardReports(resultsDir());
      wrapper.exit = 0;
      wrapper.merged = merged;
      atomicWriteJson(recordPath, wrapper);
      console.log(`w5-record: guard-merge OK (${Object.keys(merged).join(',') || 'no suites'})`);
      return;
    } catch (e) {
      wrapper.exit = 1;
      wrapper.error = 'guard-merge-failed';
      atomicWriteJson(recordPath, wrapper);
      console.error(`w5-record: guard-merge failed: ${e.message}`);
      process.exit(1);
    }
  }
  if (opts.child.length === 0) {
    console.error('w5-record: command after -- is required');
    process.exit(2);
  }
  let derived;
  try { derived = deriveChildArgv(opts.name, opts.child, recordPath, cwd); } catch (e) {
    console.error(e.message); process.exit(2);
  }
  const res = spawnSync(derived.argv[0], derived.argv.slice(1), { cwd, shell: false, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
  const exit = typeof res.status === 'number' ? res.status : 1;
  const finished = new Date().toISOString();
  if (CLEANUP_NAMES.has(opts.name)) {
    let childRecord = {};
    try { if (existsSync(recordPath)) childRecord = JSON.parse(readFileSync(recordPath, 'utf8')); } catch { /* */ }
    const merged = {
      ...childRecord,
      name: opts.name,
      command: derived.argv.join(' '),
      exit: childRecord.exit ?? exit,
      timestamp: finished,
      W5_RUN_NONCE: nonce,
      W5_COMMIT_SHA: commit,
      inputSha256,
    };
    atomicWriteJson(recordPath, merged);
    if (exit !== 0) {
      console.error(`w5-record: child exited ${exit}`);
      process.exit(exit);
    }
    console.log(`w5-record: ${opts.name} OK`);
    return;
  }
  wrapper.exit = exit;
  wrapper.timestamp = finished;
  atomicWriteJson(recordPath, wrapper);
  if (exit !== 0) {
    console.error(`w5-record: child exited ${exit}`);
    process.exit(exit);
  }
  console.log(`w5-record: ${opts.name} OK`);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
