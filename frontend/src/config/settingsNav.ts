import type { LucideIcon } from 'lucide-react';
import {
  Bell,
  UserCircle,
  Shield,
  Palette,
  Cpu,
  Coins,
  Plug,
  Download,
  Building2,
  Globe,
  Bone,
  Wrench,
  Fingerprint,
  HardDrive,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react';
import {
  ADMIN_SYSTEM_PERSONAS_PATH,
  ADMIN_TENANT_PERSONAS_PATH,
  SETTINGS_APPEARANCE_PATH,
  SETTINGS_EXPORT_IMPORT_PATH,
  SETTINGS_GENERAL_PATH,
  SETTINGS_NOTIFICATIONS_PATH,
  SETTINGS_PERSONAS_PATH,
} from './settingsRoutes';

/**
 * Role values as used at runtime (uppercase — see authSlice). Kept as a local
 * string union so this registry has no dependency on the (inconsistent) role
 * type definitions scattered across the codebase.
 */
export type SettingsRole = 'SYSTEM_ADMIN' | 'ADMIN' | 'MANAGER' | 'USER';

/**
 * A single entry in a settings sidebar. Pure data — the shell renders it.
 *
 * - `labelKey`     i18n key (with `labelFallback` if missing).
 * - `roles`        optional gate; item is hidden for users whose role isn't listed.
 * - `permissions`  optional gate; item is hidden unless the access mirror holds
 *                  any of these (ADR 0054 — the real permission, not the role).
 * - `end`          forwarded to NavLink — set on an index/landing route so it
 *                  doesn't stay "active" when a sibling is selected.
 */
export interface SettingsNavItem {
  to: string;
  icon: LucideIcon;
  labelKey: string;
  labelFallback: string;
  roles?: SettingsRole[];
  permissions?: string[];
  end?: boolean;
}

/**
 * Optional header rendered above the nav list — typically a level badge
 * (icon + title) that tells the user which scope they're editing.
 */
export interface SettingsNavHeader {
  icon: LucideIcon;
  titleKey: string;
  titleFallback: string;
}

/**
 * User-level ("My Settings"). Reaches across to /profile and /settings/*.
 * Export & Import is gated by the patient export permission so a plain USER
 * can export their own record; the page hides wider scopes itself.
 */
export const userSettingsNav: SettingsNavItem[] = [
  { to: SETTINGS_GENERAL_PATH, icon: SlidersHorizontal, labelKey: 'settings.nav_general', labelFallback: 'General', end: true },
  { to: '/profile', icon: UserCircle, labelKey: 'settings.nav_profile', labelFallback: 'Profile', end: true },
  { to: '/settings/security', icon: Shield, labelKey: 'settings.nav_security', labelFallback: 'Security' },
  { to: SETTINGS_APPEARANCE_PATH, icon: Palette, labelKey: 'settings.appearance_short', labelFallback: 'Appearance & Visualization' },
  { to: SETTINGS_NOTIFICATIONS_PATH, icon: Bell, labelKey: 'notifications.settings_tab', labelFallback: 'Notifications' },
  { to: '/settings/ai-config', icon: Cpu, labelKey: 'settings.nav_ai', labelFallback: 'AI Configuration' },
  { to: SETTINGS_PERSONAS_PATH, icon: Sparkles, labelKey: 'persona_editor.nav', labelFallback: 'Personas', permissions: ['persona:read'] },
  { to: '/settings/integrations', icon: Plug, labelKey: 'common.integrations', labelFallback: 'Integrations' },
  { to: SETTINGS_EXPORT_IMPORT_PATH, icon: Download, labelKey: 'backup.title', labelFallback: 'Export & Import', permissions: ['export:patient'] },
];

export const userSettingsHeader: SettingsNavHeader = {
  icon: UserCircle,
  titleKey: 'settings.user_header',
  titleFallback: 'My Settings',
};

/**
 * Tenant-level ("Tenant Settings"). General tiered defaults + AI config.
 *
 * Note: there is no tenant-scoped integrations admin page today — integrations
 * are enabled per-patient at user level and globally toggled at system level.
 * When a tenant integrations view is added, append one entry here.
 */
export const tenantSettingsNav: SettingsNavItem[] = [
  { to: '/admin/tenant/settings', icon: Building2, labelKey: 'settings.nav_general', labelFallback: 'General', end: true },
  { to: '/admin/tenant/security', icon: Shield, labelKey: 'admin.security_policy', labelFallback: 'Security policy' },
  { to: '/admin/tenant/identity', icon: Fingerprint, labelKey: 'enterprise.nav_identity', labelFallback: 'Enterprise identity', roles: ['ADMIN', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/elevations', icon: ShieldAlert, labelKey: 'elevations.nav_tenant', labelFallback: 'Elevations', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/ai-config', icon: Cpu, labelKey: 'settings.nav_ai', labelFallback: 'AI Configuration' },
  { to: '/admin/tenant/data-cost', icon: Coins, labelKey: 'settings.nav_data_cost', labelFallback: 'Data & Cost', roles: ['ADMIN', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/tools', icon: Wrench, labelKey: 'settings.nav_tools', labelFallback: 'Tools' },
  { to: ADMIN_TENANT_PERSONAS_PATH, icon: Sparkles, labelKey: 'persona_editor.nav', labelFallback: 'Personas', permissions: ['persona:read'] },
];

export const tenantSettingsHeader: SettingsNavHeader = {
  icon: Building2,
  titleKey: 'settings.tenant_title',
  titleFallback: 'Tenant Settings',
};

/**
 * System-level ("System Settings"). General tiered defaults + the global
 * configuration surfaces (AI, integrations, ontology, taxonomy, atlas).
 */
export const systemSettingsNav: SettingsNavItem[] = [
  { to: '/admin/system/settings', icon: Globe, labelKey: 'settings.nav_general', labelFallback: 'General', end: true },
  { to: '/admin/system/ai-config', icon: Cpu, labelKey: 'settings.nav_ai', labelFallback: 'AI Configuration' },
  { to: '/admin/system/data-cost', icon: Coins, labelKey: 'settings.nav_data_cost', labelFallback: 'Data & Cost', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/storage', icon: HardDrive, labelKey: 'settings.nav_storage', labelFallback: 'Storage', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/tools', icon: Wrench, labelKey: 'settings.nav_tools', labelFallback: 'Tools' },
  { to: ADMIN_SYSTEM_PERSONAS_PATH, icon: Sparkles, labelKey: 'persona_editor.nav', labelFallback: 'Personas', permissions: ['persona:read'] },
  { to: '/admin/system/integrations', icon: Plug, labelKey: 'common.integrations', labelFallback: 'Integrations' },
  { to: '/admin/system/elevations', icon: ShieldAlert, labelKey: 'elevations.nav_system', labelFallback: 'Instance elevations', roles: ['SYSTEM_ADMIN'] },
  // Catalogs moved to top-level nav (/catalogs, all users) — Phase C.
  { to: '/admin/anatomy-atlas', icon: Bone, labelKey: 'settings.nav_anatomy_atlas', labelFallback: 'Anatomy Atlas' },
];

export const systemSettingsHeader: SettingsNavHeader = {
  icon: Globe,
  titleKey: 'settings.system_title',
  titleFallback: 'System Settings',
};
