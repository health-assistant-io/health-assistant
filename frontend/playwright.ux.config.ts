import { defineConfig, devices } from '@playwright/test';
import { dirname, isAbsolute, relative, resolve } from 'node:path';

const baseURL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:5173';
const isCI = Boolean(process.env.CI);
const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const RESULTS_ROOT = resolve(HERE, 'test-results');

function resolveJsonOutput(): string {
  const raw = process.env.PLAYWRIGHT_JSON_OUTPUT_NAME || 'test-results/ux-matrix.json';
  if (isAbsolute(raw)) throw new Error('PLAYWRIGHT_JSON_OUTPUT_NAME must be frontend/test-results relative');
  if (raw.split(/[\\/]/).includes('..')) throw new Error('PLAYWRIGHT_JSON_OUTPUT_NAME must not contain ..');
  const abs = resolve(HERE, raw);
  const rel = relative(RESULTS_ROOT, abs);
  if (rel.startsWith('..') || isAbsolute(rel)) throw new Error('PLAYWRIGHT_JSON_OUTPUT_NAME must resolve inside frontend/test-results/');
  return raw;
}

export default defineConfig({
  testDir: './e2e',
  testMatch: /.*\.spec\.ts/,
  outputDir: 'test-results/raw',
  fullyParallel: true,
  forbidOnly: isCI,
  retries: 0,
  timeout: 60_000 * 11,
  expect: { timeout: 8_000 },
  workers: isCI ? 2 : undefined,
  reporter: [
    ['list'],
    ['json', { outputFile: resolveJsonOutput() }],
  ],
  metadata: {
    commitSha: process.env.W5_COMMIT_SHA ?? null,
    runNonce: process.env.W5_RUN_NONCE ?? null,
    closureMode: process.env.UX_CLOSURE_MODE === '1',
    measureMode: process.env.UX_W5_MEASURE === '1',
    mutateDisableDetector: process.env.UX_MUTATE_DISABLE_DETECTOR === '1',
    uxMode: process.env.UX_MATRIX_MODE ?? 'full',
  },
  use: {
    baseURL,
    trace: 'off',
    video: 'off',
    screenshot: 'off',
    serviceWorkers: 'block',
    actionTimeout: 10_000,
    navigationTimeout: 25_000,
    ...devices['Desktop Chrome'],
  },
});
