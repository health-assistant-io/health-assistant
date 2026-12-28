import { useEffect, ReactElement, cloneElement, isValidElement } from 'react';
import { Link, useNavigate, useLocation } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useAuthStore } from '../../store/slices/authSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import { useTenantStore } from '../../store/slices/tenantSlice';
import { listPatients } from '../../services/patientService';
import { PatientSelect } from '../patients';
import { Bell, Search, Settings, Menu, X, Sparkles, ArrowLeft, Link as LinkIcon, Info, UserCircle, ListChecks } from 'lucide-react';
import { useIsDesktop, useIsMobile } from '../../hooks/useMediaQuery';
import { useSyncStatus } from '../ui/SyncIndicator';
import { UserMenu, type UserMenuItem, type UserMenuStatus } from '../ui/user-menu';
import { NotificationBell } from './NotificationBell';
import { TenantSwitcher } from './TenantSwitcher';
import { Breadcrumbs } from '../ui/Breadcrumbs';
import { LayerSwitcher } from './LayerSwitcher';
import { useUIStore } from '../../store/slices/uiSlice';
import { useTenantSwitchStore } from '../../store/slices/tenantSwitchSlice';
import { uiLocaleOptions } from '../../lib/uiLanguages';

interface HeaderProps {
  /** Focused settings/admin chrome: no sidebar toggle, title breadcrumbs or
   * app-wide search chrome — one navigation context only (plan 251). */
  focused?: boolean;
}

