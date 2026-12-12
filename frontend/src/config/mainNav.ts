import type { LucideIcon } from 'lucide-react';
import {
  Bell,
  BookOpen,
  LayoutDashboard,
  ShieldCheck,
  Sparkles,
  User,
} from 'lucide-react';

export interface MainNavSubItem {
  path: string;
  labelKey: string;
  roles?: string[];
  /** Permission(s) the surface needs (ADR 0054) — hidden when the caller
   * holds none of them. Filtered only when a `can` predicate is supplied;
   * the roles gate still applies without one. */
  permissions?: string[];
  /** When set, renders a section divider above this sub-item. */
  section?: string;
  /** Resolved dynamically — e.g. /patient-info becomes /patients/{id} or /patients. */
  dynamicPath?: 'patient-detail';
}

export interface MainNavItem {
  path: string;
  labelKey: string;
  icon: LucideIcon;
  subItems?: MainNavSubItem[];
  requiresPatient?: boolean;
  roles?: string[];
  permissions?: string[];
}

/** Primary sidebar registry — single source for the app shell. */
export const MAIN_NAV: MainNavItem[] = [
  // 1. Dashboard
  { path: '/dashboard', labelKey: 'common.dashboard', icon: LayoutDashboard },

  // 2. Patient Record (grouped — clinical record, treatments & alerts, timeline)
  {
    path: '/patient-record',
    labelKey: 'common.patient_record',
    icon: User,
    subItems: [
      { path: '/patient-info', labelKey: 'common.patient_overview', dynamicPath: 'patient-detail' },
      // ── Clinical Record ──
      { path: '/examinations', labelKey: 'common.examinations', section: 'common.section_clinical_record' },
      { path: '/documents', labelKey: 'common.documents_explorer' },
      { path: '/biomarkers', labelKey: 'common.biomarkers' },
      { path: '/analytics/correlative', labelKey: 'common.correlative_analytics' },
      // ── Treatments & Alerts ──
      { path: '/medications', labelKey: 'common.medications', section: 'common.section_treatments_alerts' },
      { path: '/vaccinations', labelKey: 'common.vaccinations' },
      { path: '/allergies', labelKey: 'common.allergies' },
      // ── Timeline ──
      { path: '/events', labelKey: 'events.title', section: 'common.section_timeline' },
      { path: '/calendar', labelKey: 'common.calendar' },
    ],
  },

  // 3. Notifications (app-level, not patient-scoped)
  { path: '/notifications', labelKey: 'common.notifications', icon: Bell },

  // 4. Catalogs (reference catalogs — all users). Single link to the unified
  //    tabbed workspace at /catalogs (formerly expanded into 6 ?type= shortcuts).
  { path: '/catalogs', labelKey: 'common.catalogs', icon: BookOpen },

  // 5. AI Assistant
  { path: '/ai-assistant', labelKey: 'common.ai_assistant', icon: Sparkles },

  // 6. Administration (merged System + Tenant, role-gated)
  {
    path: '/administration',
    labelKey: 'common.administration',
    icon: ShieldCheck,
    roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'],
    subItems: [
      // ── System section ──
      { path: '/admin/system/tenants', labelKey: 'admin.system_tenants', section: 'admin.system_administration', roles: ['SYSTEM_ADMIN'], permissions: ['tenant:read'] },
      { path: '/admin/system/users', labelKey: 'admin.users', roles: ['SYSTEM_ADMIN'], permissions: ['user:read'] },
      { path: '/admin/system/settings', labelKey: 'admin.system_settings', roles: ['SYSTEM_ADMIN'], permissions: ['settings:read'] },
      { path: '/admin/system/personas', labelKey: 'persona_editor.nav', roles: ['SYSTEM_ADMIN'], permissions: ['persona:read'] },
      { path: '/admin/system/seed-sources', labelKey: 'seed_sources.nav', section: 'admin.system_administration', roles: ['SYSTEM_ADMIN'], permissions: ['seed_source:read'] },
      // ── Tenant section ──
      // user:read is ADMIN-side (ADR 0054 baseline) — MANAGER loses the
      // user directory; integration:manage keeps OAuth clients off the
      // MANAGER surface too.
      { path: '/admin/tenant/users', labelKey: 'admin.users', section: 'admin.tenant_management', roles: ['SYSTEM_ADMIN', 'ADMIN'], permissions: ['user:read'] },
      { path: '/admin/tenant/settings', labelKey: 'admin.tenant_settings', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['settings:read'] },
      { path: '/admin/tenant/personas', labelKey: 'persona_editor.nav', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['persona:read'] },
      { path: '/admin/tenant/security', labelKey: 'admin.security_policy', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['settings:read'] },
      { path: '/admin/tenant/access', labelKey: 'admin.access_management', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['patient:grant', 'settings:read'] },
      { path: '/admin/tenant/seed-sources', labelKey: 'seed_sources.nav', section: 'admin.tenant_management', roles: ['SYSTEM_ADMIN', 'ADMIN'], permissions: ['seed_source:read'] },
      { path: '/admin/audit', labelKey: 'admin.audit_viewer', roles: ['SYSTEM_ADMIN', 'ADMIN'], permissions: ['audit:read'] },
      { path: '/admin/tenant/oauth-clients', labelKey: 'admin.api_clients', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['integration:manage'] },
      { path: '/patients', labelKey: 'common.patients', roles: ['SYSTEM_ADMIN', 'ADMIN'], permissions: ['patient:read'] },
      { path: '/doctors', labelKey: 'common.doctors', roles: ['SYSTEM_ADMIN', 'ADMIN'], permissions: ['clinical:read'] },
      { path: '/organizations', labelKey: 'common.organizations', roles: ['SYSTEM_ADMIN', 'ADMIN'], permissions: ['clinical:read'] },
    ],
  },
];

