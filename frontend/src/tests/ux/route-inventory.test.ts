import { describe, expect, it } from 'vitest';
import { ROUTES, UX_TAGS, VIEWPORTS } from '../../../e2e/routes';

describe('UX matrix route/tag inventory', () => {
  it('defines all required tags and unique route names/paths', () => {
    expect(new Set(UX_TAGS)).toEqual(new Set([
      '@baseline', '@shell', '@mobile', '@tablet', '@wide', '@a11y', '@contrast',
      '@keyboard', '@type', '@targets', '@overflow', '@layout', '@settings', '@admin',
      '@system', '@records', '@graph', '@catalog', '@ai', '@treatments', '@calendar',
      '@notifications', '@negative', '@perf',
    ]));
    const names = ROUTES.map((r) => r.name);
    const paths = ROUTES.map((r) => r.path);
    expect(new Set(names).size).toBe(names.length);
    expect(new Set(paths).size).toBe(paths.length);
    expect(ROUTES.length).toBeGreaterThanOrEqual(40);
  });

  it('has at least one route for each filter tag (except self-check tags)', () => {
    const used = new Set(ROUTES.flatMap((r) => r.tags));
    for (const tag of UX_TAGS) {
      if (tag === '@negative' || tag === '@perf') continue;
      expect(used.has(tag), `missing route tag ${tag}`).toBe(true);
    }
  });

  it('covers the viewport matrix contract', () => {
    expect(VIEWPORTS.map((v) => `${v.width}x${v.height}`)).toEqual([
      '320x720', '390x844', '768x1024', '1366x768', '1920x1080', '2560x1440', '390x844', '1366x768', '768x1024', '1920x1080', '2560x1440',
    ]);
    expect(new Set(VIEWPORTS.filter((v) => v.dark).map((v) => v.width))).toEqual(new Set([390, 768, 1366, 1920, 2560]));
  });
});
