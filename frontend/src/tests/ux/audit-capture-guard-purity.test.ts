import { describe, expect, it } from 'vitest';
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import guardPatterns from '../../../e2e/artifact-patterns.json';
import { ARTIFACT_PATTERN_IDS, ARTIFACT_PATTERN_SET_VERSION } from '../../utils/auditCaptureGuard';

const SRC_ROOT = resolve(__dirname, '../..');
const GUARD_FILE = resolve(SRC_ROOT, 'utils/auditCaptureGuard.ts');

function listSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) out.push(...listSourceFiles(full));
    else if (/\.(ts|tsx|js|jsx)$/.test(name)) out.push(full);
  }
  return out;
}

export function findProductionImporters(files: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([path]) => !/\/__tests__\/|\/tests?\/|\.test\.|\.spec\./.test(path) && !path.endsWith('utils/auditCaptureGuard.ts'))
    .filter(([, text]) => /from\s+['"][^'"]*auditCaptureGuard['"]|import\s*\(\s*['"][^'"]*auditCaptureGuard['"]/.test(text))
    .map(([path]) => path);
}

describe('auditCaptureGuard is test-support only', () => {
  it('has no non-test production importers in frontend/src', () => {
    const files: Record<string, string> = {};
    for (const file of listSourceFiles(SRC_ROOT)) {
      const rel = relative(SRC_ROOT, file).replace(/\\/g, '/');
      files[rel] = readFileSync(file, 'utf8');
    }
    expect(findProductionImporters(files)).toEqual([]);
    // negative fixture: planted production import is detected
    expect(findProductionImporters({ 'pages/Fake.tsx': "import { assertAuditRowsMasked } from '../utils/auditCaptureGuard';" })).toEqual(['pages/Fake.tsx']);
  });

  it('module is pure (no Node builtins / network) and shares the single pattern source', () => {
    const source = readFileSync(GUARD_FILE, 'utf8');
    expect(source).not.toMatch(/from ['"]node:|require\(['"](?:fs|path|child_process|http|https|net)['"]\)|\bfetch\s*\(/);
    expect(ARTIFACT_PATTERN_SET_VERSION).toBe(guardPatterns.version);
    expect(ARTIFACT_PATTERN_IDS).toEqual(guardPatterns.patterns.map((p: { id: string }) => p.id).sort());
    for (const p of guardPatterns.patterns) expect(p.regex.length).toBeGreaterThan(0);
  });

  it('is absent from production build output when dist exists', () => {
    const dist = resolve(SRC_ROOT, '../dist');
    if (!existsSync(dist)) return;
    const walk = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
      const full = join(dir, name);
      return statSync(full).isDirectory() ? walk(full) : [full];
    });
    for (const file of walk(dist)) {
      if (!/\.(js|css|html)$/.test(file)) continue;
      expect(readFileSync(file, 'utf8')).not.toContain('auditCaptureGuard');
    }
  });
});
