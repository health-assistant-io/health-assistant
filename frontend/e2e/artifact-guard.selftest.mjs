#!/usr/bin/env node
import { mkdtempSync, mkdirSync, writeFileSync, symlinkSync, rmSync, chmodSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import {
  loadArtifactPatterns, scanText, assertCleanText, assertNoEnvSecrets, assertPathContained,
  assertCapturePathContained, assertDemoMode, scanDirectory, assertEvidenceDirScanned, assertNoSecretsInRecord,
} from './artifact-guard.mjs';

const failures = [];
const check = (name, fn) => { try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); } };
const expectThrow = (name, fn) => {
  let threw = false;
  try { fn(); } catch { threw = true; }
  if (!threw) failures.push(`${name}: expected failure but passed`);
};

const tmp = mkdtempSync(join(tmpdir(), 'w5-guard-selftest-'));
try {
  const patterns = loadArtifactPatterns();
  if (!patterns.length) failures.push('pattern set empty');
  // synthetic runtime-assembled vectors (never literal secrets in source)
  const syntheticBearer = 'Bear' + 'er ' + 'A'.repeat(24);
  const syntheticJwt = 'ey' + 'J' + 'a'.repeat(10) + '.' + 'b'.repeat(8);
  const syntheticEmail = 'demo' + '@' + 'example.test';
  const syntheticUuid = ['123e4567', 'e89b', '12d3', 'a456', '426614174000'].join('-');
  const syntheticCookie = 'ha_' + 'access=' + 'abc123xyz';
  for (const [label, text, id] of [
    ['bearer', syntheticBearer, 'bearer-token'],
    ['jwt', syntheticJwt, 'jwt-shape'],
    ['email', syntheticEmail, 'email-address'],
    ['uuid', syntheticUuid, 'uuid-or-ulid'],
    ['cookie', syntheticCookie, 'ha-cookie'],
  ]) {
    check(label, () => {
      const m = scanText(text, { file: 'fixture.json', patterns });
      if (!m.some((x) => x.id === id)) throw new Error(`missing ${id}`);
    });
    expectThrow(label + '-assert', () => assertCleanText(text, { file: 'fixture.json', patterns }));
  }
  // value-free error: no matched content echoed
  try {
    assertCleanText(syntheticBearer, { file: 'fixture.json', patterns });
    failures.push('value-free: expected throw');
  } catch (e) {
    if (e.message.includes('A'.repeat(8))) failures.push('value-free: matched value leaked');
  }
  check('clean-text', () => assertCleanText('plain documentation text without secrets', { file: 'ok.md', patterns }));
  const parent = process.env;
  const envVar = 'HA_SYSTEM_PASSWORD';
  const planted = { ...parent, [envVar]: 'planted-' + 'x'.repeat(16) };
  expectThrow('env-secret', () => assertNoEnvSecrets(`value=${planted[envVar]}`, planted, 'env.txt'));

  // path containment: unset/out-of-root/product-repo/symlink escape
  const root = join(tmp, 'evidence'); mkdirSync(root, { recursive: true });
  const outside = join(tmp, 'outside'); mkdirSync(outside, { recursive: true });
  const ok = join(root, 'capture.png');
  check('path-inside', () => assertPathContained(ok, root));
  expectThrow('path-unset', () => assertCapturePathContained('', root));
  expectThrow('path-outside', () => assertPathContained(join(outside, 'x.png'), root));
  expectThrow('path-product-repo', () => assertCapturePathContained(resolve('frontend/e2e/../../docs/x.png'), root));
  symlinkSync(outside, join(root, 'escape'));
  expectThrow('path-symlink-escape', () => assertPathContained(join(root, 'escape', 'x.png'), root));

  // demo mode / instance
  check('demo-ok', () => assertDemoMode({ demo_mode: true }, { instance: 'neuronection_health_demo' }));
  expectThrow('demo-false', () => assertDemoMode({ demo_mode: false }, { instance: 'neuronection_health_demo' }));
  expectThrow('demo-wrong-instance', () => assertDemoMode({ demo_mode: true }, { instance: 'neuronection_health' }));

  // directory scan: planted evidence file fails; clean file passes; symlink skipped/bounded
  const cleanDir = join(tmp, 'clean-evidence'); mkdirSync(cleanDir, { recursive: true });
  writeFileSync(join(cleanDir, 'manifest.json'), JSON.stringify({ status: 'ok', commit: '3dabdb364953743a23f0cd7bc58652f94bf81dfd' }));
  check('scan-clean', () => assertEvidenceDirScanned(cleanDir, { patterns, env: {}, requireFiles: true }));
  writeFileSync(join(cleanDir, 'leak.json'), JSON.stringify({ note: syntheticEmail }));
  expectThrow('scan-leak', () => assertEvidenceDirScanned(cleanDir, { patterns, env: {}, requireFiles: true }));
  rmSync(cleanDir, { recursive: true, force: true });
  check('record-clean', () => assertNoSecretsInRecord({ ok: 'text', count: 1 }, { patterns, env: {} }));
  expectThrow('record-leak', () => assertNoSecretsInRecord({ id: syntheticUuid }, { patterns, env: {} }));

  // non-regular/large tree fixtures
  const weird = join(tmp, 'weird'); mkdirSync(weird, { recursive: true });
  writeFileSync(join(weird, 'ok.md'), 'clean markdown');
  symlinkSync(join(weird, 'ok.md'), join(weird, 'link.md'));
  chmodSync(weird, 0o755);
  const res = scanDirectory(weird, { patterns, env: {} });
  if (res.skipped.length < 1) failures.push('symlink skip fixture failed');

  if (failures.length) {
    console.error('artifact-guard.selftest FAILED');
    for (const f of failures) console.error(' -', f);
    process.exit(1);
  }
  console.log('artifact-guard.selftest OK');
} finally {
  rmSync(tmp, { recursive: true, force: true });
}
