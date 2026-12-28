#!/usr/bin/env node
/**
 * Plan 0023 W1 — fail-closed negative selftest for the guarded capture path.
 *
 * Proves that the shared demo/synthetic guards refuse to run when
 * HA_CAPTURE_INSTANCE is missing or is not neuronection_health_demo, when the
 * server does not report demo_mode=true, or when the seeded synthetic dataset
 * marker (DEMO-####) is absent. Also pins the capture/config source guards so
 * the evidence path cannot silently lose its fail-closed checks.
 */
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { join, resolve, sep } from 'node:path';
import { tmpdir } from 'node:os';
import { AssertionError } from 'node:assert';

import {
  assertCapturePathContained,
  assertDemoMode,
  assertNoSecretsInRecord,
  loadArtifactPatterns,
} from './artifact-guard.mjs';

const HERE = resolve(new URL('.', import.meta.url).pathname);
const FRONTEND_ROOT = resolve(HERE, '..');
const CAPTURE_SOURCE = resolve(HERE, 'capture-w1.capture.ts');
const CONFIG_SOURCE = resolve(HERE, '..', 'playwright.w1-capture.config.ts');
const DEMO_INSTANCE = 'neuronection_health_demo';
const SYNTHETIC_MARKER = /^DEMO-\d+$/;
const EXPECTED_EVIDENCE_REL = '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w1-2026-12-28';

const failures = [];
const check = (name, fn) => {
  try {
    fn();
  } catch (error) {
    failures.push(`${name}: ${error.message}`);
  }
};
const expectThrow = (name, fn, pattern) => {
  let error = null;
  try {
    fn();
  } catch (caught) {
    error = caught;
  }
  if (!error) {
    failures.push(`${name}: expected failure but passed`);
    return;
  }
  if (pattern && !pattern.test(error.message)) {
    failures.push(`${name}: expected /${pattern.source}/, got ${error.message}`);
  }
};

