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
