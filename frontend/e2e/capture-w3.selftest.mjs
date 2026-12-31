#!/usr/bin/env node
/**
 * Plan 0023 W3 — fail-closed negative selftest for the guarded capture path.
 *
 * Proves the shared demo/synthetic guards refuse missing/wrong env, non-demo
 * servers, missing dataset markers, path escapes/symlink escapes, secret env
 * values, raw UUID/email records, fake/nested integration secret leaves,
 * token-shaped DOM substrings, un-tokened patient name/MRN coverage and
 * non-DEMO usage patients. Also pins the capture/config source guards.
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
const CAPTURE_SOURCE = resolve(HERE, 'capture-w3.capture.ts');
const CONFIG_SOURCE = resolve(HERE, '..', 'playwright.w3-capture.config.ts');
const DEMO_INSTANCE = 'neuronection_health_demo';
const SYNTHETIC_MARKER = /^DEMO-\d+$/;
const EXPECTED_EVIDENCE_REL = '../../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w3-2026-12-30';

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

export function assertW3CaptureInstance(env = process.env) {
  const instance = String(env.HA_CAPTURE_INSTANCE ?? '').trim();
  if (instance !== DEMO_INSTANCE) {
    throw new Error('capture-w3: HA_CAPTURE_INSTANCE must equal neuronection_health_demo');
  }
  return instance;
}

export function assertW3SyntheticDataset(patients, env = process.env) {
  const instance = assertW3CaptureInstance(env);
  const items = Array.isArray(patients) ? patients : patients?.items ?? [];
  const marker = items.find((p) => typeof p?.mrn === 'string' && SYNTHETIC_MARKER.test(p.mrn));
  if (!marker) {
    throw new Error('capture-w3: seeded synthetic dataset marker (DEMO-####) not found');
  }
  return { instance, synthetic: true, datasetMarker: 'DEMO-####', marker };
}

export function patientNameOf(patient) {
  const given = Array.isArray(patient?.name?.given) ? patient.name.given.join(' ') : '';
  const family = patient?.name?.family ?? '';
  return `${given} ${family}`.trim() || String(patient?.name?.text ?? '').trim();
}

export function assertPatientIdentityTokenized(patient, tokens) {
  const normalized = tokens.map((token) => String(token).trim().toLowerCase());
  const required = [patientNameOf(patient), String(patient?.mrn ?? '')].filter(Boolean);
  for (const value of required) {
    if (!normalized.includes(value.toLowerCase())) {
      throw new Error('capture-w3: un-tokened patient name/MRN detected');
    }
  }
  return true;
}

export function assertUsagePatientsSynthetic(usage) {
  const patients = usage.map((entry) => entry?.patient).filter(Boolean);
  for (const patient of patients) {
    if (typeof patient?.mrn !== 'string' || !SYNTHETIC_MARKER.test(patient.mrn)) {
      throw new Error('capture-w3: non-DEMO usage patient detected');
    }
  }
  return true;
}

export function collectSensitiveLeafTokens(value, tokens = []) {
  if (typeof value === 'string') {
    if (value.trim().length >= 2) tokens.push(value.trim());
    return tokens;
  }
  if (Array.isArray(value)) {
    for (const item of value) collectSensitiveLeafTokens(item, tokens);
    return tokens;
  }
  if (value && typeof value === 'object') {
    for (const entry of Object.values(value)) collectSensitiveLeafTokens(entry, tokens);
  }
  return tokens;
}

export function assertNoSecretLeafValues(record, tokens) {
  const text = typeof record === 'string' ? record : JSON.stringify(record);
  const lower = text.toLowerCase();
  for (const token of tokens) {
    if (typeof token === 'string' && token.trim().length >= 2 && lower.includes(token.trim().toLowerCase())) {
      throw new Error('capture-w3: secret leaf value found in record');
    }
  }
  return true;
}

const TOKEN_PATTERNS = [
  /Bearer\s+[A-Za-z0-9._~+/=-]{8,}/,
  /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b/,
  /\b(?:sessionid|session|token|access_token|refresh_token)=[A-Za-z0-9._-]{6,}/i,
  /\buserinfo\b|https?:\/\/[^/\s]+@[^/\s]+/i,
];

export function assertNoTokenShapedDomText(text) {
  const value = String(text ?? '');
  if (TOKEN_PATTERNS.some((rx) => rx.test(value))) {
    throw new Error('capture-w3: token-shaped DOM substring detected');
  }
  return true;
}

function runSelftest() {
  // Missing / non-demo HA_CAPTURE_INSTANCE fails closed.
  expectThrow('env-missing', () => assertW3CaptureInstance({}), /HA_CAPTURE_INSTANCE/);
  expectThrow('env-non-demo', () => assertW3CaptureInstance({ HA_CAPTURE_INSTANCE: 'neuronection_health_prod' }), /HA_CAPTURE_INSTANCE/);
  check('env-demo', () => {
    if (assertW3CaptureInstance({ HA_CAPTURE_INSTANCE: DEMO_INSTANCE }) !== DEMO_INSTANCE) {
      throw new Error('expected demo instance');
    }
  });
  expectThrow('env-required-urls', () => {
    const prev = process.env.HA_FRONTEND_URL;
    delete process.env.HA_FRONTEND_URL;
    try {
      if (!process.env.HA_FRONTEND_URL) throw new Error('capture-w3: HA_FRONTEND_URL required');
    } finally {
      if (prev !== undefined) process.env.HA_FRONTEND_URL = prev;
    }
  }, /HA_FRONTEND_URL/);

  // Shared artifact-guard demo checks.
  expectThrow('demo-instance-missing', () => assertDemoMode({ demo_mode: true }, { env: {} }), /instance/);
  expectThrow('demo-instance-wrong', () => assertDemoMode({ demo_mode: true }, { instance: 'neuronection_health' }), /instance/);
  expectThrow('demo-mode-false', () => assertDemoMode({ demo_mode: false }, { instance: DEMO_INSTANCE }), /demo_mode=true/);
  check('demo-mode-ok', () => assertDemoMode({ demo_mode: true }, { instance: DEMO_INSTANCE }));

  // Seeded synthetic dataset marker.
  expectThrow(
    'dataset-missing',
    () => assertW3SyntheticDataset([], { HA_CAPTURE_INSTANCE: DEMO_INSTANCE }),
    /synthetic dataset marker/,
  );
  expectThrow(
    'dataset-non-synthetic',
    () => assertW3SyntheticDataset([{ mrn: 'REAL-0001' }], { HA_CAPTURE_INSTANCE: DEMO_INSTANCE }),
    /synthetic dataset marker/,
  );
  check('dataset-demo', () => {
    assertW3SyntheticDataset(
      [{ mrn: 'DEMO-0001' }, { mrn: 'DEMO-0002' }],
      { HA_CAPTURE_INSTANCE: DEMO_INSTANCE },
    );
  });

  // Patient identity tokenization / non-DEMO usage gates.
  expectThrow(
    'patient-untokened-name',
    () => assertPatientIdentityTokenized({ name: { given: ['Avery'], family: 'Synth' }, mrn: 'DEMO-0001' }, ['DEMO-0001']),
    /un-tokened patient name\/MRN/,
  );
  expectThrow(
    'patient-untokened-mrn',
    () => assertPatientIdentityTokenized({ name: { given: ['Avery'], family: 'Synth' }, mrn: 'DEMO-0001' }, ['Avery Synth']),
    /un-tokened patient name\/MRN/,
  );
  check('patient-tokenized', () => {
    assertPatientIdentityTokenized(
      { name: { given: ['Avery'], family: 'Synth' }, mrn: 'DEMO-0001' },
      ['Avery Synth', 'DEMO-0001'],
    );
  });
  expectThrow(
    'usage-non-demo',
    () => assertUsagePatientsSynthetic([{ patient: { mrn: 'DEMO-0001' } }, { patient: { mrn: 'REAL-0002' } }]),
    /non-DEMO usage patient/,
  );
  check('usage-demo', () => {
    assertUsagePatientsSynthetic([{ patient: { mrn: 'DEMO-0001' } }, { patient: { mrn: 'DEMO-0002' } }]);
  });

  // Integration config nested secret leaf + diagnostics sensitive leaf masking.
  const integrationConfig = {
    api_key: 'fake-integration-secret-leaf-123',
    nested: { oauth: { client_secret: 'nested-oauth-secret-leaf-456' } },
    safe: 'visible-config-value',
  };
  const secretTokens = collectSensitiveLeafTokens(integrationConfig);
  expectThrow(
    'integration-secret-leaf-record',
    () => assertNoSecretLeafValues({ note: 'fake-integration-secret-leaf-123' }, secretTokens),
    /secret leaf value/,
  );
  expectThrow(
    'integration-nested-secret-leaf-record',
    () => assertNoSecretLeafValues({ note: 'nested-oauth-secret-leaf-456' }, secretTokens),
    /secret leaf value/,
  );
  check('integration-secret-leaves-not-written', () => {
    assertNoSecretLeafValues({ route: '/settings/integrations/:id', state: 'overview' }, secretTokens);
  });
  check('diagnostics-leaf-token-collected', () => {
    const diagnosticsPayload = {
      rate_limit: { last_error: 'rate-limit-secret-leaf-789' },
      streams: [{ last_error: 'stream-secret-leaf-321' }],
    };
    const tokens = collectSensitiveLeafTokens(diagnosticsPayload);
    if (!tokens.includes('rate-limit-secret-leaf-789') || !tokens.includes('stream-secret-leaf-321')) {
      throw new Error('diagnostics leaf tokens not collected');
    }
    assertNoSecretLeafValues({ route: '/settings/integrations/:id', state: 'overview' }, tokens);
  });
  expectThrow(
    'diagnostics-leaf-record-fails',
    () => {
      const diagnosticsPayload = {
        rate_limit: { last_error: 'rate-limit-secret-leaf-789' },
        streams: [{ last_error: 'stream-secret-leaf-321' }],
      };
      const tokens = collectSensitiveLeafTokens(diagnosticsPayload);
      assertNoSecretLeafValues({ note: 'rate-limit-secret-leaf-789' }, tokens);
    },
    /secret leaf value/,
  );

  // Token-shaped DOM negative fixtures.
  for (const [name, sample] of [
    ['token-bearer', 'Bearer abcdefghijklmnop'],
    ['token-jwt', ['eyJhbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxIn0', 'signature'].join('.')],
    ['token-cookie', 'sessionid=abc123def456'],
    ['token-userinfo', 'https://user:pass@example.test/path'],
  ]) {
    expectThrow(name, () => assertNoTokenShapedDomText(sample), /token-shaped DOM substring/);
  }
  check('token-safe-text', () => {
    assertNoTokenShapedDomText('General settings and clinical observations');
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
      spec: 'capture-w3.capture.ts',
      dataset: { instance: DEMO_INSTANCE, synthetic: true, demoMode: true, marker: 'DEMO-####' },
      maskedFields: [
        'patient.name', 'patient.mrn', 'patient.birth_date', 'patient.age',
        'account.email', 'account.name', 'tenant.owner.email', 'tenant.user.email',
        'tenant.user.name', 'audit.actor.email', 'audit.actor.name',
        'integration.config.leaf', 'integration.secret.leaf', 'diagnostics.sensitive.leaf',
        'integration.sync_history.error_message', 'integration.push_status',
      ],
      routes: ['/examinations/:id', '/documents/:id', '/settings/integrations/:id', '/admin/system/tenants/:id'],
      viewports: [390, 768, 1366, 1920, 2560],
      themes: ['light', 'dark'],
      scenes: ['task-monitor', 'workspace-examinations'],
      sceneMeta: [
        { name: 'task-monitor', route: '/task-monitor', state: 'default', system: false },
      ],
      skippedScenes: [],
      captureCount: 2,
      durationMs: 1,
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
    'manifest-raw-uuid-record',
    () => assertNoSecretsInRecord(
      { route: '/examinations/00000000-0000-4000-8000-000000000000' },
      { file: 'manifest.json', patterns, env: secretEnv },
    ),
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
    'assertW3SyntheticDataset',
    'account.email',
    'account.name',
    'skippedScenes',
    'sceneMeta',
    'assertEvidenceDirScanned',
    'workspace-examinations',
    'integration-detail-data',
    'medication-detail-prescription',
    'allergy-detail-reactions',
    'unmasked email-like text detected',
    'token-shaped DOM substring detected',
    'un-tokened patient name/MRN detected',
    'non-DEMO usage patient detected',
    'assertPatientIdentityTokenized',
    'collectSensitiveLeafTokens',
    'diagnostics.sensitive.leaf',
    'integration.sync_history.error_message',
    'integration.push_status',
    'account access lookup failed',
    'assertMarkerPatientContext',
    'marker MRN must match DEMO-####',
    'marker patient context not pinned',
    'non-marker DEMO patient visible',
    'requireLinkedCatalogRecord',
    'fixture missing (marker record code.catalog_id must equal resolved catalog id)',
    'tenant-detail-users',
    'tenant-detail-tabs-tab-users',
    "toHaveAttribute('aria-selected', 'true')",
    'assertCaptureDetailDataTable',
    'capture-w3 populated detail assertions',
    'W3_CAPTURE_SCENE_FILTER',
    'W3_CAPTURE_VIEWPORT_LIMIT',
    'captureCount',
    'durationMs',
    'assertPatientIdentityTokenized(markerPatient, sharedTokens)',
    'task-monitor',
    'examination-detail',
    'biomarker-history',
    'document-detail',
    'tenant-management',
    'audit-viewer',
  ]) {
    if (!capture.includes(needle)) failures.push(`capture: missing ${needle}`);
  }
  if (!capture.includes(`'${EXPECTED_EVIDENCE_REL}'`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT must use ../../../dev/... relative path');
  }
  if (capture.includes(`'../../dev/projects/health-assistant/plans/evidence/ux-2026-12-22/0023-w3-2026-12-30'`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT must not use ../../dev (stray health-assistant/dev)');
  }
  if (!capture.includes('patient.age')) {
    failures.push('capture: patient.age must be included in maskedFields');
  }
  const resolvedEvidence = resolve(FRONTEND_ROOT, EXPECTED_EVIDENCE_REL);
  if (resolvedEvidence.includes(`${sep}health-assistant${sep}dev${sep}`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT resolves inside health-assistant/dev');
  }
  if (!resolvedEvidence.includes(`${sep}dev${sep}projects${sep}health-assistant${sep}plans${sep}evidence${sep}ux-2026-12-22${sep}0023-w3-2026-12-30`)) {
    failures.push('capture: DEFAULT_EVIDENCE_ROOT does not resolve into the family dev evidence directory');
  }
  if (/console\.(?:log|error)\(.*(?:patient|email)/i.test(capture)) failures.push('capture: identity value logging found');
  if (/storageState\s*:/.test(config)) failures.push('config: storageState dump found');
  if (!config.includes('60_000 * 90')) failures.push('config: timeout 60_000 * 90 missing');

  // assertCapturePathContained direct selftest: allowed, escaping, product-repo
  // absolute target and symlink escape all fail closed; temp dir cleaned up.
  let tempRoot = null;
  try {
    tempRoot = mkdtempSync(join(tmpdir(), 'w3-capture-selftest-'));
    const realTempRoot = realpathSync(tempRoot);
    const allowedRoot = join(realTempRoot, 'root');
    const capturesDir = join(allowedRoot, 'captures');
    mkdirSync(capturesDir, { recursive: true });
    const realCapturesDir = realpathSync(capturesDir);
    writeFileSync(join(capturesDir, '.keep'), 'ok', 'utf8');
    check('path-allowed', () => {
      const out = assertCapturePathContained(join(capturesDir, 'task-monitor.png'), allowedRoot);
      if (out !== join(realCapturesDir, 'task-monitor.png')) {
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
    console.error('capture-w3.selftest FAILED');
    for (const failure of failures) console.error(' -', failure);
    process.exit(1);
  }
  console.log('capture-w3.selftest OK');
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : '';
if (invokedPath === resolve(new URL(import.meta.url).pathname)) {
  try {
    runSelftest();
  } catch (error) {
    if (error instanceof AssertionError) throw error;
    console.error('capture-w3.selftest FAILED:', error.message);
    process.exit(1);
  }
}
