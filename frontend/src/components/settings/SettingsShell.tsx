import { useEffect, useLayoutEffect, useRef } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import type { SettingsNavItem, SettingsNavHeader, SettingsRole } from '../../config/settingsNav';
import {
  SettingsShell as LibrarySettingsShell,
  type SettingsNavItem as LibraryNavItem,
} from '@neuronection/assistant-ui';

interface SettingsShellProps {
  /** Sidebar entries (already scoped to this level). Role-gated items are filtered here. */
  nav: SettingsNavItem[];
  /** Optional level badge rendered above the nav (icon + scope title). */
  header?: SettingsNavHeader;
}

/**
 * Route glue around the library `SettingsShell`: maps the app's nav preset
 * (paths + i18n keys + role gating) onto the controlled library component and
 * renders the matched child route in the content pane.
 *
 * Plan 251 (ADR-0086): this is the ONE navigation visible on settings/admin
 * routes — the app shell unmounts the primary sidebar there and the library
 * `back` slot renders the history-aware Back to app control.
 */
function SettingsShell({ nav, header }: SettingsShellProps) {
  const { t } = useTranslation();
  const { user } = useAuthStore();
  const userRole = user?.role as SettingsRole | undefined;
  const permissions = useAccessStore((s) => s.permissions);
  const location = useLocation();
  const navigate = useNavigate();

  const items: LibraryNavItem[] = nav
    .filter((item) => !userRole || !item.roles || item.roles.includes(userRole))
    .filter((item) => !item.permissions || item.permissions.some((p) => permissions.has(p)))
    .map(({ to, icon, labelKey, labelFallback, section, sectionFallback }) => ({
      id: to,
      icon,
      label: t(labelKey, labelFallback),
      section: section ? t(section, sectionFallback ?? section) : undefined,
    }));

  // Longest matching prefix wins so nested sections highlight correctly.
  const active = items
    .filter((item) => location.pathname.startsWith(item.id))
    .sort((a, b) => b.id.length - a.id.length)[0]?.id;

  // Reset the scroll container on tab change so the sticky nav rail always
  // sits at the same offset — without this it drifts with stale scroll
  // positions from the previous (longer) tab.
  const rootRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const main = rootRef.current?.closest('main');
    if (main && typeof main.scrollTo === 'function') {
      main.scrollTo({ top: 0 });
    }
  }, [location.pathname]);

  // Move focus into the settings navigation when the focused chrome mounts
  // (entering settings from the app shell). Route changes inside the shell
  // keep the user's current focus.
  const focusedOnMount = useRef(false);
  useEffect(() => {
    if (focusedOnMount.current) return;
    focusedOnMount.current = true;
    const activeNav = rootRef.current?.querySelector<HTMLElement>(
      '[data-as="settings-shell-navitem"][aria-current="page"]',
    );
    activeNav?.focus();
  }, []);

  const HeaderIcon = header?.icon;

  return (
    <div ref={rootRef} className="contents">
      <LibrarySettingsShell
        nav={items}
        active={active}
        onNavigate={(id) => navigate(id)}
        navAriaLabel={t('settings.nav_aria', 'Settings sections')}
        navTestId="settings-nav"
        navClassName="lg:top-0 lg:max-h-[calc(100vh-3.5rem)] lg:overflow-y-auto"
        header={
          header
            ? { icon: header.icon, title: t(header.titleKey, header.titleFallback) }
            : undefined
        }
      >
        {header && (
          <div
            data-testid="settings-shell-scope"
            className="mb-3 flex min-w-0 items-center gap-2 text-xs font-bold uppercase tracking-wide text-muted-fg dark:text-dark-muted md:hidden"
          >
            {HeaderIcon && <HeaderIcon className="size-4 shrink-0" aria-hidden="true" />}
            <span className="min-w-0 truncate">{t(header.titleKey, header.titleFallback)}</span>
          </div>
        )}
        <Outlet />
      </LibrarySettingsShell>
    </div>
  );
}

export default SettingsShell;
