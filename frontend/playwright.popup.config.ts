import { defineConfig, devices } from '@playwright/test';

/**
 * Cross-platform / cross-window popup verification.
 * Runs popup-layering.spec.ts (which itself iterates every VIEWPORTS size)
 * on Chromium, Firefox and WebKit.
 */
const baseURL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:5173';

export default defineConfig({
  testDir: './e2e',
  testMatch: /popup-layering\.spec\.ts/,
  timeout: 240_000,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL,
    trace: 'off',
    video: 'off',
    screenshot: 'only-on-failure',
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
