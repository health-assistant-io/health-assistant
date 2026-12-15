import { Navigate } from 'react-router-dom';

/**
 * Declared route grammar for the user settings rail (ADR-0080: web products
 * declare route or query grammar per product; health uses routes). Kept in one
 * module so the router, the nav preset and the route tests cannot drift.
 */
export const SETTINGS_GENERAL_PATH = '/settings/general';
export const SETTINGS_APPEARANCE_PATH = '/settings/appearance';
export const SETTINGS_NOTIFICATIONS_PATH = '/settings/notifications';
export const SETTINGS_EXPORT_IMPORT_PATH = '/settings/export-import';
export const SETTINGS_PERSONAS_PATH = '/settings/personas';
export const ADMIN_TENANT_PERSONAS_PATH = '/admin/tenant/personas';
export const ADMIN_SYSTEM_PERSONAS_PATH = '/admin/system/personas';

/** The list route for each persona surface (plan 87c T5). */
export function personaListPath(scope: 'user' | 'tenant' | 'system'): string {
  if (scope === 'tenant') return ADMIN_TENANT_PERSONAS_PATH;
  if (scope === 'system') return ADMIN_SYSTEM_PERSONAS_PATH;
  return SETTINGS_PERSONAS_PATH;
}

/** The full-page editor route for one persona (`/new` when no id). */
export function personaEditorPath(
  scope: 'user' | 'tenant' | 'system',
  personaId?: string,
): string {
  const base = personaListPath(scope);
  return personaId ? `${base}/${personaId}` : `${base}/new`;
}

/**
 * Route guard for export/import: a plain USER holds `export:patient` for
 * their own record (BUG-010). Group/system scopes are hidden inside the page
 * unless `export:group`/`export:system` is held.
 */
export const EXPORT_IMPORT_PERMISSION = 'export:patient';

/** Canonical landing for `/settings` after plan 82 H2. */
export const SETTINGS_LANDING_PATH = SETTINGS_GENERAL_PATH;

/**
 * Legacy `/settings` landing. Exported as a component so the app router and the
 * redirect test exercise the same definition instead of two copies.
 */
export const SettingsLandingRedirect = () => <Navigate to={SETTINGS_LANDING_PATH} replace />;
