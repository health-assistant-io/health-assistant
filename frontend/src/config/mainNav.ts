import type { LucideIcon } from 'lucide-react';
import {
  Bell,
  BookOpen,
  Building2,
  Globe,
  LayoutDashboard,
  Sparkles,
  User,
  Users,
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
  /** Match an entire route family even when the entry path is a child (e.g.
   * Tenant Settings owns every /admin/tenant/* page). */
  activePrefix?: string;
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

  // 3. Care Directory — directory pages across people and organizations
  //    (not scoped to the currently selected patient record).
  {
    path: '/care-directory',
    labelKey: 'common.care_directory',
    icon: Users,
    roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'],
    subItems: [
      { path: '/patients', labelKey: 'common.patients', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['patient:read'] },
      { path: '/doctors', labelKey: 'common.doctors', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['clinical:read'] },
      { path: '/organizations', labelKey: 'common.organizations', roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'], permissions: ['clinical:read'] },
    ],
  },

  // 4. Notifications (app-level, not patient-scoped)
  { path: '/notifications', labelKey: 'common.notifications', icon: Bell },

  // 5. Catalogs (reference catalogs — all users). Single link to the unified
  //    tabbed workspace at /catalogs (formerly expanded into 6 ?type= shortcuts).
  { path: '/catalogs', labelKey: 'common.catalogs', icon: BookOpen },

  // 6. AI Assistant
  { path: '/ai-assistant', labelKey: 'common.ai_assistant', icon: Sparkles },

  // 7. Administration — scope hubs (their complete subnav lives in
  //    SettingsShell; no flat admin links in the main sidebar).
  {
    path: '/admin/tenant/settings',
    activePrefix: '/admin/tenant',
    labelKey: 'settings.tenant_title',
    icon: Building2,
    roles: ['SYSTEM_ADMIN', 'ADMIN', 'MANAGER'],
  },
  {
    path: '/admin/system/settings',
    activePrefix: '/admin/system',
    labelKey: 'settings.system_title',
    icon: Globe,
    roles: ['SYSTEM_ADMIN'],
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
      if (active) {
        const resolved = resolveSubPath(active.path, currentPatientId);
        if (active.dynamicPath === 'patient-detail') {
          const contextual = pathname.match(/^\/patients\/[^/]+\/(access|setup)(?:\/|$)/);
          if (contextual) return `${resolved}/${contextual[1]}`;
        }
        return resolved;
      }
      continue;
    }
    if (item.path === '/dashboard') {
      if (pathname === '/dashboard' || pathname === '/') return item.path;
      continue;
    }
    if (item.activePrefix) {
      if (
        pathname === item.activePrefix ||
        pathname.startsWith(item.activePrefix + '/') ||
        pathname === item.path
      ) {
        return item.path;
      }
      continue;
    }
    if (pathname === item.path || pathname.startsWith(item.path + '/')) return item.path;
  }
  return null;
}
