import { readdirSync } from 'node:fs';
import { join } from 'node:path';
import { defineConfig, devices } from '@playwright/test';

const HERE = typeof __dirname === 'string' ? __dirname : process.cwd();
const captureSpecs = readdirSync(join(HERE, 'e2e')).filter((file) => file === 'capture-w4.capture.ts');
if (captureSpecs.length !== 1) {
  throw new Error('playwright.w4-capture.config.ts must discover exactly one e2e/capture-w4.capture.ts');
}

/**
 * Test selection contract (documented per impl-gate note): the `testMatch`
 * glob below (globstar + "/capture-w4.capture.ts") plus the single-spec
 * assertion above pin discovery to exactly one file whose two test titles are
 * `guard self-tests fail closed (path containment, non-demo, unmasked fields,
 * credential leaks)` and `before/after captures at 390/768/1366/1920/2560
 * light+dark (demo stack only)`, both asserted at runtime via
 * `test.info().title` inside the capture spec. screenshot/trace/video stay off
 * here and in the spec's `test.use`.
 */

const baseURL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:5173';

export default defineConfig({
  testDir: './e2e',
  testMatch: '**/capture-w4.capture.ts',
  outputDir: 'test-results/w4-capture',
  fullyParallel: false,
  forbidOnly: false,
  retries: 0,
  timeout: 1_800_000,
  expect: { timeout: 15_000 },
  workers: 1,
  reporter: [['line']],
  use: {
    baseURL,
    trace: 'off',
    video: 'off',
    screenshot: 'off',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    ...devices['Desktop Chrome'],
  },
});