/** Resolve a sub-item path (handles the /patient-info dynamic token). */
export function resolveSubPath(path: string, currentPatientId?: string | number): string {
  if (path === '/patient-info') {
    return currentPatientId != null ? `/patients/${currentPatientId}` : '/patients';
  }
  return path;
}

/**
 * Role+permission filter of the registry, preserving section dividers on
 * the first surviving item of each section and dropping groups whose items
 * are all filtered out. undefined role = unauthenticated = only ungated
 * items. Permission gating applies only when a `can` predicate is supplied
 * (the hydrated `/me/access` mirror); without one the roles gate alone
 * applies.
 */
export function filterNavByRole(
  items: MainNavItem[],
  role?: string,
  can?: (permission: string) => boolean,
): MainNavItem[] {
  const allowed = (itemRoles?: string[], itemPermissions?: string[]) => {
    if (itemRoles && (role == null || !itemRoles.includes(role))) return false;
    if (itemPermissions && can && !itemPermissions.some((permission) => can(permission))) {
      return false;
    }
    return true;
  };

  return items
    .filter((item) => allowed(item.roles, item.permissions))
    .map((item) => {
      if (!item.subItems) return item;
      const filteredSubItems = item.subItems.filter((sub) => allowed(sub.roles, sub.permissions));
      // Preserve the section divider on the first surviving item of each section
      const seenSections = new Set<string>();
      const recomputed = filteredSubItems.map((sub) => {
        if (sub.section && seenSections.has(sub.section)) {
          const { section: _section, ...rest } = sub;
          return rest as MainNavSubItem;
        }
        if (sub.section) seenSections.add(sub.section);
        return sub;
      });
      if (recomputed.length === 0) return { ...item, subItems: [] }; // group dropped below
      return { ...item, subItems: recomputed };
    })
    .filter((item) => {
      // Hide a role-gated group entirely if no sub-items survived filtering
      if (item.roles && item.subItems !== undefined && item.subItems.length === 0) return false;
      return true;
    });
}

/**
 * Resolve the active nav id from the location — the exact matching rules
 * the sidebar has always used, extracted so they are testable:
 * - patient-detail sub-item is active on any /patients/{id} page
 * - the patient list matches exactly (so it does not shadow the detail page)
 * - sub-items with ?type= query strings match pathname + the type param
 * - everything else matches by exact path or trailing-slash prefix
 */
export function resolveActiveNavId(
  pathname: string,
  search: string,
  currentPatientId?: string | number,
  role?: string,
  can?: (permission: string) => boolean,
): string | null {
  const isSubActive = (sub: MainNavSubItem): boolean => {
    if (sub.dynamicPath === 'patient-detail') {
      return /^\/patients\/[^/]+/.test(pathname);
    }
    if (sub.path === '/patients') {
      return pathname === '/patients';
    }
    if (sub.path.includes('?')) {
      const [base, query] = sub.path.split('?');
      const expected = new URLSearchParams(query).get('type');
      const actual = new URLSearchParams(search).get('type');
      return pathname === base && (!expected || actual === expected);
    }
    return pathname === sub.path || pathname.startsWith(sub.path + '/');
  };

  for (const item of filterNavByRole(MAIN_NAV, role, can)) {
    if (item.subItems) {
      const active = item.subItems.find(isSubActive);
      if (active) return resolveSubPath(active.path, currentPatientId);
      continue;
    }
    if (item.path === '/dashboard') {
      if (pathname === '/dashboard' || pathname === '/') return item.path;
      continue;
    }
    if (pathname === item.path || pathname.startsWith(item.path + '/')) return item.path;
  }
  return null;
}
