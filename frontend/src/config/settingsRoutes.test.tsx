import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';

import { userSettingsNav } from './settingsNav';
import {
  SETTINGS_APPEARANCE_PATH,
  SETTINGS_GENERAL_PATH,
  SETTINGS_LANDING_PATH,
  SettingsLandingRedirect,
} from './settingsRoutes';

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/settings" element={<SettingsLandingRedirect />} />
        <Route path={SETTINGS_GENERAL_PATH} element={<div>general-page</div>} />
        <Route path={SETTINGS_APPEARANCE_PATH} element={<div>appearance-page</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe('user settings routes (plan 82 H2)', () => {
  it('lands /settings on the General page', () => {
    renderAt('/settings');
    expect(screen.getByText('general-page')).toBeInTheDocument();
  });

  it('keeps /settings/appearance as the distinct visualization page', () => {
    renderAt(SETTINGS_APPEARANCE_PATH);
    expect(screen.getByText('appearance-page')).toBeInTheDocument();
  });

  it('pins the landing path to General', () => {
    expect(SETTINGS_LANDING_PATH).toBe('/settings/general');
    expect(SETTINGS_GENERAL_PATH).toBe('/settings/general');
  });

  it('puts General first in the user nav and keeps the Appearance entry', () => {
    expect(userSettingsNav[0].to).toBe(SETTINGS_GENERAL_PATH);
    expect(userSettingsNav[0].labelKey).toBe('settings.nav_general');
    expect(userSettingsNav[0].labelFallback).toBe('General');
    expect(userSettingsNav.some((item) => item.to === SETTINGS_APPEARANCE_PATH)).toBe(true);
  });

  it('has no user-nav entry outside the declared settings routes', () => {
    const known = new Set([
      '/profile',
      '/settings/general',
      '/settings/security',
      '/settings/appearance',
      '/settings/notifications',
      '/settings/ai-config',
      '/settings/personas',
      '/settings/integrations',
      '/settings/export-import',
    ]);
    for (const item of userSettingsNav) {
      expect(known.has(item.to), `${item.to} is not a declared user settings route`).toBe(true);
    }
  });
});

describe('admin settings navigation coverage', () => {
  it('lists every tenant admin surface in Tenant Settings', async () => {
    const { tenantSettingsNav } = await import('./settingsNav');
    const paths = tenantSettingsNav.map((item) => item.to);
    for (const expected of [
      '/admin/tenant/settings',
      '/admin/tenant/security',
      '/admin/tenant/identity',
      '/admin/tenant/access',
      '/admin/tenant/users',
      '/admin/tenant/elevations',
      '/admin/tenant/ai-config',
      '/admin/tenant/data-cost',
      '/admin/tenant/tools',
      '/admin/tenant/personas',
      '/admin/tenant/seed-sources',
      '/admin/tenant/oauth-clients',
      '/admin/tenant/audit',
    ]) {
      expect(paths, `Tenant Settings is missing ${expected}`).toContain(expected);
    }
  });

  it('lists every system admin surface in System Settings', async () => {
    const { systemSettingsNav } = await import('./settingsNav');
    const paths = systemSettingsNav.map((item) => item.to);
    for (const expected of [
      '/admin/system/settings',
      '/admin/system/tenants',
      '/admin/system/users',
      '/admin/system/elevations',
      '/admin/system/seed-sources',
      '/admin/system/catalogs',
      '/admin/system/anatomy-atlas',
      '/admin/system/ai-config',
      '/admin/system/data-cost',
      '/admin/system/tools',
      '/admin/system/personas',
      '/admin/system/storage',
      '/admin/system/integrations',
    ]) {
      expect(paths, `System Settings is missing ${expected}`).toContain(expected);
    }
  });
});
