import { describe, expect, it } from 'vitest';
import { isQueueableOfflineRequest, OfflineUnsupportedError, OFFLINE_QUEUE_MAX_ENTRIES, OFFLINE_QUEUE_TTL_MS } from '../../services/offlineQueuePolicy';

describe('offline queue allowlist and session safety', () => {
  it('queues only idempotent patient-scoped clinical create/update requests', () => {
    expect(isQueueableOfflineRequest({ method: 'post', url: '/examinations' })).toBe(true);
    expect(isQueueableOfflineRequest({ method: 'put', url: '/medications/123' })).toBe(true);
    expect(isQueueableOfflineRequest({ method: 'patch', url: '/clinical-events/42' })).toBe(true);
    for (const req of [
      { method: 'delete', url: '/examinations/1' },
      { method: 'post', url: '/admin/users' },
      { method: 'post', url: '/ai/chat' },
      { method: 'post', url: '/export' },
      { method: 'post', url: '/import/backup' },
      { method: 'post', url: '/documents/upload' },
      { method: 'post', url: '/auth/logout' },
      { method: 'post', url: '/settings/ai-config' },
      { method: 'post', url: 'https://evil.example/examinations' },
      { method: 'post', url: '//evil.example/examinations' },
      { method: 'post', url: '/examinations/bulk-delete' },
      { method: 'post', url: '/medications/catalog' },
      { method: 'post', url: '/clinical-events/types' },
      { method: 'post', url: '/examinations/1/extract' },
    ]) {
      expect(isQueueableOfflineRequest(req), JSON.stringify(req)).toBe(false);
    }
  });

  it('exposes bounded queue limits and a typed offline refusal', () => {
    expect(OFFLINE_QUEUE_MAX_ENTRIES).toBeGreaterThan(0);
    expect(OFFLINE_QUEUE_TTL_MS).toBe(24 * 60 * 60 * 1000);
    const err = new OfflineUnsupportedError();
    expect(err.code).toBe('OFFLINE_UNSUPPORTED');
    expect(err.name).toBe('OfflineUnsupportedError');
  });
});
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      if (!['tests', '__tests__', 'node_modules'].includes(name)) out.push(...sourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(name) && !/\.test\./.test(name)) {
      out.push(full);
    }
  }
  return out;
}

describe('native browser dialogs and interaction error surfaces', () => {
  it('never falls back to alert() or window.confirm() in application source', () => {
    const offenders: string[] = [];
    for (const file of sourceFiles(join(__dirname, '../..'))) {
      const source = readFileSync(file, 'utf8');
      if (/\balert\s*\(/.test(source) || /window\.confirm\s*\(/.test(source)) {
        offenders.push(file);
      }
    }
    expect(offenders).toEqual([]);
  });
});
