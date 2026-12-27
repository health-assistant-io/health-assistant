import { describe, expect, it } from 'vitest';
import { routeContentKey } from './routeTransitions';

describe('routeContentKey', () => {
  it('collapses URL-synced tabs to their parent page key', () => {
    expect(routeContentKey('/biomarkers/details/abc')).toBe('/biomarkers/details/abc');
    expect(routeContentKey('/biomarkers/details/abc/trend')).toBe('/biomarkers/details/abc');
    expect(routeContentKey('/biomarkers/details/abc/history')).toBe('/biomarkers/details/abc');
    expect(routeContentKey('/examinations/ex-1')).toBe('/examinations/ex-1');
    expect(routeContentKey('/examinations/ex-1/biomarkers')).toBe('/examinations/ex-1');
    expect(routeContentKey('/patients/p-1')).toBe('/patients/p-1');
    expect(routeContentKey('/patients/p-1/access')).toBe('/patients/p-1');
    expect(routeContentKey('/notifications')).toBe('/notifications');
    expect(routeContentKey('/notifications/triggers')).toBe('/notifications');
    expect(routeContentKey('/ai-assistant')).toBe('/ai-assistant');
    expect(routeContentKey('/ai-assistant/session-1')).toBe('/ai-assistant');
  });

  it('keeps distinct pages and records separate', () => {
    expect(routeContentKey('/biomarkers/details/abc/trend')).not.toBe(
      routeContentKey('/biomarkers/details/def/trend'),
    );
    expect(routeContentKey('/examinations/upload')).toBe('/examinations/upload');
    expect(routeContentKey('/examinations/categories')).toBe('/examinations/categories');
    expect(routeContentKey('/patients/p-1/setup')).toBe('/patients/p-1/setup');
    expect(routeContentKey('/notifications/settings')).toBe('/notifications/settings');
    expect(routeContentKey('/settings/general')).toBe('/settings/general');
    expect(routeContentKey('/dashboard')).toBe('/dashboard');
  });

  it('normalizes trailing slashes', () => {
    expect(routeContentKey('/dashboard/')).toBe('/dashboard');
    expect(routeContentKey('/')).toBe('/');
  });
});
