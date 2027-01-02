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

export function matchesPrefix(pathname: string, prefix: string): boolean {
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

const MAX_LAYER_PATH_LENGTH = 2048;

const FORBIDDEN_PATHS = [
  '/no-access',
  '/not-found',
  '/login',
  '/ux-matrix-route-not-found',
] as const;

const APP_ROUTE_PATTERNS: RegExp[] = [
  /^\/$/,
  /^\/setup\/wizard$/,
  /^\/dashboard$/,
  /^\/calendar$/,
  /^\/alerts$/,
  /^\/allergies$/,
  /^\/allergies\/details\/[^/]+$/,
  /^\/notifications$/,
  /^\/notifications\/[^/]+$/,
  /^\/analytics\/correlative$/,
  /^\/biomarkers$/,
  /^\/catalogs$/,
  /^\/biomarkers\/catalog$/,
  /^\/vaccines\/catalog$/,
  /^\/allergies\/catalog$/,
  /^\/biomarkers\/details\/[^/]+$/,
  /^\/biomarkers\/details\/[^/]+\/[^/]+$/,
  /^\/biomarkers\/[^/]+$/,
  /^\/documents$/,
  /^\/documents\/[^/]+$/,
  /^\/examinations$/,
  /^\/examinations\/categories$/,
  /^\/examinations\/upload$/,
  /^\/examinations\/[^/]+$/,
  /^\/examinations\/[^/]+\/[^/]+$/,
  /^\/task-monitor$/,
  /^\/patients$/,
  /^\/patients\/[^/]+\/setup$/,
  /^\/patients\/[^/]+$/,
  /^\/patients\/[^/]+\/[^/]+$/,
  /^\/events$/,
  /^\/events\/[^/]+$/,
  /^\/anatomy$/,
  /^\/anatomy\/[^/]+$/,
  /^\/medications$/,
  /^\/vaccinations$/,
  /^\/medications\/catalog$/,
  /^\/medications\/details\/[^/]+$/,
  /^\/doctors$/,
  /^\/doctors\/[^/]+$/,
  /^\/organizations$/,
  /^\/organizations\/[^/]+$/,
  /^\/ai-assistant$/,
  /^\/ai-assistant\/[^/]+$/,
  /^\/integrations\/[^/]+\/connected$/,
  /^\/about$/,
];

const USER_SETTINGS_ROUTE_PATTERNS: RegExp[] = [
  /^\/profile$/,
  /^\/settings$/,
  /^\/settings\/general$/,
  /^\/settings\/security$/,
  /^\/settings\/appearance$/,
  /^\/settings\/notifications$/,
  /^\/settings\/ai-config$/,
  /^\/settings\/integrations$/,
  /^\/settings\/integrations\/[^/]+$/,
  /^\/settings\/personas$/,
  /^\/settings\/personas\/new$/,
  /^\/settings\/personas\/[^/]+$/,
  /^\/settings\/export-import$/,
];

const TENANT_ROUTE_PATTERNS: RegExp[] = [
  /^\/admin\/tenant\/settings$/,
  /^\/admin\/tenant\/security$/,
  /^\/admin\/tenant\/identity$/,
  /^\/admin\/tenant\/access$/,
  /^\/admin\/tenant\/users$/,
  /^\/admin\/tenant\/users\/[^/]+$/,
  /^\/admin\/tenant\/elevations$/,
  /^\/admin\/tenant\/ai-config$/,
  /^\/admin\/tenant\/data-cost$/,
  /^\/admin\/tenant\/tools$/,
  /^\/admin\/tenant\/personas$/,
  /^\/admin\/tenant\/personas\/new$/,
  /^\/admin\/tenant\/personas\/[^/]+$/,
  /^\/admin\/tenant\/seed-sources$/,
  /^\/admin\/tenant\/oauth-clients$/,
  /^\/admin\/tenant\/audit$/,
];

const SYSTEM_ROUTE_PATTERNS: RegExp[] = [
  /^\/admin\/system\/settings$/,
  /^\/admin\/system\/tenants$/,
  /^\/admin\/system\/tenants\/[^/]+$/,
  /^\/admin\/system\/users$/,
  /^\/admin\/system\/users\/[^/]+$/,
  /^\/admin\/system\/storage$/,
  /^\/admin\/system\/ai-config$/,
  /^\/admin\/system\/data-cost$/,
  /^\/admin\/system\/tools$/,
  /^\/admin\/system\/personas$/,
  /^\/admin\/system\/personas\/new$/,
  /^\/admin\/system\/personas\/[^/]+$/,
  /^\/admin\/system\/integrations$/,
  /^\/admin\/system\/catalogs$/,
  /^\/admin\/system\/seed-sources$/,
  /^\/admin\/system\/elevations$/,
  /^\/admin\/system\/anatomy-atlas$/,
];

const IGNORED_APP_LAYER_PATHS = ['/notifications/settings'] as const;

function matchesRouteList(pathname: string, patterns: RegExp[]): boolean {
  return patterns.some((pattern) => pattern.test(pathname));
}

export function isKnownAppPath(pathname: string): boolean {
  if (isFocusedSettingsPath(pathname)) return false;
  if (IGNORED_APP_LAYER_PATHS.some((ignored) => matchesPrefix(pathname, ignored))) return false;
  return matchesRouteList(pathname, APP_ROUTE_PATTERNS);
}

function isKnownUserSettingsPath(pathname: string): boolean {
  return matchesRouteList(pathname, USER_SETTINGS_ROUTE_PATTERNS);
}

function isKnownTenantSettingsPath(pathname: string): boolean {
  return matchesRouteList(pathname, TENANT_ROUTE_PATTERNS);
}

function isKnownSystemSettingsPath(pathname: string): boolean {
  return matchesRouteList(pathname, SYSTEM_ROUTE_PATTERNS);
}

export function layerForPath(pathname: string): NavigationLayer {
  if (matchesPrefix(pathname, '/admin/system')) return 'system-settings';
  if (matchesPrefix(pathname, '/admin/tenant')) return 'tenant-settings';
  if (matchesPrefix(pathname, '/settings') || matchesPrefix(pathname, '/profile')) {
    return 'user-settings';
  }
  return 'app';
}

function knownLayerForPath(pathname: string): NavigationLayer | null {
  if (isKnownAppPath(pathname)) return 'app';
  if (isKnownUserSettingsPath(pathname)) return 'user-settings';
  if (isKnownTenantSettingsPath(pathname)) return 'tenant-settings';
  if (isKnownSystemSettingsPath(pathname)) return 'system-settings';
  return null;
}

function hasUnsafeChars(value: string): boolean {
  if (value.includes('\\') || /\s/.test(value)) return true;
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

function normalizeLayerPath(input: string): { path: string; layer: NavigationLayer } | null {
  if (typeof input !== 'string' || input.length === 0 || input.length > MAX_LAYER_PATH_LENGTH) {
    return null;
  }
  const withoutHash = input.split('#', 1)[0];
  if (!withoutHash.startsWith('/') || withoutHash.startsWith('//')) return null;
  if (hasUnsafeChars(withoutHash)) return null;
  if (/%(?:2f|5c|00|2e|25)/i.test(withoutHash)) return null;
  let decoded: string;
  try {
    decoded = decodeURIComponent(withoutHash);
  } catch {
    return null;
  }
  if (decoded.length === 0 || decoded.length > MAX_LAYER_PATH_LENGTH) return null;
  if (!decoded.startsWith('/') || decoded.startsWith('//')) return null;
  if (decoded.includes('#')) return null;
  if (hasUnsafeChars(decoded)) return null;
  const queryIndex = decoded.indexOf('?');
  const pathname = queryIndex >= 0 ? decoded.slice(0, queryIndex) : decoded;
  if (pathname.includes('//')) return null;
  if (pathname.split('/').some((segment) => segment === '.' || segment === '..')) return null;
  if (FORBIDDEN_PATHS.some((forbidden) => matchesPrefix(pathname, forbidden))) return null;
  if (IGNORED_APP_LAYER_PATHS.some((ignored) => matchesPrefix(pathname, ignored))) return null;
  if (pathname.startsWith('/admin/') && layerForPath(pathname) === 'app') return null;
  const layer = knownLayerForPath(pathname);
  if (!layer) return null;
  if (layerForPath(pathname) !== layer) return null;
  return { path: decoded, layer };
}

const lastLayerPaths: Partial<Record<NavigationLayer, string>> = {};

function rawPathnameOf(input: string): string | null {
  if (typeof input !== 'string' || !input.startsWith('/')) return null;
  const withoutHash = input.split('#', 1)[0];
  const withoutQuery = withoutHash.split('?', 1)[0];
  try {
    return decodeURIComponent(withoutQuery);
  } catch {
    return withoutQuery;
  }
}

function shouldClearAppTarget(pathname: string | null): boolean {
  if (!pathname) return false;
  if (layerForPath(pathname) !== 'app') return false;
  if (pathname.startsWith('/admin/')) return false;
  if (FORBIDDEN_PATHS.some((forbidden) => matchesPrefix(pathname, forbidden))) return false;
  if (IGNORED_APP_LAYER_PATHS.some((ignored) => matchesPrefix(pathname, ignored))) return false;
  return true;
}

/** Record the latest route (path + search) for its layer. Only validated
 * internal routes of known app/settings layers are remembered; retired admin
 * redirect paths, cross-layer redirect stubs and external/encoded forms are
 * ignored. An unknown app-layer 404 clears the app-layer target so focused
 * Back falls back to the dashboard. */
export function recordLayerPath(pathWithSearch: string): void {
  const normalized = normalizeLayerPath(pathWithSearch);
  if (!normalized) {
    if (shouldClearAppTarget(rawPathnameOf(pathWithSearch))) {
      delete lastLayerPaths.app;
    }
    return;
  }
  lastLayerPaths[normalized.layer] = normalized.path;
}

function readLayerTarget(layer: NavigationLayer): string | null {
  const stored = lastLayerPaths[layer];
  if (!stored) return null;
  const normalized = normalizeLayerPath(stored);
  if (!normalized || normalized.layer !== layer) {
    delete lastLayerPaths[layer];
    return null;
  }
  return normalized.path;
}

export function getLayerTarget(layer: NavigationLayer): string {
  return readLayerTarget(layer) ?? LAYER_DEFAULTS[layer];
}

/** Single app return target for focused shells: the last valid app-layer
 * route, else the dashboard. */
export function getAppReturnTarget(): string {
  return readLayerTarget('app') ?? LAYER_DEFAULTS.app;
}

export function resetLayerPaths(): void {
  for (const key of Object.keys(lastLayerPaths) as NavigationLayer[]) {
    delete lastLayerPaths[key];
  }
}

/** Compatibility aliases for the old single-app-path helpers. */
export function getLastNonFocusedPath(): string | null {
  return readLayerTarget('app');
}

export function resetLastNonFocusedPath(): void {
  resetLayerPaths();
}

export function recordNonFocusedPath(path: string): void {
  const normalized = normalizeLayerPath(path);
  if (normalized) {
    if (normalized.layer === 'app') lastLayerPaths.app = normalized.path;
    return;
  }
  if (shouldClearAppTarget(rawPathnameOf(path))) {
    delete lastLayerPaths.app;
  }
}

export interface LayerBoundarySnapshot {
  tenantId: string | null | undefined;
  role: string | null | undefined;
  claimsSwitched: boolean | null | undefined;
  accessTenantId: string | null | undefined;
  storeSwitched: boolean | null | undefined;
  scopedTenantId: string | null | undefined;
}

function isKnownBoundaryValue(value: string | boolean | null | undefined): boolean {
  return value !== null && value !== undefined && value !== '';
}

/** Reset tracker for session/tenant/role boundaries: initial mount and
 * unknown→known hydration are skipped; any known value changing resets. */
export function createLayerBoundaryTracker(): (next: LayerBoundarySnapshot) => boolean {
  let previous: LayerBoundarySnapshot | null = null;
  return (next: LayerBoundarySnapshot): boolean => {
    if (previous === null) {
      previous = { ...next };
      return false;
    }
    const identityWasUnknown = !isKnownBoundaryValue(previous.role) || !isKnownBoundaryValue(previous.tenantId);
    const identityNowKnown = isKnownBoundaryValue(next.role) && isKnownBoundaryValue(next.tenantId);
    if (identityWasUnknown && identityNowKnown) {
      previous = { ...next };
      return false;
    }
    const changed = (Object.keys(next) as Array<keyof LayerBoundarySnapshot>).some((key) => {
      const prev = previous![key];
      return isKnownBoundaryValue(prev) && prev !== next[key];
    });
    previous = { ...next };
    return changed;
  };
}

/** Applies one session/tenant/role boundary snapshot through the tracker and
 * resets layer memory when a known value changed. Shared by the App effect
 * and boundary tests so the reset wiring is identical. */
export function applyLayerBoundaryUpdate(
  tracker: (next: LayerBoundarySnapshot) => boolean,
  snapshot: LayerBoundarySnapshot,
): boolean {
  const changed = tracker(snapshot);
  if (changed) resetLayerPaths();
  return changed;
}
