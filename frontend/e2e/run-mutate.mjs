#!/usr/bin/env node
/** Assert the negative fixture fails when the detector is deliberately disabled. */
import { spawnSync } from 'node:child_process';

const result = spawnSync(
  process.platform === 'win32' ? 'pnpm.cmd' : 'pnpm',
  ['exec', 'playwright', 'test', '--grep', '@negative', '--config', 'playwright.ux.config.ts'],
  {
    cwd: new URL('..', import.meta.url).pathname,
    env: { ...process.env, UX_MUTATE_DISABLE_DETECTOR: '1' },
    stdio: 'inherit',
  },
);

if (result.error || result.status === null) {
  console.error('Mutation harness failed to launch Playwright:', result.error);
  process.exit(1);
}
if (result.status === 0) {
  console.error('Mutation check failed: detector stayed green with mutation disabled.');
  process.exit(1);
}
console.log('Mutation check passed: disabled detector made the negative fixture fail as expected.');
