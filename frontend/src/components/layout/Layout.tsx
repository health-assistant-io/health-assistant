import { Outlet } from 'react-router-dom';
import { ErrorBoundary } from '../ErrorBoundary';
import { LoadingState } from '../ui/LoadingState';
import { routeContentKey } from '../../utils/routeTransitions';
import Header from './Header';
import Sidebar from './Sidebar';
import TenantSwitchBanner from './TenantSwitchBanner';
import DemoBanner from './DemoBanner';
import TraditionalChineseNotice from './TraditionalChineseNotice';
import { AIDrawer } from './AIDrawer';
import { SetupWizardDrawer } from '../setup/SetupWizardDrawer';
import { ConfirmationModal } from '../ui/ConfirmationModal';
import { SearchLauncher } from '../ui/SearchLauncher';
import { useUIStore } from '../../store/slices/uiSlice';
import { Suspense, useEffect, useLayoutEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { PanelModal } from '@neuronection/assistant-ui';
import { useIsTablet } from '../../hooks/useMediaQuery';
import {
  isAdminDashboardPath,
  isFocusedSettingsPath,
  recordLayerPath,
} from '../../config/focusedNav';

function Layout() {
  const { t } = useTranslation();
  const sidebarOpen = useUIStore(state => state.sidebarOpen);
  const setSidebarOpen = useUIStore(state => state.setSidebarOpen);
  const setSidebarCollapsed = useUIStore(state => state.setSidebarCollapsed);
  const sidebarCollapsed = useUIStore(state => state.sidebarCollapsed);
  const setLastNonAiPath = useUIStore(state => state.setLastNonAiPath);
  const aiDrawerOpen = useUIStore(state => state.aiDrawerOpen);
  const setAIDrawerOpen = useUIStore(state => state.setAIDrawerOpen);
  const isMobileNav = useIsTablet();
  const location = useLocation();
  const focusedSettings = isFocusedSettingsPath(location.pathname);
  const adminDashboard = isAdminDashboardPath(location.pathname);
  const focused = focusedSettings || adminDashboard;

  const mainRef = useRef<HTMLElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const routeKey = routeContentKey(location.pathname);
  const lastWidthCategory = useRef<'small' | 'medium' | 'large' | null>(null);
  const wasAutoCollapsed = useRef(false);

  // Auto-collapse sidebar on smaller desktop screens
  useEffect(() => {
    const handleResize = () => {
      const width = window.innerWidth;
      let currentCategory: 'small' | 'medium' | 'large';

      if (width < 1024) currentCategory = 'small';
      else if (width < 1280) currentCategory = 'medium';
      else currentCategory = 'large';

      // Only trigger state changes when crossing a breakpoint category
      if (lastWidthCategory.current !== currentCategory) {
        if (currentCategory === 'medium') {
          if (!sidebarCollapsed) {
            setSidebarCollapsed(true);
            wasAutoCollapsed.current = true;
          }
        } else if (currentCategory === 'large') {
          if (sidebarCollapsed && wasAutoCollapsed.current) {
            setSidebarCollapsed(false);
          }
          wasAutoCollapsed.current = false;
        }
        lastWidthCategory.current = currentCategory;
      }
    };

    handleResize();
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, [setSidebarCollapsed, sidebarCollapsed]);

  // Reset auto-collapse flag if user manually toggles sidebar
  useEffect(() => {
    const width = window.innerWidth;
    // If user expands it while in medium range, or collapses it while in large range,
    // it's a manual action and we should stop auto-expanding/collapsing.
    if (width >= 1280 && sidebarCollapsed) {
      wasAutoCollapsed.current = false;
    }
    if (width >= 1024 && width < 1280 && !sidebarCollapsed) {
      wasAutoCollapsed.current = false;
    }
  }, [sidebarCollapsed]);

  // Page transitions reset the content scroll container, but URL-synced tab
  // switches share a route key and keep the user's scroll position.
  useLayoutEffect(() => {
    const main = mainRef.current;
    if (main && typeof main.scrollTo === 'function') {
      main.scrollTo({ top: 0 });
    } else if (main) {
      main.scrollTop = 0;
    }
  }, [routeKey]);

  // Track last non-AI path and close sidebar on navigation
  useEffect(() => {
    setSidebarOpen(false);

    if (!location.pathname.startsWith('/ai-assistant')) {
      setLastNonAiPath(location.pathname + location.search);
    }
  }, [location.pathname, location.search, setSidebarOpen, setLastNonAiPath]);

  // Remember the last visited route per navigation layer (App, My Settings,
  // Tenant Settings, System Settings) for the layer switcher.
  useEffect(() => {
    recordLayerPath(location.pathname + location.search);
  }, [location.pathname, location.search]);

  const isAiPage = location.pathname.includes('/ai-assistant');
  const isCalendarPage = location.pathname === '/calendar';

  return (
    <div className="flex h-screen bg-gray-50 dark:bg-dark-bg overflow-hidden relative">
      {/* Desktop sidebar (plan 251: one navigation context at a time). The
          mobile drawer below is composed in the library PanelModal instead. */}
      {!focused && !isMobileNav && (
        <div className="relative z-[var(--ha-z-sidebar)] shrink-0">
          <Sidebar />
        </div>
      )}

      {/* Mobile drawer (HITL-UX-01 C: current drawer structure; library
          PanelModal supplies role=dialog/aria-modal/focus trap/restore,
          Escape, scroll lock, background inert and safe overlay click). */}
      {!focused && isMobileNav && (
        <PanelModal
          open={sidebarOpen}
          onOpenChange={setSidebarOpen}
          hideHeader
          size="sm"
          aria-modal="true"
          aria-label={t('nav.primary', 'Main navigation')}
          aria-describedby={undefined}
          closeLabel={t('common.close', 'Close')}
          onOpenAutoFocus={() => {
            const active = document.activeElement;
            if (active instanceof HTMLElement && active !== document.body) {
              previousFocusRef.current = active;
            }
          }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            const target = previousFocusRef.current
              ?? document.querySelector<HTMLElement>('[aria-controls="app-sidebar-nav"]');
            target?.focus?.();
          }}
          bodyClassName="min-h-0 flex-1 overflow-hidden p-0"
          className="inset-y-0 left-0 right-auto top-0 bottom-0 h-dvh max-h-none w-[min(20rem,calc(100vw-3rem))] max-w-none rounded-none border-r border-[var(--as-border)] p-0 shadow-xl sm:inset-y-0 sm:left-0 sm:right-auto sm:my-0 sm:h-dvh sm:max-h-none sm:w-[min(20rem,calc(100vw-3rem))] sm:max-w-none sm:rounded-none sm:border-r"
        >
          <Sidebar embedded />
        </PanelModal>
      )}

      <div className="flex flex-col flex-1 min-w-0 overflow-hidden relative">
        <DemoBanner />
        <TenantSwitchBanner />
        <TraditionalChineseNotice />
        <Header focused={focused} />
        <main ref={mainRef} className={`flex-1 flex flex-col min-w-0 relative ${isAiPage || isCalendarPage ? 'bg-white dark:bg-dark-bg p-0 overflow-hidden' : 'overflow-y-auto overflow-x-hidden pt-1 sm:pt-2 md:pt-3 lg:pt-4 pb-4 sm:pb-6 md:pb-8 lg:pb-10 px-2 sm:px-4 md:px-6 lg:px-8 safe-bottom'}`}>
          <div className="flex-1 flex flex-col min-h-0 relative w-full">
            <ErrorBoundary key={routeKey}>
              <Suspense fallback={<LoadingState variant="section" />}>
                <Outlet />
              </Suspense>
            </ErrorBoundary>
          </div>
        </main>
      </div>

      <AIDrawer 
        isOpen={aiDrawerOpen} 
        onClose={() => setAIDrawerOpen(false)} 
      />
      <SearchLauncher />
      <SetupWizardDrawer />
      <ConfirmationModal />
    </div>
  );
}

export default Layout;
