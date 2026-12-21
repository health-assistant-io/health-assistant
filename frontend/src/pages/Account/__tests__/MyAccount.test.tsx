import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { axe } from 'jest-axe';

vi.mock('react-i18next', async () => {
  const en = (await import('../../../locales/en.json')).default as Record<string, unknown>;
  const resolve = (key: string): string => {
    let current: unknown = en;
    for (const part of key.split('.')) {
      if (typeof current !== 'object' || current === null) break;
      current = (current as Record<string, unknown>)[part];
    }
    return typeof current === 'string' ? current : key;
  };
  const t = (key: string) => resolve(key);
  return {
    useTranslation: () => ({ t, i18n: { language: 'en' } }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

vi.mock('../../../services/userService', () => ({
  getCurrentUser: vi.fn(),
  getMyProfile: vi.fn(),
}));

vi.mock('../../../services/patientService', () => ({
  listPatients: vi.fn(),
}));

vi.mock('../../../services/doctorService', () => ({
  listDoctors: vi.fn(),
}));

vi.mock('../../../components/account/AccessRequestsCard', () => ({
  AccessRequestsCard: () => <div data-testid="access-requests-card" />,
}));

import MyAccount from '../MyAccount';
import {
  getCurrentUser,
  getMyProfile,
  type User,
  type UserProfileEnvelope,
} from '../../../services/userService';
import { listPatients } from '../../../services/patientService';
import { listDoctors } from '../../../services/doctorService';

const authUser: User = {
  id: 'user-1',
  email: 'demo@healthassistant.local',
  role: 'USER',
  tenant_id: 'tenant-1',
  settings: {},
};

const profileEnvelope: UserProfileEnvelope = {
  schemaVersion: 1,
  userId: 'user-1',
  displayName: 'Demo User',
  fullName: 'Dimitris Demo',
  email: 'demo@healthassistant.local',
  avatarUrl: null,
  bio: '',
  timezone: 'Europe/Athens',
  links: [],
  details: { schemaVersion: 1, product: 'health', tenantId: 'tenant-1', role: 'USER' },
  updatedAt: '2026-01-01T00:00:00Z',
};

function renderPage() {
  return render(
    <MemoryRouter>
      <MyAccount />
    </MemoryRouter>,
  );
}

describe('MyAccount profile identity', () => {
  beforeEach(() => {
    vi.mocked(getCurrentUser).mockResolvedValue(authUser);
    vi.mocked(getMyProfile).mockResolvedValue(profileEnvelope);
    vi.mocked(listPatients).mockResolvedValue({ items: [] } as never);
    vi.mocked(listDoctors).mockResolvedValue([]);
  });

  it('renders the read-only identity fields from the profile envelope', async () => {
    const { container } = renderPage();

    await screen.findByRole('heading', { level: 2, name: 'Demo User' });

    const list = container.querySelector('dl');
    expect(list).not.toBeNull();
    const terms = [...list!.querySelectorAll('dt')].map((node) => node.textContent);
    expect(terms).toEqual(['Display name', 'Full name', 'Email', 'Timezone']);

    const values = [...list!.querySelectorAll('dd')].map((node) => node.textContent);
    expect(values).toEqual([
      'Demo User',
      'Dimitris Demo',
      'demo@healthassistant.local',
      'Europe/Athens',
    ]);

    expect(screen.getByRole('heading', { level: 2, name: 'Demo User' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(container.querySelectorAll('input, textarea, select')).toHaveLength(0);
  });

  it('shows Not set for empty fullName and timezone and has no axe violations', async () => {
    vi.mocked(getMyProfile).mockResolvedValue({
      ...profileEnvelope,
      fullName: '',
      timezone: null,
    });

    const { container } = renderPage();
    await screen.findByRole('heading', { level: 2, name: 'Demo User' });

    const list = container.querySelector('dl')!;
    expect(within(list).getAllByText('Not set')).toHaveLength(2);
    expect(within(list).getByText('demo@healthassistant.local')).toBeInTheDocument();

    const results = await axe(container);
    expect(results.violations).toEqual([]);
  });

  it('falls back to the auth user when the profile envelope fails', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    vi.mocked(getMyProfile).mockRejectedValue(new Error('profile unavailable'));

    const { container } = renderPage();

    await screen.findByRole('heading', { level: 2, name: 'demo@healthassistant.local' });
    const list = container.querySelector('dl')!;
    expect(within(list).getAllByText('demo@healthassistant.local')).toHaveLength(2);
    expect(within(list).getAllByText('Not set')).toHaveLength(2);
    expect(screen.getByTestId('access-requests-card')).toBeInTheDocument();
    warn.mockRestore();
  });
});
