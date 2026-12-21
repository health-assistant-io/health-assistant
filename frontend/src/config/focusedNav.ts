/**
 * Route grammar for the focused settings/admin chrome (plan 251 §2D /
 * ADR-0086): on these route groups the primary app sidebar/header nav is
 * unmounted so exactly one settings/admin navigation is visible.
 */
const FOCUSED_SETTINGS_PREFIXES = [
  '/settings',
  '/profile',
  '/admin/tenant',
  '/admin/system',
] as const;

function matchesPrefix(pathname: string, prefix: string): boolean {
  return pathname === prefix || pathname.startsWith(`${prefix}/`);
}

export function isFocusedSettingsPath(pathname: string): boolean {
  return FOCUSED_SETTINGS_PREFIXES.some((prefix) => matchesPrefix(pathname, prefix));
}

/**
 * Legacy admin paths outside the settings families (old bookmarks such as
 * /admin/audit and /admin/anatomy-atlas redirect into a scope shell). Kept
 * so an in-flight redirect still renders the focused chrome once.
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

/**
 * Navigation layers: the main application workspace and the three focused
 * settings surfaces. Remember the last route visited per layer so switching
 * layers is deterministic (not "the previous page loaded").
 */
export type NavigationLayer = 'app' | 'user-settings' | 'tenant-settings' | 'system-settings';

const LAYER_DEFAULTS: Record<NavigationLayer, string> = {
  app: '/dashboard',
  'user-settings': '/settings/general',
  'tenant-settings': '/admin/tenant/settings',
  'system-settings': '/admin/system/settings',
};

const lastLayerPaths: Partial<Record<NavigationLayer, string>> = {};

export function layerForPath(pathname: string): NavigationLayer {
  if (matchesPrefix(pathname, '/admin/system')) return 'system-settings';
  if (matchesPrefix(pathname, '/admin/tenant')) return 'tenant-settings';
  if (matchesPrefix(pathname, '/settings') || matchesPrefix(pathname, '/profile')) {
    return 'user-settings';
  }
  return 'app';
}

/** Record the latest route (path + search) for its layer. Legacy admin
 * redirect paths (/admin/audit, /admin/anatomy-atlas) are ignored so they
 * never become an app-layer return target. */
export function recordLayerPath(pathWithSearch: string): void {
  const pathname = pathWithSearch.split(/[?#]/, 1)[0];
  if (
    pathname.startsWith('/admin/') &&
    !matchesPrefix(pathname, '/admin/system') &&
    !matchesPrefix(pathname, '/admin/tenant')
  ) {
    return;
  }
  lastLayerPaths[layerForPath(pathname)] = pathWithSearch;
}

export function getLayerTarget(layer: NavigationLayer): string {
  return lastLayerPaths[layer] ?? LAYER_DEFAULTS[layer];
}

export function resetLayerPaths(): void {
  for (const key of Object.keys(lastLayerPaths) as NavigationLayer[]) {
    delete lastLayerPaths[key];
  }
}

/** Compatibility aliases for the old single-app-path helpers. */
export function getLastNonFocusedPath(): string | null {
  return lastLayerPaths.app ?? null;
}

export function resetLastNonFocusedPath(): void {
  resetLayerPaths();
}

export function recordNonFocusedPath(path: string): void {
  lastLayerPaths.app = path;
}
