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
