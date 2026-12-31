import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { defineConfig, devices } from '@playwright/test';

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const captureSpecs = readdirSync(join(HERE, 'e2e')).filter((file) => file === 'capture-w3.capture.ts');
if (captureSpecs.length !== 1) {
  throw new Error('playwright.w3-capture.config.ts must discover exactly one e2e/capture-w3.capture.ts');
}

// Fail closed: evidence capture only runs against the guarded demo instance.
const captureInstance = String(process.env.HA_CAPTURE_INSTANCE ?? '').trim();
if (captureInstance !== 'neuronection_health_demo') {
  throw new Error('playwright.w3-capture.config.ts requires HA_CAPTURE_INSTANCE=neuronection_health_demo');
}
if (!process.env.HA_FRONTEND_URL || !process.env.HA_API_URL) {
  throw new Error('playwright.w3-capture.config.ts requires HA_FRONTEND_URL and HA_API_URL');
}

const baseURL = process.env.HA_FRONTEND_URL;

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/capture-w3.capture.ts',
  outputDir: 'test-results/w3-capture',
  fullyParallel: false,
  forbidOnly: false,
  retries: 0,
  timeout: 60_000 * 90,
  expect: { timeout: 15_000 },
  workers: 1,
  reporter: [['line']],
  metadata: {
    commitSha: process.env.W3_COMMIT_SHA ?? process.env.W5_COMMIT_SHA ?? null,
    runNonce: process.env.W3_RUN_NONCE ?? process.env.W5_RUN_NONCE ?? null,
    captureMode: 'w3-capture',
    instance: captureInstance,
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
});
