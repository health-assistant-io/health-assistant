#!/usr/bin/env node
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, existsSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const HERE = resolve(fileURLToPath(import.meta.url), '..');
const FRONTEND_ROOT = resolve(HERE, '..');
const SCRIPT = resolve(HERE, 'scrub-artifacts.mjs');
const failures = [];
const tmp = mkdtempSync(join(tmpdir(), 'w5-scrub-selftest-'));
try {
  const root = join(tmp, 'test-results');
  mkdirSync(join(root, 'nested', 'deep'), { recursive: true });
  const bearer = ['Bear', 'er ', 'B'.repeat(20)].join('');
  const email = ['leak', '@', 'example.test'].join('');
  writeFileSync(join(root, 'ux-matrix.json'), JSON.stringify({
    suites: [{ title: 't', specs: [], stdout: [bearer], attachments: [{ name: 'x' }], meta: { email } }],
  }));
  writeFileSync(join(root, 'nested', 'deep', 'raw.json'), JSON.stringify({ cookie: ['ha_', 'access=', 'tok12345'].join('') }));
  writeFileSync(join(root, 'error-context.md'), 'page snapshot');
  writeFileSync(join(root, 'test-failed-1.png'), 'x');
  // symlink escape fixture
  const outside = join(tmp, 'outside'); mkdirSync(outside, { recursive: true });
  writeFileSync(join(outside, 'secret.json'), JSON.stringify({ bad: email }));
  symlinkSync(outside, join(root, 'escape-link'));

  const res = spawnSync(process.execPath, [SCRIPT, '--root', root, '--out', join(root, 'scrubbed')], { encoding: 'utf8' });
  if (res.status !== 0) failures.push(`scrub run failed: ${res.stderr}`);
  const outFile = join(root, 'scrubbed', 'ux-matrix.json');
  if (!existsSync(outFile)) failures.push('scrubbed/ux-matrix.json missing');
  else {
    const text = readFileSync(outFile, 'utf8');
    if (text.includes(bearer) || text.includes('attachments')) failures.push('scrub left forbidden values/keys');
  }
  if (existsSync(join(root, 'error-context.md'))) failures.push('error-context.md not deleted');
  if (existsSync(join(root, 'test-failed-1.png'))) failures.push('failure screenshot not deleted');

  // fail closed when scrubbed content still matches a credential shape (e.g. unsupported text shape)
  const badRoot = join(tmp, 'bad'); mkdirSync(badRoot, { recursive: true });
  writeFileSync(join(badRoot, 'notes.txt'), ['HA_SYSTEM_', 'PASSWORD=super-secret-value-123'].join(''));
  const bad = spawnSync(process.execPath, [SCRIPT, '--root', badRoot, '--out', join(badRoot, 'scrubbed')], { encoding: 'utf8' });
  if (bad.status === 0) failures.push('scrub did not fail closed on unsupported credential shape');
  if (/super-secret-value/.test(`${bad.stdout}${bad.stderr}`)) failures.push('scrub error leaked matched value');
  if (existsSync(join(badRoot, 'scrubbed', 'notes.txt'))) failures.push('scrub wrote output after failed scan');

  // no-arg cwd-independent invocation from repo root: writes frontend/test-results/scrubbed/ux-matrix.json
  const defaultReport = join(FRONTEND_ROOT, 'test-results', 'ux-matrix.json');
  const defaultScrubbed = join(FRONTEND_ROOT, 'test-results', 'scrubbed', 'ux-matrix.json');
  const hadDefault = existsSync(defaultReport);
  const backup = hadDefault ? readFileSync(defaultReport, 'utf8') : null;
  try {
    mkdirSync(join(FRONTEND_ROOT, 'test-results'), { recursive: true });
    writeFileSync(defaultReport, JSON.stringify({ suites: [{ title: 'ci', stdout: [bearer], meta: { ok: true } }] }));
    const repoRoot = resolve(FRONTEND_ROOT, '..');
    const r = spawnSync(process.execPath, ['frontend/e2e/scrub-artifacts.mjs'], { cwd: repoRoot, encoding: 'utf8' });
    if (r.status !== 0) failures.push(`no-arg scrub failed: ${r.stderr}`);
    if (!existsSync(defaultScrubbed)) failures.push('no-arg scrubbed output missing');
    else if (readFileSync(defaultScrubbed, 'utf8').includes(bearer)) failures.push('no-arg scrub left secret');
  } finally {
    rmSync(defaultScrubbed, { force: true });
    if (hadDefault) writeFileSync(defaultReport, backup); else rmSync(defaultReport, { force: true });
  }

  if (failures.length) {
    console.error('scrub-artifacts.selftest FAILED');
    for (const f of failures) console.error(' -', f);
    process.exit(1);
  }
  console.log('scrub-artifacts.selftest OK');
} finally {
  rmSync(tmp, { recursive: true, force: true });
}
