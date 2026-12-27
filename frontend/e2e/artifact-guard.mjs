#!/usr/bin/env node
/** Plan 0022 W5 — fail-closed artifact guard (Node builtins only, value-free errors). */
import { lstatSync, readFileSync, readdirSync, realpathSync, existsSync } from 'node:fs';
import { dirname, extname, isAbsolute, join, relative, resolve } from 'node:path';

function findPatternFile() {
  const cwd = process.cwd();
  const candidates = [
    resolve(cwd, 'artifact-patterns.json'),
    resolve(cwd, 'e2e', 'artifact-patterns.json'),
    resolve(cwd, 'frontend', 'e2e', 'artifact-patterns.json'),
    resolve(cwd, '..', 'e2e', 'artifact-patterns.json'),
    resolve(cwd, '..', 'frontend', 'e2e', 'artifact-patterns.json'),
  ];
  for (const c of candidates) if (existsSync(c)) return c;
  throw new Error('artifact-guard: artifact-patterns.json not found');
}
const HERE = dirname(findPatternFile());
const FRONTEND_ROOT = resolve(HERE, '..');
const CORE_ROOT = resolve(FRONTEND_ROOT, '..');
const PRODUCT_ROOT = CORE_ROOT;
const PATTERN_FILE = join(HERE, 'artifact-patterns.json');

export const MAX_SCAN_FILES = 4000;
export const MAX_SCAN_DEPTH = 12;
export const SCAN_EXTENSIONS = new Set(['.json', '.md', '.txt', '.log', '.html', '.htm', '.csv', '.yaml', '.yml', '.js', '.mjs', '.ts']);

export function loadArtifactPatterns() {
  const raw = JSON.parse(readFileSync(PATTERN_FILE, 'utf8'));
  if (!raw || !Array.isArray(raw.patterns) || raw.patterns.length === 0) {
    throw new Error('artifact-guard: pattern set empty or malformed');
  }
  const ids = new Set();
  return raw.patterns.map((p) => {
    if (!p.id || !p.regex || ids.has(p.id)) throw new Error('artifact-guard: invalid/duplicate pattern id');
    ids.add(p.id);
    return { id: p.id, regex: new RegExp(p.regex, 'g') };
  });
}

export function compilePatternSet(raw = loadArtifactPatterns()) {
  return raw.map((p) => (p.regex instanceof RegExp ? p : { id: p.id, regex: new RegExp(p.regex, 'g') }));
}

export function scanText(text, opts = {}) {
  const patterns = opts.patterns ?? loadArtifactPatterns();
  const source = String(text ?? '');
  const file = opts.file ?? '<memory>';
  const matches = [];
  for (const p of patterns) {
    p.regex.lastIndex = 0;
    let m;
    while ((m = p.regex.exec(source)) !== null) {
      const idx = m.index;
      const before = source.slice(0, idx);
      const line = before.split('\n').length;
      const offset = idx - (before.lastIndexOf('\n') + 1);
      matches.push({ id: p.id, file, line, offset });
      if (m[0].length === 0) p.regex.lastIndex += 1;
      if (matches.length > 500) return matches;
    }
  }
  return matches;
}

export function assertCleanText(text, opts = {}) {
  const matches = scanText(text, opts);
  if (matches.length > 0) {
    const m = matches[0];
    throw new Error(`artifact-guard: pattern=${m.id} file=${m.file} line=${m.line} offset=${m.offset}`);
  }
  return true;
}

function envSecretValues(env) {
  const values = [];
  for (const [key, value] of Object.entries(env ?? {})) {
    if (typeof value !== 'string' || value.length < 4) continue;
    if (/^HA_(DEMO|SYSTEM)_/.test(key) || /_(PASSWORD|TOKEN|SECRET|KEY)$/.test(key)) values.push({ key, value });
  }
  return values;
}

export function assertNoEnvSecrets(text, env = process.env, file = '<memory>') {
  const s = String(text ?? '');
  for (const { key, value } of envSecretValues(env)) {
    if (value.includes('...')) continue;
    const idx = s.indexOf(value);
    if (idx >= 0) {
      const line = s.slice(0, idx).split('\n').length;
      throw new Error(`artifact-guard: pattern=env-secret file=${file} line=${line} offset=${idx - (s.lastIndexOf('\n', idx - 1) + 1)} key=${key}`);
    }
  }
  return true;
}

