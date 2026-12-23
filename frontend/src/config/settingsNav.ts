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
  Users,
  ShieldCheck,
  KeyRound,
  ScrollText,
  BookOpen,
  DatabaseZap,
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
  /** Optional i18n key for the group label above a contiguous run of items. */
  section?: string;
  sectionFallback?: string;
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
  { to: SETTINGS_NOTIFICATIONS_PATH, icon: Bell, labelKey: 'settings.nav_notifications', labelFallback: 'Notifications' },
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
  { to: '/admin/tenant/settings', icon: Building2, labelKey: 'settings.nav_general', labelFallback: 'General', end: true, section: 'settings.nav_section_general', sectionFallback: 'General', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/security', icon: Shield, labelKey: 'admin.security_policy', labelFallback: 'Security policy', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/identity', icon: Fingerprint, labelKey: 'enterprise.nav_identity', labelFallback: 'Enterprise identity', roles: ['ADMIN', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/access', icon: ShieldCheck, labelKey: 'admin.access_management', labelFallback: 'Access', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'], permissions: ['patient:grant', 'settings:read'] },
  { to: '/admin/tenant/users', icon: Users, labelKey: 'admin.users', labelFallback: 'Users', roles: ['ADMIN', 'SYSTEM_ADMIN'], permissions: ['user:read'] },
  { to: '/admin/tenant/elevations', icon: ShieldAlert, labelKey: 'elevations.nav_tenant', labelFallback: 'Elevations', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/ai-config', icon: Cpu, labelKey: 'settings.nav_ai', labelFallback: 'AI Configuration', section: 'settings.nav_section_ai_data', sectionFallback: 'AI & Data', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/data-cost', icon: Coins, labelKey: 'settings.nav_data_cost', labelFallback: 'Data & Cost', roles: ['ADMIN', 'SYSTEM_ADMIN'] },
  { to: '/admin/tenant/tools', icon: Wrench, labelKey: 'settings.nav_tools', labelFallback: 'Tools', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'] },
  { to: ADMIN_TENANT_PERSONAS_PATH, icon: Sparkles, labelKey: 'persona_editor.nav', labelFallback: 'Personas', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'], permissions: ['persona:read'] },
  { to: '/admin/tenant/seed-sources', icon: DatabaseZap, labelKey: 'seed_sources.nav', labelFallback: 'Seed sources', section: 'settings.nav_section_content_integrations', sectionFallback: 'Content & Integrations', roles: ['ADMIN', 'SYSTEM_ADMIN'], permissions: ['seed_source:read'] },
  { to: '/admin/tenant/oauth-clients', icon: KeyRound, labelKey: 'admin.api_clients', labelFallback: 'API clients', roles: ['ADMIN', 'MANAGER', 'SYSTEM_ADMIN'], permissions: ['integration:manage'] },
  { to: '/admin/tenant/audit', icon: ScrollText, labelKey: 'admin.audit_viewer', labelFallback: 'Audit log', roles: ['ADMIN', 'SYSTEM_ADMIN'], permissions: ['audit:read'] },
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
  { to: '/admin/system/settings', icon: Globe, labelKey: 'settings.nav_general', labelFallback: 'General', end: true, section: 'settings.nav_section_instance', sectionFallback: 'Instance', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/tenants', icon: Building2, labelKey: 'admin.system_tenants', labelFallback: 'Tenants', roles: ['SYSTEM_ADMIN'], permissions: ['tenant:read'] },
  { to: '/admin/system/users', icon: Users, labelKey: 'admin.users', labelFallback: 'Users', roles: ['SYSTEM_ADMIN'], permissions: ['user:read'] },
  { to: '/admin/system/elevations', icon: ShieldAlert, labelKey: 'elevations.nav_system', labelFallback: 'Instance elevations', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/seed-sources', icon: DatabaseZap, labelKey: 'seed_sources.nav', labelFallback: 'Seed sources', section: 'settings.nav_section_content', sectionFallback: 'Content', roles: ['SYSTEM_ADMIN'], permissions: ['seed_source:read'] },
  { to: '/admin/system/catalogs', icon: BookOpen, labelKey: 'admin.catalog_import', labelFallback: 'Catalog import', roles: ['SYSTEM_ADMIN'], permissions: ['catalog:read', 'seed_source:read'] },
  { to: '/admin/system/anatomy-atlas', icon: Bone, labelKey: 'settings.nav_anatomy_atlas', labelFallback: 'Anatomy Atlas', roles: ['SYSTEM_ADMIN'], permissions: ['catalog:read'] },
  { to: '/admin/system/ai-config', icon: Cpu, labelKey: 'settings.nav_ai', labelFallback: 'AI Configuration', section: 'settings.nav_section_ai_data', sectionFallback: 'AI & Data', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/data-cost', icon: Coins, labelKey: 'settings.nav_data_cost', labelFallback: 'Data & Cost', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/tools', icon: Wrench, labelKey: 'settings.nav_tools', labelFallback: 'Tools', roles: ['SYSTEM_ADMIN'] },
  { to: ADMIN_SYSTEM_PERSONAS_PATH, icon: Sparkles, labelKey: 'persona_editor.nav', labelFallback: 'Personas', roles: ['SYSTEM_ADMIN'], permissions: ['persona:read'] },
  { to: '/admin/system/storage', icon: HardDrive, labelKey: 'settings.nav_storage', labelFallback: 'Storage', roles: ['SYSTEM_ADMIN'] },
  { to: '/admin/system/integrations', icon: Plug, labelKey: 'common.integrations', labelFallback: 'Integrations', section: 'settings.nav_section_integrations', sectionFallback: 'Integrations', roles: ['SYSTEM_ADMIN'], permissions: ['integration:manage'] },
];

export const systemSettingsHeader: SettingsNavHeader = {
  icon: Globe,
  titleKey: 'settings.system_title',
  titleFallback: 'System Settings',
};
