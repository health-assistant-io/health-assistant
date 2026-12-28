import { useEffect, useLayoutEffect, useRef } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft } from 'lucide-react';
import { selectSessionRole, useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import type { SettingsNavItem, SettingsNavHeader } from '../../config/settingsNav';
import { getAppReturnTarget } from '../../config/focusedNav';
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
 * (paths + i18n keys + role/permission gating) onto the controlled library
 * component and renders the matched child route in the content pane.
 *
 * This is the ONE navigation visible on settings/admin routes. The library
 * `back` slot renders the single back control, targeting the last valid
 * app-layer route (falling back to the dashboard).
 */
function SettingsShell({ nav, header }: SettingsShellProps) {
  const { t } = useTranslation();
  const sessionRole = useAuthStore(selectSessionRole);
  const isHydrated = useAccessStore((s) => s.isHydrated);
  const permissions = useAccessStore((s) => s.permissions);
  const location = useLocation();
  const navigate = useNavigate();

  const items: LibraryNavItem[] = nav
    .filter((item) => !item.roles || (sessionRole != null && item.roles.includes(sessionRole)))
    .filter((item) => !item.permissions || item.permissions.some((p) => permissions.has(p)))
    .map(({ to, icon, labelKey, labelFallback, section, sectionFallback }) => ({
      id: to,
      icon,
      label: t(labelKey, labelFallback),
      section: section ? t(section, sectionFallback ?? section) : undefined,
    }));

  // Longest matching segment-safe prefix wins so nested sections highlight.
  const active = items
    .filter((item) => location.pathname === item.id || location.pathname.startsWith(`${item.id}/`))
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
    if (focusedOnMount.current || !isHydrated || items.length === 0) return;
    const activeNav = rootRef.current?.querySelector<HTMLElement>(
      '[data-as="settings-shell-navitem"][aria-current="page"]',
    );
    if (!activeNav) return;
    focusedOnMount.current = true;
    activeNav.focus({ preventScroll: true });
  }, [isHydrated, items.length, active]);

  const HeaderIcon = header?.icon;
  const scopeBanner = header ? (
    <div
      data-testid="settings-shell-scope"
      className="mb-3 flex min-w-0 items-center gap-2 text-xs font-bold uppercase tracking-wide text-muted-fg dark:text-dark-muted md:hidden"
    >
      {HeaderIcon && <HeaderIcon className="size-4 shrink-0" aria-hidden="true" />}
      <span className="min-w-0 truncate">{t(header.titleKey, header.titleFallback)}</span>
    </div>
  ) : null;
  const backLabel = t('common.back');
  const goBack = () => navigate(getAppReturnTarget());
  const navAriaLabel = t('settings.nav_aria', 'Settings sections');
  const navClassName = 'lg:top-0 lg:max-h-[calc(100vh-3.5rem)] lg:overflow-y-auto [&>[data-as=\'settings-shell-back\']]:sticky [&>[data-as=\'settings-shell-back\']]:top-0 [&>[data-as=\'settings-shell-back\']]:z-[var(--ha-z-control)] [&>[data-as=\'settings-shell-back\']]:bg-[var(--as-surface)]';

  if (!isHydrated) {
    return (
      <div ref={rootRef} className="contents">
        <div data-as="settings-shell">
          <div data-as="settings-shell-body">
            <nav
              data-as="settings-shell-nav"
              data-testid="settings-shell-skeleton"
              role="status"
              aria-busy="true"
              aria-label={t('common.checking_access')}
              className="min-w-0 overflow-hidden"
            >
              <div data-as="settings-shell-navbox" className={navClassName}>
                <p className="px-3 py-2 text-xs font-semibold text-[var(--as-muted-fg)]">
                  {t('common.checking_access')}
                </p>
                <div className="flex flex-col gap-1.5 px-3 py-1" aria-hidden="true">
                  {Array.from({ length: 5 }).map((_, index) => (
                    <span key={index} className="block h-8 w-full rounded-[var(--as-radius)] bg-[var(--as-muted)]" />
                  ))}
                </div>
              </div>
            </nav>
            <div data-as="settings-shell-content">
              {scopeBanner}
              <Outlet />
            </div>
          </div>
        </div>
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div ref={rootRef} className="contents">
        <div data-as="settings-shell">
          <div data-as="settings-shell-body">
            <nav
              data-as="settings-shell-nav"
              data-testid="settings-nav"
              aria-label={navAriaLabel}
              className="min-w-0"
            >
              <div data-as="settings-shell-navbox" className={navClassName}>
                <button
                  type="button"
                  data-as="settings-shell-back"
                  onClick={goBack}
                  className="mb-2 inline-flex min-h-9 w-full cursor-pointer items-center gap-2 rounded-[var(--as-radius)] px-3 py-2 text-start text-sm font-medium text-[var(--as-fg)] transition-colors hover:bg-[var(--as-secondary)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--as-focus-ring)] max-sm:min-h-11 motion-reduce:transition-none"
                >
                  <ArrowLeft className="size-4 shrink-0" aria-hidden="true" />
                  <span className="min-w-0 truncate">{backLabel}</span>
                </button>
                {header && (
                  <div data-as="settings-shell-navheader">
                    {HeaderIcon && (
                      <HeaderIcon className="size-5 shrink-0 text-[var(--as-primary)]" aria-hidden="true" />
                    )}
                    <span className="truncate text-sm font-bold text-[var(--as-fg)]">
                      {t(header.titleKey, header.titleFallback)}
                    </span>
                  </div>
                )}
                <p
                  data-testid="settings-nav-empty"
                  role="status"
                  className="px-3 py-2 text-xs text-[var(--as-muted-fg)]"
                >
                  {t('settings.nav_empty')}
                </p>
              </div>
            </nav>
            <div data-as="settings-shell-content">
              {scopeBanner}
              <Outlet />
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div ref={rootRef} className="contents">
      <LibrarySettingsShell
        nav={items}
        active={active ?? ''}
        onNavigate={(id) => navigate(id)}
        navAriaLabel={navAriaLabel}
        navTestId="settings-nav"
        navClassName={navClassName}
        back={{ label: backLabel, onBack: goBack }}
        header={
          header
            ? { icon: header.icon, title: t(header.titleKey, header.titleFallback) }
            : undefined
        }
      >
        {scopeBanner}
        <Outlet />
      </LibrarySettingsShell>
    </div>
  );
}

export default SettingsShell;