export function assertW1CaptureInstance(env = process.env) {
  const instance = String(env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (instance !== DEMO_INSTANCE) {
    throw new Error('capture-w1: HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  }
  return instance;
}

export function assertW1SyntheticDataset(patients, env = process.env) {
  const instance = assertW1CaptureInstance(env);
  const items = Array.isArray(patients) ? patients : patients?.items ?? [];
  const marker = items.find((p) => typeof p?.mrn === 'string' && SYNTHETIC_MARKER.test(p.mrn));
  if (!marker) {
    throw new Error('capture-w1: seeded synthetic dataset marker (DEMO-####) not found');
  }
  return { instance, synthetic: true, datasetMarker: 'DEMO-####' };
}

function runSelftest() {
  // Missing / non-demo HA_CAPTURE_INSTANCE fails closed.
  expectThrow('env-missing', () => assertW1CaptureInstance({}), /HA_CAPTURE_INSTANCE/);
  expectThrow('env-non-demo', () => assertW1CaptureInstance({ HA_CAPTURE_INSTANCE: 'neuronection_health_prod' }), /HA_CAPTURE_INSTANCE/);
  check('env-demo', () => {
    if (assertW1CaptureInstance({ HA_CAPTURE_INSTANCE: DEMO_INSTANCE }) !== DEMO_INSTANCE) {
      throw new Error('expected demo instance');
    }
  });

  // Shared artifact-guard demo checks.
  expectThrow('demo-instance-missing', () => assertDemoMode({ demo_mode: true }, { env: {} }), /instance/);
  expectThrow('demo-instance-wrong', () => assertDemoMode({ demo_mode: true }, { instance: 'neuronection_health' }), /instance/);
  expectThrow('demo-mode-false', () => assertDemoMode({ demo_mode: false }, { instance: DEMO_INSTANCE }), /demo_mode=true/);
  check('demo-mode-ok', () => assertDemoMode({ demo_mode: true }, { instance: DEMO_INSTANCE }));

  // Seeded synthetic dataset marker.
  expectThrow(
    'dataset-missing',
    () => assertW1SyntheticDataset([], { HA_CAPTURE_INSTANCE: DEMO_INSTANCE }),
    /synthetic dataset marker/,
  );
  expectThrow(
    'dataset-non-synthetic',
    () => assertW1SyntheticDataset([{ mrn: 'REAL-0001' }], { HA_CAPTURE_INSTANCE: DEMO_INSTANCE }),
    /synthetic dataset marker/,
  );
  check('dataset-demo', () => {
    assertW1SyntheticDataset(
      [{ mrn: 'DEMO-0001' }, { mrn: 'DEMO-0002' }],
      { HA_CAPTURE_INSTANCE: DEMO_INSTANCE },
    );
  });

  // No secrets/network/console/token dumps in the manifest record.
  const patterns = loadArtifactPatterns();
  check('manifest-clean', () => assertNoSecretsInRecord(
    {
      spec: 'capture-w1.capture.ts',
      dataset: { instance: DEMO_INSTANCE, synthetic: true, demoMode: true, marker: 'DEMO-####' },
      maskedFields: ['patient.name', 'patient.mrn', 'patient.birth_date', 'patient.age'],
      viewports: [390, 768, 1366, 1920, 2560],
      themes: ['light', 'dark'],
      scenes: ['header', 'drawer', 'wizard', 'patient-compact', 'popup'],
    },
    { file: 'manifest.json', patterns, env: {} },
  ));

  // Source guards pinned in the real capture script/config.
  const capture = readFileSync(CAPTURE_SOURCE, 'utf8');
  const config = readFileSync(CONFIG_SOURCE, 'utf8');
  for (const [name, source] of [['capture', capture], ['config', config]]) {
    for (const needle of ['HA_CAPTURE_INSTANCE', DEMO_INSTANCE]) {
      if (!source.includes(needle)) failures.push(`${name}: missing ${needle}`);
    }
  }
  for (const needle of ['assertDemoMode', 'DEMO-', 'maskedFields', 'dataset', 'assertW1Synthetic']) {
    if (!capture.includes(needle)) failures.push(`capture: missing ${needle}`);
  }
  if (!capture.includes(`'${EXPECTED_EVIDENCE_REL}'`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT must use ../../../dev/... relative path');
  }
  if (capture.includes(`'../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w1-2026-12-28'`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT must not use ../../dev (stray health-assistant/dev)');
  }
  if (!capture.includes('patient.age')) {
    failures.push('capture: patient.age must be included in maskedFields');
  }
  if (!capture.includes('MASK_REQUIRED_SCENES')) {
    failures.push('capture: scene-level patient masking requirement missing');
  }
  const resolvedEvidence = resolve(FRONTEND_ROOT, EXPECTED_EVIDENCE_REL);
  if (resolvedEvidence.includes(`${sep}health-assistant${sep}dev${sep}`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT resolves inside health-assistant/dev');
  }
  if (!resolvedEvidence.includes(`${sep}dev${sep}projects${sep}health-assistant${sep}plans${sep}evidence${sep}ux-2026-12-22${sep}0023-w1-2026-12-28`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT does not resolve into the family dev evidence directory');
  }
  if (/console\.(?:log|error)\(.*patient/i.test(capture)) failures.push('capture: patient value logging found');
  if (/storageState\s*:/.test(config)) failures.push('config: storageState dump found');

  // assertCapturePathContained direct selftest: allowed, escaping, product-repo
  // absolute target and symlink escape all fail closed; temp dir cleaned up.
  let tempRoot = null;
  try {
    tempRoot = mkdtempSync(join(tmpdir(), 'w1-capture-selftest-'));
    const realTempRoot = realpathSync(tempRoot);
    const allowedRoot = join(realTempRoot, 'root');
    const capturesDir = join(allowedRoot, 'captures');
    mkdirSync(capturesDir, { recursive: true });
    const realCapturesDir = realpathSync(capturesDir);
    writeFileSync(join(capturesDir, '.keep'), 'ok', 'utf8');
    check('path-allowed', () => {
      const out = assertCapturePathContained(join(capturesDir, 'shell.png'), allowedRoot);
      if (out !== join(realCapturesDir, 'shell.png')) {
        throw new Error(`unexpected resolved path ${out}`);
      }
    });
    expectThrow(
      'path-escape-relative',
      () => assertCapturePathContained(join(allowedRoot, '..', 'escape.png'), allowedRoot),
      /outside allowed root|escapes allowed root/,
    );
    expectThrow(
      'path-product-repo-absolute',
      () => assertCapturePathContained(join(FRONTEND_ROOT, 'dist', 'escape.png'), allowedRoot),
      /outside allowed root|forbidden product repo|escapes allowed root/,
    );
    const outsideDir = join(realTempRoot, 'outside');
    mkdirSync(outsideDir, { recursive: true });
    writeFileSync(join(outsideDir, 'escape.png'), 'x', 'utf8');
    const linkPath = join(allowedRoot, 'escape-link');
    symlinkSync(outsideDir, linkPath, 'dir');
    expectThrow(
      'path-symlink-escape',
      () => assertCapturePathContained(join(linkPath, 'escape.png'), allowedRoot),
      /symlink|outside allowed root|escapes allowed root/,
    );
  } catch (error) {
    failures.push(`path-containment setup: ${error.message}`);
  } finally {
    if (tempRoot) rmSync(tempRoot, { recursive: true, force: true });
  }

  if (failures.length) {
    console.error('capture-w1.selftest FAILED');
    for (const failure of failures) console.error(' -', failure);
    process.exit(1);
  }
  console.log('capture-w1.selftest OK');
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : '';
if (invokedPath === resolve(new URL(import.meta.url).pathname)) {
  try {
    runSelftest();
  } catch (error) {
    if (error instanceof AssertionError) throw error;
    console.error('capture-w1.selftest FAILED:', error.message);
    process.exit(1);
  }
}
