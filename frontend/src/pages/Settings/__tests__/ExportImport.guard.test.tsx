import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

vi.mock('react-i18next', () => {
  const t = (key: string, opts?: unknown) => {
    if (typeof opts === 'string') return opts;
    if (opts && typeof opts === 'object' && 'defaultValue' in (opts as object)) {
      return String((opts as { defaultValue: string }).defaultValue);
    }
    return key;
  };
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('react-toastify', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() },
}));

vi.mock('../../../services/backupService', () => ({
  createExportJob: vi.fn(),
  listExportJobs: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  getExportJob: vi.fn(),
  downloadExportFile: vi.fn(),
  importBackupFile: vi.fn(),
  getImportJob: vi.fn(),
}));

vi.mock('../../../services/patientService', () => ({
  listPatients: vi.fn().mockResolvedValue({ items: [] }),
}));

import { RequirePermission } from '../../../components/auth/RequirePermission';
import {
  EXPORT_IMPORT_PERMISSION,
  SETTINGS_EXPORT_IMPORT_PATH,
} from '../../../config/settingsRoutes';
import { useAccessStore } from '../../../store/slices/accessSlice';
import { useAuthStore, type UserRole } from '../../../store/slices/authSlice';
import { usePatientStore } from '../../../store/slices/patientSlice';
import ExportImport from '../ExportImport';

function setAccess(permissions: string[], isHydrated = true) {
  useAccessStore.setState({
    permissions: new Set(permissions),
    roles: [],
    tenant: null,
    patientGrants: [],
    pendingGrants: [],
    isHydrated,
    hasError: false,
  });
}

function setUser(role: UserRole) {
  useAuthStore.setState({
    user: {
      id: 'user-1',
      email: 'user@example.com',
      role,
      tenant_id: 'tenant-1',
      settings: {},
    },
  });
}

function renderRoute() {
  return render(
    <MemoryRouter initialEntries={[SETTINGS_EXPORT_IMPORT_PATH]}>
      <Routes>
        <Route
          path={SETTINGS_EXPORT_IMPORT_PATH}
          element={
            <RequirePermission permission={EXPORT_IMPORT_PERMISSION}>
              <ExportImport />
            </RequirePermission>
          }
        />
        <Route path="/no-access" element={<div data-testid="no-access" />} />
      </Routes>
    </MemoryRouter>,
  );
}

function scopeOption(name: RegExp) {
  return screen.getByRole('option', { name });
}

describe('ExportImport route guard (BUG-010)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setUser('USER');
    usePatientStore.setState({
      currentPatient: {
        id: 'patient-1',
        name: { family: 'Own', given: ['User'] },
        gender: 'female',
      },
    });
  });

  it('guards the route with export:patient', () => {
    expect(EXPORT_IMPORT_PERMISSION).toBe('export:patient');
  });

  it('lets a USER with export:patient render their own export page', () => {
    setAccess(['export:patient']);
    renderRoute();

    expect(screen.getByText('export_import.create_export')).toBeInTheDocument();
    expect(screen.queryByTestId('no-access')).not.toBeInTheDocument();
  });

  it('disables group and system scopes without their permissions', () => {
    setAccess(['export:patient']);
    renderRoute();

    expect(scopeOption(/export_import\.scope_group/)).toBeDisabled();
    expect(scopeOption(/export_import\.scope_system/)).toBeDisabled();
    expect(scopeOption(/export_import\.scope_patient/)).toBeEnabled();
  });

  it('enables group for a holder of export:group but keeps system gated', () => {
    setUser('MANAGER');
    setAccess(['export:patient', 'export:group']);
    renderRoute();

    expect(scopeOption(/export_import\.scope_group/)).toBeEnabled();
    expect(scopeOption(/export_import\.scope_system/)).toBeDisabled();
  });

  it('enables group and system for a holder of both permissions', () => {
    setUser('ADMIN');
    setAccess(['export:patient', 'export:group', 'export:system']);
    renderRoute();

    expect(scopeOption(/export_import\.scope_group/)).toBeEnabled();
    expect(scopeOption(/export_import\.scope_system/)).toBeEnabled();
  });

  it('blocks a user without any export permission', () => {
    setAccess([]);
    renderRoute();

    expect(screen.getByTestId('no-access')).toBeInTheDocument();
    expect(screen.queryByText('export_import.create_export')).not.toBeInTheDocument();
  });
});
