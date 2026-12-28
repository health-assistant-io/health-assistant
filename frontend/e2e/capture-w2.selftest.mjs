#!/usr/bin/env node
/**
 * Plan 0023 W2 — fail-closed negative selftest for the guarded capture path.
 *
 * Proves that the shared demo/synthetic guards refuse to run when
 * HA_CAPTURE_INSTANCE is missing or is not neuronection_health_demo, when the
 * server does not report demo_mode=true, when the seeded synthetic dataset
 * marker (DEMO-####) is absent, and when secret-bearing W2 env values or
 * email/UUID patterns appear in records. Also pins the capture/config source
 * guards so the evidence path cannot silently lose its fail-closed checks.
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
const CAPTURE_SOURCE = resolve(HERE, 'capture-w2.capture.ts');
const CONFIG_SOURCE = resolve(HERE, '..', 'playwright.w2-capture.config.ts');
const DEMO_INSTANCE = 'neuronection_health_demo';
const SYNTHETIC_MARKER = /^DEMO-\d+$/;
const EXPECTED_EVIDENCE_REL = '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w2-2026-12-28';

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

export function assertW2CaptureInstance(env = process.env) {
  const instance = String(env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (instance !== DEMO_INSTANCE) {
    throw new Error('capture-w2: HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  }
  return instance;
}

export function assertW2SyntheticDataset(patients, env = process.env) {
  const instance = assertW2CaptureInstance(env);
  const items = Array.isArray(patients) ? patients : patients?.items ?? [];
  const marker = items.find((p) => typeof p?.mrn === 'string' && SYNTHETIC_MARKER.test(p.mrn));
  if (!marker) {
    throw new Error('capture-w2: seeded synthetic dataset marker (DEMO-####) not found');
  }
  return { instance, synthetic: true, datasetMarker: 'DEMO-####' };
}

function runSelftest() {
  // Missing / non-demo HA_CAPTURE_INSTANCE fails closed.
  expectThrow('env-missing', () => assertW2CaptureInstance({}), /HA_CAPTURE_INSTANCE/);
  expectThrow('env-non-demo', () => assertW2CaptureInstance({ HA_CAPTURE_INSTANCE: 'neuronection_health_prod' }), /HA_CAPTURE_INSTANCE/);
  check('env-demo', () => {
    if (assertW2CaptureInstance({ HA_CAPTURE_INSTANCE: DEMO_INSTANCE }) !== DEMO_INSTANCE) {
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
    () => assertW2SyntheticDataset([], { HA_CAPTURE_INSTANCE: DEMO_INSTANCE }),
    /synthetic dataset marker/,
  );
  expectThrow(
    'dataset-non-synthetic',
    () => assertW2SyntheticDataset([{ mrn: 'REAL-0001' }], { HA_CAPTURE_INSTANCE: DEMO_INSTANCE }),
    /synthetic dataset marker/,
  );
  check('dataset-demo', () => {
    assertW2SyntheticDataset(
      [{ mrn: 'DEMO-0001' }, { mrn: 'DEMO-0002' }],
      { HA_CAPTURE_INSTANCE: DEMO_INSTANCE },
    );
  });

  // No secrets/email/UUID/cleartext tokens in manifest/provenance records.
  const patterns = loadArtifactPatterns();
  const secretEnv = {
    HA_DEMO_EMAIL: 'demo@example.test',
    HA_DEMO_PASSWORD: 'S3cretDemoPass',
    HA_SYSTEM_EMAIL: 'sys@example.test',
    HA_SYSTEM_PASSWORD: 'S3cretSystemPass',
    HA_SYSTEM_TOTP_SECRET: 'JBSWY3DPEHPK3PXP',
    HA_FRONTEND_URL: 'http://127.0.0.1:3011',
    HA_CAPTURE_INSTANCE: DEMO_INSTANCE,
  };
  check('manifest-clean', () => assertNoSecretsInRecord(
    {
      spec: 'capture-w2.capture.ts',
      dataset: { instance: DEMO_INSTANCE, synthetic: true, demoMode: true, marker: 'DEMO-####' },
      maskedFields: [
        'patient.name', 'patient.mrn', 'patient.birth_date', 'patient.age',
        'account.email', 'account.name',
      ],
      viewports: [390, 768, 1366, 1920, 2560],
      themes: ['light', 'dark'],
      scenes: ['nav-care-directory', 'drawer-care-directory', 'admin-tenant-audit-active', 'admin-system-tenants-active'],
      sceneMeta: [
        { name: 'nav-care-directory', route: '/patients', state: 'care-directory-expanded', bounds: { minWidth: 1024 }, system: false },
        { name: 'drawer-care-directory', route: '/patients', state: 'drawer-open', bounds: { maxWidth: 1023 }, system: false },
      ],
      skippedScenes: [
        { scene: 'nav-care-directory', route: '/patients', state: 'care-directory-expanded', viewport: 'phone-390', theme: 'light', reason: 'bounds' },
      ],
      frontendUrlAllowedValue: secretEnv.HA_FRONTEND_URL,
    },
    { file: 'manifest.json', patterns, env: secretEnv },
  ));
  expectThrow(
    'manifest-email-pattern',
    () => assertNoSecretsInRecord({ note: 'demo@example.test' }, { file: 'manifest.json', patterns, env: secretEnv }),
    /artifact-guard: pattern=/,
  );
  expectThrow(
    'manifest-secret-value',
    () => assertNoSecretsInRecord({ note: 'S3cretDemoPass' }, { file: 'manifest.json', patterns, env: secretEnv }),
    /pattern=env-secret/,
  );
  expectThrow(
    'manifest-totp-value',
    () => assertNoSecretsInRecord({ note: 'JBSWY3DPEHPK3PXP' }, { file: 'manifest.json', patterns, env: secretEnv }),
    /pattern=env-secret/,
  );

  // Source guards pinned in the real capture script/config.
  const capture = readFileSync(CAPTURE_SOURCE, 'utf8');
  const config = readFileSync(CONFIG_SOURCE, 'utf8');
  for (const [name, source] of [['capture', capture], ['config', config]]) {
    for (const needle of ['HA_CAPTURE_INSTANCE', DEMO_INSTANCE]) {
      if (!source.includes(needle)) failures.push(`${name}: missing ${needle}`);
    }
  }
  for (const needle of [
    'assertDemoMode',
    'DEMO-',
    'maskedFields',
    'dataset',
    'assertW2Synthetic',
    'account.email',
    'account.name',
    'skippedScenes',
    'MASK_REQUIRED_SCENES',
    'assertEvidenceDirScanned',
    'sceneMeta',
    'care-directory-expanded',
    'drawer-open',
    'audit-active',
    'tenants-active',
    'unmasked email-like text detected',
  ]) {
    if (!capture.includes(needle)) failures.push(`capture: missing ${needle}`);
  }
  if (!capture.includes(`'${EXPECTED_EVIDENCE_REL}'`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT must use ../../../dev/... relative path');
  }
  if (capture.includes(`'../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w2-2026-12-28'`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT must not use ../../dev (stray health-assistant/dev)');
  }
  if (!capture.includes('patient.age')) {
    failures.push('capture: patient.age must be included in maskedFields');
  }
  const resolvedEvidence = resolve(FRONTEND_ROOT, EXPECTED_EVIDENCE_REL);
  if (resolvedEvidence.includes(`${sep}health-assistant${sep}dev${sep}`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT resolves inside health-assistant/dev');
  }
  if (!resolvedEvidence.includes(`${sep}dev${sep}projects${sep}health-assistant${sep}plans${sep}evidence${sep}ux-2026-12-22${sep}0023-w2-2026-12-28`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT does not resolve into the family dev evidence directory');
  }
  if (/console\.(?:log|error)\(.*(?:patient|email)/i.test(capture)) failures.push('capture: identity value logging found');
  if (/storageState\s*:/.test(config)) failures.push('config: storageState dump found');

  // assertCapturePathContained direct selftest: allowed, escaping, product-repo
  // absolute target and symlink escape all fail closed; temp dir cleaned up.
  let tempRoot = null;
  try {
    tempRoot = mkdtempSync(join(tmpdir(), 'w2-capture-selftest-'));
    const realTempRoot = realpathSync(tempRoot);
    const allowedRoot = join(realTempRoot, 'root');
    const capturesDir = join(allowedRoot, 'captures');
    mkdirSync(capturesDir, { recursive: true });
    const realCapturesDir = realpathSync(capturesDir);
    writeFileSync(join(capturesDir, '.keep'), 'ok', 'utf8');
    check('path-allowed', () => {
      const out = assertCapturePathContained(join(capturesDir, 'nav.png'), allowedRoot);
      if (out !== join(realCapturesDir, 'nav.png')) {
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
    console.error('capture-w2.selftest FAILED');
    for (const failure of failures) console.error(' -', failure);
    process.exit(1);
  }
  console.log('capture-w2.selftest OK');
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : '';
if (invokedPath === resolve(new URL(import.meta.url).pathname)) {
  try {
    runSelftest();
  } catch (error) {
    if (error instanceof AssertionError) throw error;
    console.error('capture-w2.selftest FAILED:', error.message);
    process.exit(1);
  }
}
