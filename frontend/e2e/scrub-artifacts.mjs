#!/usr/bin/env node
/** Plan 0022 W5 — recursive fail-closed artifact scrubber (Node builtins only). */
import { existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, extname, isAbsolute, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { assertCleanText, assertNoEnvSecrets, loadArtifactPatterns } from './artifact-guard.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = resolve(HERE, '..');
const DROP_KEYS = new Set(['attachments', 'screenshots', 'video', 'trace', 'message', 'stdout', 'stderr', 'error', 'stack', 'snippet', 'errorContext', 'cookie', 'set-cookie', 'authorization']);
const TEXT_EXT = new Set(['.json', '.md', '.txt', '.log', '.html', '.htm', '.csv', '.yaml', '.yml']);

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--root') opts.root = argv[++i];
    else if (argv[i] === '--out') opts.out = argv[++i];
  }
  const root = opts.root ? resolve(FRONTEND_ROOT, opts.root) : resolve(FRONTEND_ROOT, 'test-results');
  const out = opts.out ? resolve(FRONTEND_ROOT, opts.out) : resolve(root, 'scrubbed');
  return { root, out };
}

function redactText(value, patterns) {
  return String(value)
    .replace(/(ha_(?:access|refresh|csrf)=)[^;\s"']+/gi, '$1[redacted]')
    .replace(/("(?:authorization|x-csrf-token|cookie|set-cookie)"\s*:\s*")[^"]*/gi, '$1[redacted]')
    .replace(/(authorization|x-csrf-token)\s*[:=]\s*[^\s"']+/gi, '$1=[redacted]')
    .replace(/Bearer\s+[A-Za-z0-9._~+/-]+=*/g, 'Bearer [redacted]')
    .replace(/([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})/g, '[redacted-email]')
    .replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, '[redacted-id]');
}

function scrubNode(node, patterns) {
  if (Array.isArray(node)) return node.map((v) => scrubNode(v, patterns));
  if (node && typeof node === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(node)) {
      if (DROP_KEYS.has(k)) continue;
      if (k === 'html' || k === 'failureSummary') continue;
      out[k] = scrubNode(v, patterns);
    }
    return out;
  }
  if (typeof node === 'string') return redactText(node, patterns);
  return node;
}

function walk(root, out, cb) {
  const outAbs = resolve(out);
  const rootAbs = resolve(root);
  const visit = (dir, depth) => {
    if (depth > 12) throw new Error('scrub: max depth exceeded');
    for (const name of readdirSync(dir).sort()) {
      const full = join(dir, name);
      if (resolve(full) === outAbs) continue;
      const st = lstatSync(full);
      if (st.isSymbolicLink()) continue;
      if (st.isDirectory()) { visit(full, depth + 1); continue; }
      if (!st.isFile()) continue;
      const rel = relative(rootAbs, full);
      if (/error-context\.md$/.test(name) || /test-failed-\d+\.(png|jpe?g|webm|zip)$/.test(name)) {
        rmSync(full, { force: true });
        continue;
      }
      if (!TEXT_EXT.has(extname(name).toLowerCase())) continue;
      cb(full, rel, depth);
    }
  };
  if (!existsSync(rootAbs)) return { processed: 0 };
  visit(rootAbs, 0);
  return { processed: true };
}

export function scrubArtifacts({ root, out }) {
  const patterns = loadArtifactPatterns();
  const outAbs = resolve(out);
  const rootAbs = resolve(root);
  const outRel = relative(rootAbs, outAbs);
  if (outRel.startsWith('..') || isAbsolute(outRel)) throw new Error('scrub: out must be inside root');
  if (!existsSync(rootAbs)) return { processed: 0 };
  let processed = 0;
  walk(rootAbs, outAbs, (full, rel) => {
    const raw = readFileSync(full, 'utf8');
    let scrubbed;
    if (extname(full).toLowerCase() === '.json') {
      let parsed;
      try { parsed = JSON.parse(raw); } catch { throw new Error(`scrub: invalid JSON file=${rel}`); }
      scrubbed = JSON.stringify(scrubNode(parsed, patterns), null, 2);
    } else {
      scrubbed = redactText(raw, patterns);
    }
    try {
      assertCleanText(scrubbed, { file: rel, patterns });
      assertNoEnvSecrets(scrubbed, process.env, rel);
    } catch (e) {
      throw new Error(`scrub failed closed: ${e.message}`);
    }
    const target = join(outAbs, rel);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, scrubbed);
    processed += 1;
  });
  return { processed, out: outAbs };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const { root, out } = parseArgs(process.argv.slice(2));
    const res = scrubArtifacts({ root, out });
    console.log(`Scrubbed ${res.processed} artifact(s) to ${res.out}`);
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
