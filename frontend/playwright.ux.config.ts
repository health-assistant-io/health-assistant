import { defineConfig, devices } from '@playwright/test';

const baseURL = process.env.HA_FRONTEND_URL || 'http://127.0.0.1:5173';
const isCI = Boolean(process.env.CI);

export default defineConfig({
  testDir: './e2e',
  testMatch: /.*\.spec\.ts/,
  outputDir: 'test-results/raw',
  fullyParallel: true,
  forbidOnly: isCI,
  retries: isCI ? 1 : 0,
  timeout: 45_000,
  expect: { timeout: 8_000 },
  workers: isCI ? 2 : undefined,
  reporter: [
    ['list'],
    ['json', { outputFile: 'test-results/ux-matrix.json' }],
    ['html', { outputFolder: 'test-results/ux-html', open: 'never' }],
  ],
  use: {
    baseURL,
    trace: 'off',
    video: 'off',
    screenshot: 'only-on-failure',
    actionTimeout: 10_000,
    navigationTimeout: 25_000,
    ...devices['Desktop Chrome'],
  },
});
