import { defineConfig, devices } from '@playwright/test';
import { dirname, isAbsolute, relative, resolve } from 'node:path';

const baseURL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:5173';
const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const RESULTS_ROOT = resolve(HERE, 'test-results');

function resolveJsonOutput(): string {
  const raw = process.env.PLAYWRIGHT_JSON_OUTPUT_NAME || 'test-results/ux-popup.json';
  if (isAbsolute(raw)) throw new Error('PLAYWRIGHT_JSON_OUTPUT_NAME must be frontend/test-results relative');
  if (raw.split(/[\\/]/).includes('..')) throw new Error('PLAYWRIGHT_JSON_OUTPUT_NAME must not contain ..');
  const abs = resolve(HERE, raw);
  const rel = relative(RESULTS_ROOT, abs);
  if (rel.startsWith('..') || isAbsolute(rel)) throw new Error('PLAYWRIGHT_JSON_OUTPUT_NAME must resolve inside frontend/test-results/');
  return raw;
}

export default defineConfig({
  testDir: './e2e',
  testMatch: /popup-layering\.spec\.ts/,
  timeout: 420_000,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [
    ['list'],
    ['json', { outputFile: resolveJsonOutput() }],
  ],
  metadata: {
    commitSha: process.env.W5_COMMIT_SHA ?? null,
    runNonce: process.env.W5_RUN_NONCE ?? null,
    mutateDisableDetector: process.env.UX_MUTATE_DISABLE_DETECTOR === '1',
  },
  use: {
    baseURL,
    trace: 'off',
    video: 'off',
    screenshot: 'off',
    serviceWorkers: 'block',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    ...devices['Desktop Chrome'],
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
    { name: 'firefox', use: { ...devices['Desktop Firefox'] } },
    { name: 'webkit', use: { ...devices['Desktop Safari'] } },
  ],
});
