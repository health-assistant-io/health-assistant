import { Link, useLocation, useNavigate } from 'react-router-dom';
import { X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { SidebarNav, type NavItem } from '@neuronection/assistant-ui';
import { useUIStore } from '../../store/slices/uiSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { selectSessionRole, useAuthStore } from '../../store/slices/authSlice';
import { useIsTablet, useIsShortViewport, useMediaQuery } from '../../hooks/useMediaQuery';
import CreateMenu from '../ui/CreateMenu';
import { Breadcrumbs } from '../ui/Breadcrumbs';
import { SidebarFooter } from './SidebarFooter';
import { MAIN_NAV, filterNavByRole, resolveActiveNavId, resolveSubPath } from '../../config/mainNav';
import { useAccessStore } from '../../store/slices/accessSlice';

interface SidebarProps {
  /** True when the sidebar is hosted inside the mobile dialog shell: the
   * dialog owns the close affordance/backdrop. */
  embedded?: boolean;
}

function Sidebar({ embedded = false }: SidebarProps) {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const setSidebarOpen = useUIStore(state => state.setSidebarOpen);
  const sidebarOpen = useUIStore(state => state.sidebarOpen);
  const sidebarCollapsed = useUIStore(state => state.sidebarCollapsed);
  // On mobile/tablet (< lg) the sidebar is always fully expanded — the
  // collapsed icon-only mode is a desktop space-saving feature only.
  const isMobileView = useIsTablet();
  const effectiveCollapsed = sidebarCollapsed && !isMobileView;
  const isShort = useIsShortViewport();
  const is768Height = useMediaQuery('(max-height: 800px)');
  const compact = isShort || is768Height;
  const toggleSidebarCollapse = useUIStore(state => state.toggleSidebarCollapse);
  const { currentPatient } = usePatientStore();
  const sessionRole = useAuthStore(selectSessionRole);
  const isHydrated = useAccessStore((s) => s.isHydrated);
  const permissions = useAccessStore((s) => s.permissions);
  const can = useCallback((permission: string) => permissions.has(permission), [permissions]);
  const pageHeaderConfig = useUIStore(state => state.pageHeaderConfig);
  const rootRef = useRef<HTMLDivElement>(null);
  const [expandedIds, setExpandedIds] = useState<string[]>([]);

  const items = useMemo<NavItem[]>(
    () =>
      filterNavByRole(MAIN_NAV, sessionRole ?? undefined, can).map((item) => ({
        id: item.path,
        label: t(item.labelKey),
        icon: item.icon,
        children: item.subItems?.map((sub) => ({
          id: resolveSubPath(sub.path, currentPatient?.id),
          label: t(sub.labelKey),
          section: sub.section ? t(sub.section) : undefined,
        })),
      })),
    [t, sessionRole, can, currentPatient?.id],
  );

  const activeId = resolveActiveNavId(
    location.pathname,
    location.search,
    currentPatient?.id,
    sessionRole ?? undefined,
    can,
  );

  const activeOwnerId = useMemo(() => {
    if (!activeId) return null;
    const owner = items.find((item) =>
      item.children?.some(
        (child) => child.id === activeId || activeId.startsWith(`${child.id}/`),
      ),
    );
    return owner?.id ?? null;
  }, [items, activeId]);

  // Collapse groups the user is not in; the active group expands on route
  // changes so the current item is reachable without growing the sidebar.
  useEffect(() => {
    setExpandedIds(activeOwnerId ? [activeOwnerId] : []);
  }, [activeOwnerId, location.pathname]);

  // Keep the active item visible inside the scrollable navigation region
  // (768px-tall laptops, long grouped nav).
  useEffect(() => {
    const active = rootRef.current?.querySelector<HTMLElement>(
      '[data-as-nav-item][aria-current="page"]',
    );
    if (!active || typeof active.scrollIntoView !== 'function') return;
    const reduceMotion = typeof window.matchMedia === 'function'
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    active.scrollIntoView({
      block: 'nearest',
      inline: 'nearest',
      behavior: reduceMotion ? 'auto' : 'smooth',
    });
  }, [activeId, expandedIds, location.pathname]);

  const handleExpandedIdsChange = useCallback((next: string[]) => {
    setExpandedIds((current) => {
      if (next.length === 0) return [];
      const opened = next.find((id) => !current.includes(id));
      if (opened) return [opened];
      return next.slice(-1);
    });
  }, []);

  if (!isHydrated) {
    return (
      <div id="app-sidebar-nav" ref={rootRef} className="contents">
        <div
          role="status"
          aria-busy="true"
          aria-label={t('common.checking_access')}
          data-testid="sidebar-skeleton"
          className={`flex h-full min-w-0 flex-col border-r border-[var(--as-border)] bg-[var(--as-surface)] p-3 ${embedded ? 'w-full' : effectiveCollapsed ? 'w-20' : 'w-64 sm:w-72 lg:w-64'}`}
        >
          <span className="sr-only">{t('common.checking_access')}</span>
          <div className="mb-4 flex items-center gap-3 px-1">
            <span className="h-9 w-9 shrink-0 rounded-lg bg-[var(--as-muted)]" aria-hidden="true" />
            {!effectiveCollapsed && <span className="h-4 w-28 rounded bg-[var(--as-muted)]" aria-hidden="true" />}
          </div>
          <div className="flex flex-col gap-2" aria-hidden="true">
            {Array.from({ length: 6 }).map((_, index) => (
              <span key={index} className="block h-8 w-full rounded-[var(--as-radius)] bg-[var(--as-muted)]" />
            ))}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div id="app-sidebar-nav" ref={rootRef} className="contents">
      <SidebarNav
        items={items}
        activeId={activeId}
        onNavigate={(id) => navigate(id)}
        collapsed={effectiveCollapsed}
        onCollapsedChange={() => toggleSidebarCollapse()}
        collapsible
        expandedIds={expandedIds}
        onExpandedIdsChange={handleExpandedIdsChange}
        labels={{
          navAria: t('nav.primary', 'Main navigation'),
          expand: t('nav.expand_sidebar', 'Expand Sidebar'),
          collapse: t('nav.collapse_sidebar', 'Collapse Sidebar'),
          openGroup: t('nav.open_group', 'Open navigation group'),
        }}
        compact={compact}
        className={`${embedded ? 'w-full' : effectiveCollapsed ? 'w-20' : 'w-64 sm:w-72 lg:w-64'} bg-white dark:bg-dark-surface border-gray-100 dark:border-dark-border shadow-lg lg:shadow-none safe-top safe-bottom isolate`}
        header={
          <>
            {/* Mobile close button — centered on the outer right edge */}
            {!embedded && sidebarOpen && !effectiveCollapsed && (
              <button
                type="button"
                onClick={() => setSidebarOpen(false)}
                aria-label={t('nav.close_sidebar', 'Close sidebar')}
                className="lg:hidden absolute top-1/2 -translate-y-1/2 -right-4 z-[var(--ha-z-control)] w-8 h-8 min-h-6 min-w-6 flex items-center justify-center rounded-lg bg-white dark:bg-dark-surface ring-1 ring-black/5 dark:ring-white/10 shadow-md text-muted-fg hover:text-gray-900 dark:hover:text-white hover:shadow-lg hover:scale-105 active:scale-95 transition-all duration-150 motion-reduce:transition-none"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            )}

            <div className={`p-4 sm:p-6 flex items-center ${effectiveCollapsed ? 'justify-center' : 'justify-start'} mt-2 mb-2 sm:mb-4`}>
              <Link to="/" className="flex items-center space-x-3 hover:opacity-80 transition-opacity">
                <img src="/icon.png" className="w-9 h-9 shrink-0" alt="Health Assistant Logo" />
                {!effectiveCollapsed && <span className="text-xl font-bold text-brand-navy dark:text-white truncate">Health Assistant</span>}
              </Link>
            </div>

            {/* Current page breadcrumb path — mobile/tablet only. On desktop (lg+)
                the path renders in the header bar instead. */}
            {!effectiveCollapsed && pageHeaderConfig?.breadcrumbs && pageHeaderConfig.breadcrumbs.length > 0 && (
              <div className="lg:hidden px-4 sm:px-6 pb-3 -mt-1 mb-1 border-b border-gray-50 dark:border-white/5">
                <Breadcrumbs
                  items={pageHeaderConfig.breadcrumbs}
                  currentLabel={pageHeaderConfig.title}
                />
              </div>
            )}
          </>
        }
        footer={
          <div className="space-y-2">
            <CreateMenu collapsed={effectiveCollapsed} />
            {!effectiveCollapsed && !compact && (
              <div
                aria-hidden
                className="mt-2 h-px bg-linear-to-r from-transparent via-gray-200 to-transparent dark:via-dark-border"
              />
            )}
            <div className={effectiveCollapsed || compact ? undefined : 'pt-3'}>
              <SidebarFooter collapsed={effectiveCollapsed} compact={compact} />
            </div>
          </div>
        }
      />
    </div>
  );
}

export default Sidebar;
