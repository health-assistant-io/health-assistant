import { describe, expect, it } from 'vitest';
import {
  MAIN_NAV,
  filterNavByRole,
  resolveActiveNavId,
  resolveSubPath,
} from './mainNav';

const pathsOf = (role?: string, can?: (p: string) => boolean) =>
  filterNavByRole(MAIN_NAV, role, can).flatMap((item) =>
    item.subItems ? item.subItems.map((s) => s.path) : [item.path],
  );

describe('resolveSubPath', () => {
  it('resolves the patient-detail token against the current patient', () => {
    expect(resolveSubPath('/patient-info', 42)).toBe('/patients/42');
    expect(resolveSubPath('/patient-info')).toBe('/patients');
    expect(resolveSubPath('/examinations', 42)).toBe('/examinations');
  });
});

describe('main navigation structure', () => {
  it('removes the old Administration group and exposes two scope hubs', () => {
    expect(MAIN_NAV.some((item) => item.path === '/administration')).toBe(false);
    const paths = MAIN_NAV.map((item) => item.path);
    expect(paths).toContain('/admin/tenant/settings');
    expect(paths).toContain('/admin/system/settings');
  });

  it('keeps ungated items for an unauthenticated user', () => {
    const filtered = filterNavByRole(MAIN_NAV);
    expect(filtered.map((i) => i.path)).toEqual(
      MAIN_NAV.filter((i) => !i.roles).map((i) => i.path),
    );
  });

  it('shows Tenant Settings to ADMIN/MANAGER and System Settings only to SYSTEM_ADMIN', () => {
    const tenant = '/admin/tenant/settings';
    const system = '/admin/system/settings';
    expect(pathsOf('USER')).not.toContain(tenant);
    expect(pathsOf('USER')).not.toContain(system);
    expect(pathsOf('ADMIN')).toContain(tenant);
    expect(pathsOf('ADMIN')).not.toContain(system);
    expect(pathsOf('MANAGER')).toContain(tenant);
    expect(pathsOf('MANAGER')).not.toContain(system);
    expect(pathsOf('SYSTEM_ADMIN')).toContain(tenant);
    expect(pathsOf('SYSTEM_ADMIN')).toContain(system);
  });

  it('keeps Patient Record focused on the selected patient and puts directories in Care Directory', () => {
    const record = filterNavByRole(MAIN_NAV, 'ADMIN').find(
      (i) => i.path === '/patient-record',
    );
    const recordPaths = record?.subItems?.map((s) => s.path) ?? [];
    expect(recordPaths).toContain('/patient-info');
    expect(recordPaths).not.toContain('/patients');
    expect(recordPaths).not.toContain('/doctors');
    expect(recordPaths).not.toContain('/organizations');

    const directory = filterNavByRole(MAIN_NAV, 'ADMIN').find(
      (i) => i.path === '/care-directory',
    );
    const dirPaths = directory?.subItems?.map((s) => s.path) ?? [];
    expect(dirPaths).toEqual(['/patients', '/doctors', '/organizations']);

    expect(
      filterNavByRole(MAIN_NAV, 'USER').some((i) => i.path === '/care-directory'),
    ).toBe(false);
    const managerDirectory = filterNavByRole(MAIN_NAV, 'MANAGER').find(
      (i) => i.path === '/care-directory',
    );
    expect(managerDirectory?.subItems?.map((s) => s.path)).toEqual([
      '/patients',
      '/doctors',
      '/organizations',
    ]);
  });

  it('keeps the section divider only on the first surviving item', () => {
    const record = filterNavByRole(MAIN_NAV, 'ADMIN').find(
      (i) => i.path === '/patient-record',
    );
    const sections = record?.subItems?.filter((s) => s.section).map((s) => s.section);
    expect(sections).toEqual([
      'common.section_clinical_record',
      'common.section_treatments_alerts',
      'common.section_timeline',
    ]);
  });

  // --- permission gating (the /me/access mirror, ADR 0054) ---

  it('gates the clinical directory leaves by permission when a can predicate is supplied', () => {
    const adminCan = (permission: string) =>
      ['user:read', 'settings:read', 'integration:manage'].includes(permission);
    const paths = pathsOf('ADMIN', adminCan);
    expect(paths).not.toContain('/patients');
    expect(paths).not.toContain('/doctors');
    expect(paths).not.toContain('/organizations');
  });

  it('keeps clinical directory leaves when the caller holds the permissions', () => {
    const can = (permission: string) =>
      ['patient:read', 'clinical:read'].includes(permission);
    const directory = filterNavByRole(MAIN_NAV, 'ADMIN', can).find(
      (i) => i.path === '/care-directory',
    );
    const paths = directory?.subItems?.map((s) => s.path) ?? [];
    expect(paths).toContain('/patients');
    expect(paths).toContain('/doctors');
    expect(paths).toContain('/organizations');
  });

  it('ignores permission gating when no can predicate is supplied', () => {
    const directory = filterNavByRole(MAIN_NAV, 'ADMIN').find(
      (i) => i.path === '/care-directory',
    );
    expect(directory?.subItems?.map((s) => s.path)).toContain('/patients');
  });

  it('drops a role-gated group when permission filtering empties it', () => {
    const nothingCan = () => false;
    const gated = [
      {
        path: '/gated',
        labelKey: 'gated',
        icon: MAIN_NAV[0].icon,
        roles: ['ADMIN'],
        subItems: [
          { path: '/gated/a', labelKey: 'a', permissions: ['x:read'] },
        ],
      },
    ];
    expect(filterNavByRole(gated, 'ADMIN', nothingCan).some((i) => i.path === '/gated')).toBe(
      false,
    );
    expect(filterNavByRole(gated, 'USER', () => true).some((i) => i.path === '/gated')).toBe(
      false,
    );
  });
});

