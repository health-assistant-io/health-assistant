#!/usr/bin/env node
/** Produce a PHI/cookie-free artifact copy from Playwright's JSON report. */
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const source = join(here, '..', 'test-results', 'ux-matrix.json');
const outDir = join(here, '..', 'test-results', 'scrubbed');
const target = join(outDir, 'ux-matrix.json');
if (!existsSync(source)) {
  console.log('No ux-matrix.json to scrub');
  process.exit(0);
}
mkdirSync(outDir, { recursive: true });
const raw = JSON.parse(readFileSync(source, 'utf8'));
const scrubText = (value) => typeof value === 'string'
  ? value
      .replace(/(ha_(?:access|refresh|csrf)=)[^;\s"']+/gi, '$1[redacted]')
      .replace(/("(?:authorization|x-csrf-token|cookie)"\s*:\s*")[^"]*/gi, '$1[redacted]')
      .replace(/(authorization|x-csrf-token)\s*[:=]\s*[^\s"']+/gi, '$1=[redacted]')
      .replace(/Bearer\s+[A-Za-z0-9._~+/-]+=*/g, 'Bearer [redacted]')
  : value;
const scrubNode = (node) => {
  if (Array.isArray(node)) return node.map(scrubNode);
  if (node && typeof node === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(node)) {
      if (['attachments', 'screenshots', 'video', 'trace', 'message', 'stdout', 'stderr', 'error', 'stack', 'snippet'].includes(k)) continue;
      out[k] = scrubNode(v);
    }
    return out;
  }
  return scrubText(node);
};
const scrubbed = scrubNode(raw);
const serialized = JSON.stringify(scrubbed, null, 2);
if (/'ha_(?:access|refresh|csrf)=[^'\s]/.test(serialized) || /"authorization"\s*:\s*"(?!\[redacted\])/i.test(serialized)) {
  console.error('Scrub assertion failed: residual credential shape found');
  process.exit(1);
}
writeFileSync(target, serialized);
console.log(`Scrubbed report written to ${target}`);
