/**
 * Route grammar for the focused settings/admin chrome (plan 251 §2D /
 * ADR-0086): on these route groups the primary app sidebar/header nav is
 * unmounted so exactly one settings/admin navigation is visible.
 */
const FOCUSED_SETTINGS_PREFIXES = [
  '/settings',
  '/profile',
  '/admin/tenant/settings',
  '/admin/tenant/security',
  '/admin/tenant/identity',
  '/admin/tenant/elevations',
  '/admin/tenant/ai-config',
  '/admin/tenant/data-cost',
  '/admin/tenant/tools',
  '/admin/tenant/personas',
  '/admin/system/settings',
  '/admin/system/storage',
  '/admin/system/ai-config',
  '/admin/system/data-cost',
  '/admin/system/tools',
  '/admin/system/personas',
  '/admin/system/integrations',
  '/admin/system/catalogs',
  '/admin/system/seed-sources',
  '/admin/system/elevations',
  '/admin/anatomy-atlas',
] as const;

function matchesPrefix(pathname: string, prefix: string): boolean {
  return pathname === prefix || pathname.startsWith(`${prefix}/`);
}

export function isFocusedSettingsPath(pathname: string): boolean {
  return FOCUSED_SETTINGS_PREFIXES.some((prefix) => matchesPrefix(pathname, prefix));
}

/**
 * Full-page admin dashboards outside the settings shell (users, tenants,
 * audit, …). They also drop the primary app nav and show one focused admin
 * header with Back to admin home.
 */
export function isAdminDashboardPath(pathname: string): boolean {
  return pathname.startsWith('/admin/') && !isFocusedSettingsPath(pathname);
}

export function isFocusedChromePath(pathname: string): boolean {
  return isFocusedSettingsPath(pathname) || isAdminDashboardPath(pathname);
}

/** Fallback admin home per admin route family (deep-link Back target). */
export function adminHomeFor(pathname: string): string {
  return pathname.startsWith('/admin/system')
    ? '/admin/system/settings'
    : '/admin/tenant/settings';
}

// Last non-settings route seen by the mounted app shell. Used for the
// history-aware Back control (direct deep links fall back to the product
// home / admin home).
let lastNonFocusedPath: string | null = null;

export function recordNonFocusedPath(path: string): void {
  lastNonFocusedPath = path;
}

export function getLastNonFocusedPath(): string | null {
  return lastNonFocusedPath;
}

export function resetLastNonFocusedPath(): void {
  lastNonFocusedPath = null;
}