describe('resolveActiveNavId', () => {
  it('treats / and /dashboard as the dashboard', () => {
    expect(resolveActiveNavId('/', '')).toBe('/dashboard');
    expect(resolveActiveNavId('/dashboard', '')).toBe('/dashboard');
  });

  it('matches leaves by exact path or trailing prefix', () => {
    expect(resolveActiveNavId('/catalogs', '')).toBe('/catalogs');
    expect(resolveActiveNavId('/notifications/xyz', '')).toBe('/notifications');
    expect(resolveActiveNavId('/ai-assistant', '')).toBe('/ai-assistant');
  });

  it('resolves the patient-detail overview and patient list', () => {
    expect(resolveActiveNavId('/patients/42', '', 42)).toBe('/patients/42');
    expect(resolveActiveNavId('/patients/42/edit', '', 42)).toBe('/patients/42');
    expect(resolveActiveNavId('/patients', '', undefined, 'ADMIN')).toBe('/patients');
    expect(resolveActiveNavId('/patients/42', '', 42, 'ADMIN')).toBe('/patients/42');
    expect(resolveActiveNavId('/doctors', '', undefined, 'ADMIN')).toBe('/doctors');
    expect(resolveActiveNavId('/organizations', '', undefined, 'ADMIN')).toBe('/organizations');
  });

  it('deselects Overview on patient Access and Setup sub-routes and resolves their contextual ids', () => {
    const overviewId = resolveSubPath('/patient-info', 42);
    const accessId = resolveActiveNavId('/patients/42/access', '', 42, 'ADMIN');
    const setupId = resolveActiveNavId('/patients/42/setup', '', 42, 'ADMIN');

    expect(accessId).toBe('/patients/42/access');
    expect(setupId).toBe('/patients/42/setup');
    expect(accessId).not.toBe(overviewId);
    expect(setupId).not.toBe(overviewId);
    // Negative stale-overview fixture: an Overview active id would equal the
    // detail path, which must never happen on Access or Setup.
    expect(overviewId).toBe('/patients/42');
    expect(resolveActiveNavId('/setup/wizard', '', 42, 'ADMIN')).toBeNull();
    expect(resolveActiveNavId('/patients/42/access', '', 42, 'ADMIN')).not.toBe(overviewId);
    expect(resolveActiveNavId('/patients/42/setup', '', 42, 'ADMIN')).not.toBe(overviewId);
  });

  it('matches the catalogs workspace leaf regardless of type param', () => {
    expect(resolveActiveNavId('/catalogs', '')).toBe('/catalogs');
    expect(resolveActiveNavId('/catalogs', '?type=biomarker')).toBe('/catalogs');
  });

  it('highlights the scope hub for every page in its admin family', () => {
    expect(
      resolveActiveNavId('/admin/system/tenants', '', undefined, 'SYSTEM_ADMIN'),
    ).toBe('/admin/system/settings');
    expect(
      resolveActiveNavId('/admin/system/seed-sources', '', undefined, 'SYSTEM_ADMIN'),
    ).toBe('/admin/system/settings');
    expect(
      resolveActiveNavId('/admin/tenant/users/u1', '', undefined, 'ADMIN'),
    ).toBe('/admin/tenant/settings');
    expect(
      resolveActiveNavId('/admin/tenant/access', '', undefined, 'MANAGER'),
    ).toBe('/admin/tenant/settings');
    expect(resolveActiveNavId('/admin/system/tenants', '', undefined, 'USER')).toBeNull();
  });

  it('returns null for unknown paths', () => {
    expect(resolveActiveNavId('/nowhere', '')).toBeNull();
  });
});
