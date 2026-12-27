import { defineConfig, devices } from '@playwright/test';

const baseURL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:3011';

export default defineConfig({
  testDir: './e2e',
  testMatch: /capture-w5\.capture\.ts/,
  timeout: 60_000 * 20,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['line']],
  metadata: {
    commitSha: process.env.W5_COMMIT_SHA ?? null,
    runNonce: process.env.W5_RUN_NONCE ?? null,
    closureMode: process.env.UX_CLOSURE_MODE === '1',
    captureMode: 'w5-capture',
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