export function resolveSafeRealpath(candidate, opts = {}) {
  const abs = isAbsolute(candidate) ? resolve(candidate) : resolve(opts.cwd ?? process.cwd(), candidate);
  if (opts.root) {
    const rootAbs = resolve(opts.root);
    const rel = relative(rootAbs, abs);
    if (rel.startsWith('..') || isAbsolute(rel)) throw new Error('artifact-guard: path outside allowed root');
  }
  if (opts.rejectInside) {
    const rejectAbs = resolve(opts.rejectInside);
    const rel = relative(rejectAbs, abs);
    if (!rel.startsWith('..') && !isAbsolute(rel)) throw new Error('artifact-guard: path inside forbidden product repo');
  }
  // Validate existing path or nearest existing ancestor; reject symlink escape.
  let cur = abs;
  const suffix = [];
  while (!existsSync(cur)) {
    const parent = dirname(cur);
    if (parent === cur) break;
    suffix.unshift(relative(parent, cur));
    cur = parent;
  }
  if (!existsSync(cur)) throw new Error('artifact-guard: no existing ancestor for path');
  const st = lstatSync(cur);
  if (st.isSymbolicLink()) throw new Error('artifact-guard: symlink path rejected');
  const real = realpathSync(cur);
  if (opts.root) {
    const rootReal = realpathSync(resolve(opts.root));
    const rel = relative(rootReal, real);
    if (rel.startsWith('..') || isAbsolute(rel)) throw new Error('artifact-guard: realpath outside allowed root');
  }
  if (opts.rejectInside) {
    const rejectReal = existsSync(opts.rejectInside) ? realpathSync(opts.rejectInside) : resolve(opts.rejectInside);
    const rel = relative(rejectReal, real);
    if (!rel.startsWith('..') && !isAbsolute(rel)) throw new Error('artifact-guard: realpath inside forbidden product repo');
  }
  const final = suffix.length ? resolve(real, ...suffix) : real;
  if (opts.root) {
    const rootReal = realpathSync(resolve(opts.root));
    const rel = relative(rootReal, final);
    if (rel.startsWith('..') || isAbsolute(rel)) throw new Error('artifact-guard: target escapes allowed root');
  }
  return final;
}

export function assertPathContained(candidate, root, opts = {}) {
  if (!root) throw new Error('artifact-guard: root required');
  return resolveSafeRealpath(candidate, { ...opts, root });
}

export function assertCapturePathContained(candidate, root, opts = {}) {
  if (!candidate || !String(candidate).trim()) throw new Error('artifact-guard: capture path unset');
  return assertPathContained(candidate, root, { ...opts, rejectInside: PRODUCT_ROOT });
}

export function resolveDemoInstance(env = process.env) {
  const explicit = String(env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (explicit) return explicit;
  const url = String(env.HA_DATABASE_URL ?? '').trim();
  if (url) {
    const withoutQuery = url.split('?')[0];
    const afterAt = withoutQuery.split('@').pop() ?? '';
    const segment = afterAt.split('/').pop() ?? '';
    if (segment) return segment;
  }
  throw new Error('artifact-guard: demo instance unresolved');
}

export function assertDemoMode(payload, opts = {}) {
  const expected = opts.expectedInstance ?? 'neuronection_health_demo';
  const instance = opts.instance ?? resolveDemoInstance(opts.env ?? process.env);
  if (instance !== expected) throw new Error('artifact-guard: instance is not neuronection_health_demo');
  if (!payload || typeof payload !== 'object' || payload.demo_mode !== true) {
    throw new Error('artifact-guard: server did not report demo_mode=true');
  }
  return { demoMode: true, instance };
}

export function assertNoSecretsInRecord(record, opts = {}) {
  const text = typeof record === 'string' ? record : JSON.stringify(record);
  assertCleanText(text, { file: opts.file ?? '<record>', patterns: opts.patterns });
  assertNoEnvSecrets(text, opts.env ?? process.env, opts.file ?? '<record>');
  return true;
}

export function scanDirectory(dir, opts = {}) {
  const root = resolve(dir);
  const rootReal = realpathSync(root);
  const maxFiles = opts.maxFiles ?? MAX_SCAN_FILES;
  const maxDepth = opts.maxDepth ?? MAX_SCAN_DEPTH;
  const patterns = opts.patterns ?? loadArtifactPatterns();
  const env = opts.env ?? process.env;
  const files = [];
  const skipped = [];
  const matches = [];
  const walk = (current, depth) => {
    if (depth > maxDepth) throw new Error('artifact-guard: directory traversal depth exceeded');
    if (files.length > maxFiles) throw new Error('artifact-guard: directory entry limit exceeded');
    const entries = readdirSync(current, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name));
    for (const dent of entries) {
      const full = join(current, dent.name);
      const st = lstatSync(full);
      if (st.isSymbolicLink()) { skipped.push(full); continue; }
      if (st.isDirectory()) { walk(full, depth + 1); continue; }
      if (!st.isFile()) { skipped.push(full); continue; }
      const ext = extname(dent.name).toLowerCase();
      if (!SCAN_EXTENSIONS.has(ext)) { skipped.push(full); continue; }
      if (opts.skipDirNames?.some((n) => full.split('/').includes(n))) continue;
      const rel = relative(rootReal, full);
      const content = readFileSync(full, 'utf8');
      assertCleanText(content, { file: rel, patterns });
      assertNoEnvSecrets(content, env, rel);
      files.push(rel);
    }
  };
  walk(rootReal, 0);
  return { files, skipped, matches };
}

export function assertEvidenceDirScanned(dir, opts = {}) {
  const result = scanDirectory(dir, opts);
  if (opts.requireFiles && result.files.length === 0) throw new Error('artifact-guard: evidence dir has no scannable files');
  return result;
}

if (process.argv[1] && /artifact-guard\.mjs$/.test(process.argv[1])) {
  const args = process.argv.slice(2);
  const rootIdx = args.indexOf('--scan-dir');
  if (rootIdx >= 0 && args[rootIdx + 1]) {
    try {
      const res = assertEvidenceDirScanned(args[rootIdx + 1], { requireFiles: args.includes('--require-files') });
      console.log(JSON.stringify({ ok: true, files: res.files.length, skipped: res.skipped.length }));
    } catch (err) {
      console.error(err.message);
      process.exit(1);
    }
  } else {
    console.error('usage: node e2e/artifact-guard.mjs --scan-dir <dir> [--require-files]');
    process.exit(2);
  }
}