function Header({ focused = false }: HeaderProps) {
  const { t } = useTranslation();
  const { user, logout } = useAuthStore();
  const navigate = useNavigate();
  const location = useLocation();
  const isMobile = useIsMobile();
  // Compact-header space budget: below lg the trigger drops to avatar-only
  // and the search launcher to icon-only, so the page title keeps its space
  // instead of being starved into a sliver by low-value chrome. Full identity
  // (name/email) stays in the menu panel; email returns to the trigger at lg+.
  const isDesktop = useIsDesktop();
  const { setPatients, setCurrentPatient, clearPatientContext } = usePatientStore();
  const { language, setLanguage, theme, setTheme } = useSettingsStore();
  const loadCurrentTenant = useTenantStore((s) => s.loadCurrentTenant);
  const clearTenant = useTenantStore((s) => s.clear);
  const currentTenant = useTenantStore((s) => s.currentTenant);

  const sidebarOpen = useUIStore(state => state.sidebarOpen);
  const toggleSidebar = useUIStore(state => state.toggleSidebar);
  const toggleAIDrawer = useUIStore(state => state.toggleAIDrawer);
  const pageHeaderConfig = useUIStore(state => state.pageHeaderConfig);
  const pageSearchTerm = useUIStore(state => state.pageSearchTerm);
  const setPageSearchTerm = useUIStore(state => state.setPageSearchTerm);
  const isSearchLauncherOpen = useUIStore(state => state.isSearchLauncherOpen);

  // Helper to get page title from current path (fallback if no PageHeader is used)
  const getPageTitle = () => {
    if (pageHeaderConfig?.title) return pageHeaderConfig.title;
    const path = location.pathname;
    if (path === '/' || path === '/dashboard') return t('common.dashboard');
    return t('common.app_name', 'Health Assistant');
  };

  // Load the current tenant's display name whenever the user changes
  // (login, tenant switch, exit-switch). The tenant name is not in the
  // JWT — it must be fetched via GET /tenants.
  useEffect(() => {
    if (user?.tenant_id) {
      loadCurrentTenant();
    } else {
      clearTenant();
    }
  }, [user?.tenant_id, loadCurrentTenant, clearTenant]);

  const switched = useTenantSwitchStore((s) => s.switched);
  const scopedTenant = useTenantSwitchStore((s) => s.scopedTenant);

  useEffect(() => {
    const fetchPatients = async () => {
      try {
        // We explicitly omit the tenant_id parameter so the backend uses the
        // tenant_id from the active JWT (which handles switched admin sessions correctly).
        const response = await listPatients(undefined, 100);
        const items = response.items || [];
        setPatients(items);

        // Refresh or auto-select patient
        if (items.length > 0) {
          const current = usePatientStore.getState().currentPatient;

          // Logic 1: If current user is linked to a patient, that patient MUST be the context
          const linkedPatient = items.find((p: any) => p.user_id === user?.id);

          if (linkedPatient) {
            if (!current || current.id !== linkedPatient.id) {
              setCurrentPatient(linkedPatient);
              return; // Priority 1 satisfied
            }
          }

          // Logic 2: If no link but we have a stale context from another tenant, clear it
          if (current && !items.find(p => p.id === current.id)) {
            setCurrentPatient(null);
            return;
          }

          // Logic 3: If no patient is selected yet and we are an admin, we don't auto-select random patients
          // Only auto-select if it's the ONLY patient in the tenant (Home user context) or we are capturing screenshots
          if (!current && (items.length === 1 || window.__HA_SCREENSHOT_CAPTURE__)) {
            setCurrentPatient(items[0]);
          }

          // Update existing currentPatient data if it was already correct
          if (current) {
            const latest = items.find(p => p.id === current.id);
            if (latest) {
              // Update if there are meaningful differences
              if (latest.mrn !== current.mrn ||
                  latest.birth_date !== current.birth_date ||
                  JSON.stringify(latest.name) !== JSON.stringify(current.name)) {
                setCurrentPatient(latest);
              }
            }
          }
        } else {
          // No patients available at all
          setCurrentPatient(null);
        }
      } catch (error) {
        console.error("Failed to fetch patients for header dropdown:", error);
        // Tenant boundary fail-closed: a failed/offline patient fetch must not
        // leave a stale patient context from another tenant in memory. This is
        // an in-memory clear only — queued offline drafts/outbox stay intact.
        clearPatientContext();
      }
    };

    fetchPatients();
  }, [user?.tenant_id, setPatients, setCurrentPatient, clearPatientContext, switched]); // Re-fetch when user tenant or switched status changes

  // Sync pill state (offline flag + Dexie outbox queue) — the same
  // signals the standalone SyncIndicator renders, mapped to the shared
  // UserMenu status contract.
  const { isOnline, pendingCount, syncingCount } = useSyncStatus();

  const menuStatus: UserMenuStatus = !isOnline
    ? { label: t('common.status_offline'), tone: 'warning' }
    : syncingCount > 0
      ? { label: t('common.status_syncing'), tone: 'info' }
      : pendingCount > 0
        ? { label: t('common.status_pending', { count: pendingCount }), tone: 'warning' }
        : { label: t('common.status_synced'), tone: 'success' };

  const roleBadgeLabel =
    user?.role === 'SYSTEM_ADMIN' ? t('common.role_system_admin') :
    user?.role === 'ADMIN' ? t('common.role_admin') :
    user?.role === 'MANAGER' ? t('common.role_manager') :
    t('common.role_user');

  const menuItems: UserMenuItem[] = [
    { id: '/profile', label: t('common.profile'), icon: UserCircle },
    { id: '/setup/wizard', label: t('setup.role.title'), icon: ListChecks },
    { id: '/settings', label: t('common.settings'), icon: Settings },
    { id: '/notifications', label: t('common.notifications'), icon: Bell },
    { id: '/settings/integrations', label: t('common.integrations'), icon: LinkIcon },
    { id: '/about', label: t('common.about'), icon: Info },
  ];

  const isAdminChrome = focused && location.pathname.startsWith('/admin/');
  const scopeLabel = location.pathname.startsWith('/admin/system')
    ? t('settings.system_title')
    : location.pathname.startsWith('/admin/tenant')
      ? t('settings.tenant_title')
      : t('settings.user_header');
  const tenantDisplayName = switched
    ? (scopedTenant?.name ?? '—')
    : (currentTenant?.name ?? (user?.role === 'SYSTEM_ADMIN' ? t('common.system_admin') : '—'));

  const userMenuSwitcher = (
    <div className="flex flex-col gap-2">
      <TenantSwitcher className="w-full" />
      {!isAdminChrome && (
        <div className="space-y-1 sm:hidden">
          <p className="px-1 text-[11px] font-semibold text-muted-fg dark:text-dark-muted">
            {t('common.switch_patient_menu', 'Switch patient')}
          </p>
          <PatientSelect className="border-none bg-transparent shadow-none" align="right" />
        </div>
      )}
    </div>
  );

  if (focused) {
    return (
      <header className="sticky top-0 z-[var(--ha-z-header)] flex min-w-0 items-center justify-between gap-2 border-b border-[var(--as-border)] bg-[var(--as-surface)] px-2 py-2 shadow-xs safe-top sm:gap-3 sm:px-4 md:px-6">
        <div className="flex min-w-0 flex-1 items-center gap-1.5 sm:gap-2 xl:gap-3">
          <button
            type="button"
            onClick={() => navigate(-1)}
            aria-label={t('common.back')}
            title={t('common.back')}
            className="inline-flex size-9 min-h-6 min-w-6 shrink-0 items-center justify-center rounded-[var(--as-radius)] text-[var(--as-muted-fg)] transition-colors hover:bg-[var(--as-secondary)] hover:text-[var(--as-fg)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)] sm:hidden"
          >
            <ArrowLeft className="size-5" aria-hidden="true" />
          </button>
          <Link
            to="/"
            aria-label={t('common.app_name', 'Health Assistant')}
            className="hidden min-w-0 items-center gap-2 rounded-[var(--as-radius)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)] sm:inline-flex"
          >
            <img
              src="/icon.png"
              className="size-7 shrink-0"
              alt=""
              aria-hidden="true"
            />
            <span className="hidden truncate text-sm font-semibold text-[var(--as-fg)] 2xl:inline">
              {t('common.app_name', 'Health Assistant')}
            </span>
          </Link>
          <div className="hidden min-w-0 sm:flex">
            <LayerSwitcher />
          </div>
          {(pageHeaderConfig?.title || focused) && (
            <div className="flex min-w-0 flex-1 items-center gap-2" data-testid="focused-header-title">
              {pageHeaderConfig?.icon && (
                <span className="hidden size-7 shrink-0 items-center justify-center overflow-hidden rounded-[var(--as-radius)] bg-[var(--as-primary-tint)] text-[var(--as-primary)] sm:inline-flex [&>svg]:size-4" aria-hidden="true">
                  {isValidElement(pageHeaderConfig.icon) && pageHeaderConfig.icon.type === 'img'
                    ? pageHeaderConfig.icon
                    : cloneElement(pageHeaderConfig.icon as ReactElement, { className: 'size-4' })}
                </span>
              )}
              <div className="min-w-0 flex-1">
                {pageHeaderConfig?.title && (
                  <p className="truncate text-sm font-semibold leading-tight text-[var(--as-fg)]">
                    {pageHeaderConfig.title}
                  </p>
                )}
                {pageHeaderConfig?.subtitle && (
                  <div className="hidden truncate text-[11px] leading-tight text-[var(--as-muted-fg)] sm:block">
                    {pageHeaderConfig.subtitle}
                  </div>
                )}
                {pageHeaderConfig?.breadcrumbs && pageHeaderConfig.breadcrumbs.length > 0 && (
                  <div className="hidden lg:block" data-testid="focused-header-breadcrumbs">
                    <Breadcrumbs
                      items={pageHeaderConfig.breadcrumbs}
                      currentLabel={pageHeaderConfig.title}
                    />
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
        <div className="flex min-w-0 shrink-0 items-center gap-1 sm:gap-2 xl:gap-3">
          {isAdminChrome ? (
            <div className="hidden min-w-0 items-center gap-1 md:flex md:gap-1.5 xl:gap-2" data-testid="admin-header-context">
              <span className="min-w-0 max-w-[4.5rem] truncate text-xs font-bold text-[var(--as-fg)] lg:max-w-[10rem] 2xl:max-w-[12rem]" data-testid="admin-header-tenant">
                {tenantDisplayName}
              </span>
              <span className="inline-flex shrink-0 items-center rounded-full border border-[var(--as-border)] bg-[var(--as-background,var(--as-surface))] px-2 py-0.5 text-[10px] font-semibold text-[var(--as-muted-fg)]" data-testid="admin-header-role">
                {roleBadgeLabel}
              </span>
              <span className="inline-flex shrink-0 items-center rounded-full bg-[var(--as-primary-tint)] px-2 py-0.5 text-[10px] font-bold text-[var(--as-primary-on-tint)]" data-testid="admin-header-scope">
                {scopeLabel}
              </span>
            </div>
          ) : (
            <div className="hidden min-w-0 sm:flex sm:max-w-[9rem] md:max-w-[11rem] lg:max-w-none">
              <PatientSelect />
            </div>
          )}
          <NotificationBell />
          <UserMenu
            user={isDesktop ? { email: user?.email, role: user?.role } : { role: user?.role }}
            roleBadge={roleBadgeLabel}
            labels={{ openMenu: isDesktop && user?.email ? `${t('common.account')} ${user.email}` : t('common.account'), account: t('common.account') }}
            switcher={userMenuSwitcher}
            status={menuStatus}
            language={language}
            onLanguageChange={setLanguage}
            languages={uiLocaleOptions.map((option) => ({
              id: option.value,
              label: option.label,
              description: option.description,
              ariaLabel: option.ariaLabel,
            }))}
            theme={theme === 'dark' ? 'dark' : 'light'}
            onThemeChange={(next) => setTheme(next === 'dark' ? 'dark' : 'light')}
            themeLabels={{ dark: t('common.dark_mode') }}
            items={menuItems}
            onItemSelect={(id) => navigate(id)}
            onLogout={() => { void logout(); }}
            logoutLabel={t('common.logout')}
            contentClassName="w-64 overflow-visible"
          />
        </div>
      </header>
    );
  }

  return (
    <header className="bg-white dark:bg-dark-surface border-b border-gray-100 dark:border-dark-border px-2 sm:px-4 md:px-6 py-2 md:py-2.5 safe-top flex min-w-0 items-center justify-between gap-2 z-[var(--ha-z-header)] sticky top-0 shadow-xs transition-all duration-300 motion-reduce:transition-none">
      <div className="flex items-center space-x-1 sm:space-x-2 md:space-x-4 min-w-0">
        {/* Mobile/Tablet Sidebar Toggle */}
        <button
          type="button"
          onClick={toggleSidebar}
          aria-label={sidebarOpen ? t('nav.close_sidebar') : t('nav.open_sidebar')}
          aria-expanded={sidebarOpen}
          aria-controls="app-sidebar-nav"
          className="lg:hidden p-2 -ml-2 text-muted-fg hover:text-gray-600 dark:text-dark-muted dark:hover:text-dark-text transition-colors shrink-0 inline-flex min-h-6 min-w-6 items-center justify-center"
        >
          {sidebarOpen ? <X className="h-6 w-6" aria-hidden="true" /> : <Menu className="h-6 w-6" aria-hidden="true" />}
        </button>

        {/* Phone back affordance when the page declares one (WCAG 2.5.8 ≥24×24). */}
        {pageHeaderConfig?.showBackButton && (
          <button
            type="button"
            onClick={() => navigate(-1)}
            title={t('common.back')}
            aria-label={t('common.back')}
            data-testid="phone-back-button"
            className="sm:hidden inline-flex size-9 min-h-6 min-w-6 shrink-0 items-center justify-center rounded-xl text-muted-fg hover:text-blue-600 dark:hover:text-blue-400 transition-colors hover:bg-gray-50 dark:hover:bg-dark-surface"
          >
            <ArrowLeft className="w-5 h-5" aria-hidden="true" />
          </button>
        )}

        {/* Dynamic Header Section (Title/Icon/Back) — hidden on phones where
            the page's own PageHeader renders the visible title; truncates
            (never wraps) from sm up. */}
        <div className="hidden sm:flex items-center bg-gray-50/50 dark:bg-dark-bg/30 p-1.5 pr-3 sm:pr-4 rounded-2xl border border-gray-100/50 dark:border-dark-border/20 backdrop-blur-xs shadow-xs min-w-0 sm:min-w-32 max-w-sm sm:max-w-md">
          {pageHeaderConfig?.showBackButton && (
            <>
              <button
                type="button"
                onClick={() => navigate(-1)}
                className="hidden sm:flex w-9 h-9 items-center justify-center text-muted-fg hover:text-blue-600 dark:hover:text-blue-400 transition-all hover:bg-white dark:hover:bg-dark-surface rounded-xl active:scale-90 group/back ml-0.5 shrink-0"
                title={t('common.back')}
                aria-label={t('common.back')}
              >
                <ArrowLeft className="w-5 h-5 group-hover/back:-translate-x-1 transition-transform" aria-hidden="true" />
              </button>
              <div className="hidden sm:block w-px h-6 bg-gray-200/60 dark:bg-dark-border/60 mx-2 shrink-0" />
            </>
          )}

          <div className="flex items-center space-x-3 min-w-0">
            {pageHeaderConfig?.icon && (
              <div className={`hidden sm:flex w-9 h-9 ${isValidElement(pageHeaderConfig.icon) && pageHeaderConfig.icon.type === 'img' ? '' : 'bg-blue-600'} rounded-xl items-center justify-center text-white border border-blue-500/20 shadow-md shrink-0 overflow-hidden`}>
                {isValidElement(pageHeaderConfig.icon) && pageHeaderConfig.icon.type === 'img' ? (
                  pageHeaderConfig.icon
                ) : (
                  cloneElement(pageHeaderConfig.icon as ReactElement, { className: "w-5 h-5" })
                )}
              </div>
            )}
            <div className="flex flex-col min-w-0">
              {pageHeaderConfig?.breadcrumbs && (
                <div className="hidden lg:block">
                  <Breadcrumbs
                    items={pageHeaderConfig.breadcrumbs}
                    currentLabel={pageHeaderConfig.title}
                  />
                </div>
              )}
              <p className="text-sm sm:text-base md:text-lg font-black text-brand-navy dark:text-dark-text tracking-tight leading-tight sm:leading-none truncate" title={getPageTitle()}>
                {getPageTitle()}
              </p>
              {pageHeaderConfig?.subtitle && (
                <div className="hidden sm:block truncate text-muted-fg dark:text-dark-muted text-[9px] font-bold uppercase tracking-[0.2em] mt-1 leading-normal [&_[data-patient-age-chip]]:hidden" title={typeof pageHeaderConfig.subtitle === 'string' ? pageHeaderConfig.subtitle : undefined}>
                  {pageHeaderConfig.subtitle}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Right Section: Global Tools ONLY (Actions moved to Toolbar) */}
      <div className="flex min-w-0 shrink-0 items-center space-x-1 sm:space-x-2 md:space-x-4">
        {/* Mobile Search Toggle */}
        <button
          type="button"
          className={`md:hidden p-2 transition-colors relative inline-flex min-h-6 min-w-6 items-center justify-center ${pageSearchTerm && !isSearchLauncherOpen ? 'text-blue-600 dark:text-blue-400' : 'text-muted-fg hover:text-fg'}`}
          onClick={() => useUIStore.getState().setSearchLauncherOpen(true)}
          aria-label={t('common.search')}
          title={t('common.search')}
          aria-haspopup="dialog"
          aria-expanded={isSearchLauncherOpen}
        >
          <Search className="h-5 w-5" aria-hidden="true" />
          {pageSearchTerm && !isSearchLauncherOpen && (
            <span className="absolute top-1 right-1 w-2 h-2 bg-blue-500 rounded-full border border-white dark:border-dark-surface" />
          )}
        </button>

        {/* Global Patient Selector */}
        <div className="hidden sm:flex items-center">
          <PatientSelect />
        </div>

        <div className="flex items-center space-x-1 md:space-x-2">
          {/* Desktop Search Launcher Button */}
          <div className="hidden md:flex items-center">
            {pageSearchTerm && !isSearchLauncherOpen ? (
              <div className="flex items-stretch bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800 rounded-xl min-h-[36px]">
                <button
                  type="button"
                  onClick={() => useUIStore.getState().setSearchLauncherOpen(true)}
                  className="flex items-center pl-2 pr-1.5 py-1 text-blue-700 dark:text-blue-400 hover:bg-blue-100 dark:hover:bg-blue-900/40 rounded-l-xl transition-colors text-left"
                  title={t('common.edit_search', 'Edit search')}
                >
                  <Search className="w-3.5 h-3.5 shrink-0 mt-0.5 self-start" aria-hidden="true" />
                  <span className="text-[10px] sm:text-xs font-bold w-16 sm:w-24 md:w-32 whitespace-normal wrap-break-word line-clamp-2 leading-tight ml-1.5">
                    {pageSearchTerm}
                  </span>
                </button>
                <div className="w-px bg-blue-200 dark:bg-blue-800 my-1" />
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    setPageSearchTerm('');
                  }}
                  className="flex items-center justify-center px-1.5 hover:text-blue-600 dark:hover:text-blue-300 hover:bg-blue-100 dark:hover:bg-blue-900/40 rounded-r-xl transition-colors text-blue-600 shrink-0"
                  title={t('common.clear_search', 'Clear search')}
                  aria-label={t('common.clear_search')}
                >
                  <X className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => useUIStore.getState().setSearchLauncherOpen(true)}
                className="flex items-center space-x-2 px-3 h-9 bg-gray-50 dark:bg-dark-bg border border-gray-100 dark:border-dark-border hover:border-gray-200 dark:hover:border-gray-700 rounded-xl text-muted-fg dark:text-dark-muted transition-colors active:scale-95 group"
                title={t('common.search', 'Search')}
                aria-label={t('common.search')}
                aria-haspopup="dialog"
                aria-expanded={isSearchLauncherOpen}
              >
                <Search className="w-4 h-4 group-hover:text-blue-500 transition-colors" aria-hidden="true" />
                <span className="hidden lg:inline text-xs font-medium mr-1">{t('common.search', 'Search...')}</span>
              </button>
            )}
          </div>

          <button
            type="button"
            onClick={() => isMobile ? navigate('/ai-assistant') : toggleAIDrawer()}
            className="relative p-2 text-indigo-600 hover:text-indigo-600 dark:text-indigo-400 dark:hover:text-indigo-400 transition-all hover:scale-110 active:scale-95 inline-flex min-h-6 min-w-6 items-center justify-center"
            title={t('common.ai_assistant')}
            aria-label={t('common.ai_assistant')}
          >
            <Sparkles className="h-5 w-5" aria-hidden="true" />
            <span className="absolute top-0.5 right-0.5 flex h-2 w-2">
              <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-indigo-400 opacity-75"></span>
              <span className="relative inline-flex rounded-full h-2 w-2 bg-indigo-500"></span>
            </span>
          </button>

          <NotificationBell />

          <UserMenu
            user={isDesktop ? { email: user?.email, role: user?.role } : { role: user?.role }}
            roleBadge={roleBadgeLabel}
            labels={{ openMenu: isDesktop && user?.email ? `${t('common.account')} ${user.email}` : t('common.account'), account: t('common.account') }}
            switcher={userMenuSwitcher}
            status={menuStatus}
            language={language}
            onLanguageChange={setLanguage}
            languages={uiLocaleOptions.map((option) => ({
              id: option.value,
              label: option.label,
              description: option.description,
              ariaLabel: option.ariaLabel,
            }))}
            theme={theme === 'dark' ? 'dark' : 'light'}
            onThemeChange={(next) => setTheme(next === 'dark' ? 'dark' : 'light')}
            themeLabels={{ dark: t('common.dark_mode') }}
            items={menuItems}
            onItemSelect={(id) => navigate(id)}
            onLogout={() => { void logout(); }}
            logoutLabel={t('common.logout')}
            contentClassName="w-64 overflow-visible"
          />
        </div>
      </div>

      {/* Full Screen Mobile Search Overlay removed. Replaced by SearchLauncher. */}
    </header>
  );
}

export default Header;
