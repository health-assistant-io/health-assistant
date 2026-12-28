import { Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { useEffect, useRef } from 'react';
import { lazy } from 'react';
import { useRegisterSW } from 'virtual:pwa-register/react';
// Register the unified instance adapters once at app entry (side-effect import).
// Centralizing this here avoids circular imports that arise when a component
// in an adapter's transitive chain (e.g. ExaminationCard -> AssociatedEvents
// -> ExaminationEventModal) also imports the adapters barrel.
import './features/instances/adapters';
// Register the per-type browse views (reuses purpose-built components). Kept
// separate from the data adapters so adapter modules stay UI-free (no cycles).
import './features/instances/views';
// Register the per-type single-record detail views (reuses each entity's rich
// preview, e.g. ExaminationPreview) for the InstanceCard "open" overlay.
import './features/instances/details';
import Layout from './components/layout/Layout';
/** Legacy admin URL redirect that preserves query + hash (e.g. audit filters). */
function RedirectWithSearch({ to }: { to: string }) {
  const location = useLocation();
  return <Navigate to={`${to}${location.search}${location.hash}`} replace />;
}

import { SessionGate } from './components/auth/SessionGate';
import { RequirePermission } from './components/auth/RequirePermission';
import { StepUpProvider } from './components/auth/StepUpProvider';
const RoleSetupWizard = lazy(() => import('./pages/Setup/RoleSetupWizard'));
const Dashboard = lazy(() => import('./pages/Dashboard/Dashboard'));
const AllergyList = lazy(() => import('./pages/Allergies/AllergyList'));
const AllergyDetail = lazy(() => import('./pages/Allergies/AllergyDetail'));
const BiomarkerTrends = lazy(() => import('./pages/Analytics').then(m => ({ default: m.BiomarkerTrends })));
const CorrelativeAnalytics = lazy(() => import('./pages/Analytics').then(m => ({ default: m.CorrelativeAnalytics })));
const Documents = lazy(() => import('./pages/Documents/DocumentList'));
const DocumentDetail = lazy(() => import('./pages/Documents/DocumentDetail'));
const AnatomyExplorer = lazy(() => import('./pages/Anatomy/AnatomyExplorer').then(m => ({ default: m.AnatomyExplorer })));
const Examinations = lazy(() => import('./pages/Examinations/ExaminationList'));
const ExaminationUpload = lazy(() => import('./pages/Examinations/ExaminationUpload'));
const ExaminationDetail = lazy(() => import('./pages/Examinations/ExaminationDetail'));
const ClinicalEventList = lazy(() => import('./pages/Events/ClinicalEventList'));
const ClinicalEventDetail = lazy(() => import('./pages/Events/ClinicalEventDetail'));
const TaskManager = lazy(() => import('./pages/TaskManager'));
const Patients = lazy(() => import('./pages/Patients/PatientList'));
const PatientDetail = lazy(() => import('./pages/Patients/PatientDetail'));
const PatientSetupWizard = lazy(() => import('./pages/Patients/PatientSetupWizard'));
const Doctors = lazy(() => import('./pages/Doctors/DoctorList'));
const MedicationList = lazy(() => import('./pages/Medications/MedicationList'));
const MedicationDetail = lazy(() => import('./pages/Medications/MedicationDetail'));
const CalendarPage = lazy(() => import('./pages/Calendar/CalendarPage'));
const NotificationManagement = lazy(() => import('./pages/Notifications/NotificationManagement'));
const BiomarkerDetail = lazy(() => import('./pages/Biomarkers/BiomarkerDetail'));
const AIChatPage = lazy(() => import('./pages/AI/AIChat'));
const DoctorDetail = lazy(() => import('./pages/Doctors/DoctorDetail'));
const Organizations = lazy(() => import('./pages/Organizations/OrganizationList'));
const OrganizationDetail = lazy(() => import('./pages/Organizations/OrganizationDetail'));
const AboutPage = lazy(() => import('./pages/About/AboutPage'));
const MyAccount = lazy(() => import('./pages/Account/MyAccount'));
const AppearanceSettings = lazy(() => import('./pages/Settings/AppearanceSettings'));
const NotificationPreferences = lazy(() => import('./pages/Settings/NotificationPreferences'));
const GeneralSettings = lazy(() => import('./pages/Settings/GeneralSettings'));
const Security = lazy(() => import('./pages/Settings/Security'));
const TenantSettingsPage = lazy(() => import('./pages/Admin/TenantSettings'));
const TenantSecurityPolicyPage = lazy(() => import('./pages/Admin/TenantSecurityPolicy'));
const SystemSettingsPage = lazy(() => import('./pages/Admin/SystemSettings'));
const StorageStatusPage = lazy(() => import('./pages/Admin/StorageStatus'));
const Integrations = lazy(() => import('./pages/Settings/Integrations'));
const IntegrationDetail = lazy(() => import('./pages/Settings/IntegrationDetail'));
const OAuthConnected = lazy(() => import('./pages/Settings/OAuthConnected'));
const ExportImport = lazy(() => import('./pages/Settings/ExportImport'));
import SettingsShell from './components/settings/SettingsShell';
import {
  userSettingsNav,
  userSettingsHeader,
  tenantSettingsNav,
  tenantSettingsHeader,
  systemSettingsNav,
  systemSettingsHeader,
} from './config/settingsNav';
import {
  ADMIN_SYSTEM_PERSONAS_PATH,
  ADMIN_TENANT_PERSONAS_PATH,
  EXPORT_IMPORT_PERMISSION,
  SETTINGS_APPEARANCE_PATH,
  SETTINGS_EXPORT_IMPORT_PATH,
  SETTINGS_GENERAL_PATH,
  SETTINGS_NOTIFICATIONS_PATH,
  SETTINGS_PERSONAS_PATH,
  SettingsLandingRedirect,
} from './config/settingsRoutes';
import { ToastContainer } from 'react-toastify';
import 'react-toastify/dist/ReactToastify.css';
const UserManagement = lazy(() => import('./pages/Admin/UserManagement'));
const UserDetail = lazy(() => import('./pages/Admin/UserDetail'));
const TenantManagement = lazy(() => import('./pages/Admin/TenantManagement'));
const TenantDetail = lazy(() => import('./pages/Admin/TenantDetail'));
const CatalogManagement = lazy(() => import('./pages/Admin/CatalogManagement'));
const CatalogWorkspace = lazy(() => import('./pages/Catalogs/CatalogWorkspace').then(m => ({ default: m.CatalogWorkspace })));
const VaccinationList = lazy(() => import('./pages/Vaccinations/VaccinationList').then(m => ({ default: m.VaccinationList })));
const SystemIntegrations = lazy(() => import('./pages/Admin/SystemIntegrations'));
const SeedSources = lazy(() => import('./pages/Admin/SeedSources'));
const AtlasManager = lazy(() => import('./pages/Admin/AtlasManager'));
const OAuthClients = lazy(() => import('./pages/Admin/OAuthClients'));
const AccessManagement = lazy(() => import('./pages/Admin/AccessManagement'));
const AuditViewer = lazy(() => import('./pages/Admin/AuditViewer'));
const EnterpriseIdentity = lazy(() => import('./pages/Admin/EnterpriseIdentity'));
const ElevationQueue = lazy(() => import('./pages/Admin/ElevationQueue'));
const Personas = lazy(() => import('./pages/Settings/Personas').then(m => ({ default: m.Personas })));
const PersonaEditor = lazy(() => import('./pages/Settings/Personas').then(m => ({ default: m.PersonaEditor })));
const PersonasAdmin = lazy(() => import('./pages/Admin/PersonasAdmin').then(m => ({ default: m.PersonasAdmin })));
const PersonaAdminEditor = lazy(() => import('./pages/Admin/PersonasAdmin').then(m => ({ default: m.PersonaAdminEditor })));
const NotFoundPage = lazy(() => import('./pages/NotFound/NotFoundPage'));
const NoAccessPage = lazy(() => import('./pages/NoAccess/NoAccessPage'));

const AIConfig = lazy(() => import('./pages/Settings/AIConfig').then(m => ({ default: m.AIConfig })));
const DataCost = lazy(() => import('./pages/Settings/DataCost').then(m => ({ default: m.DataCost })));
const ToolsConfig = lazy(() => import('./pages/Settings/ToolsConfig').then(m => ({ default: m.ToolsConfig })));
import { selectSessionRole, useAuthStore } from './store/slices/authSlice';
import { useAccessStore } from './store/slices/accessSlice';
import { useSettingsStore } from './store/slices/settingsSlice';
import { applyLayerBoundaryUpdate, createLayerBoundaryTracker } from './config/focusedNav';
import { getCurrentUser } from './services/userService';
import { nativeNotificationService } from './services/nativeNotificationService';
import { offlineService } from './services/offlineService';
import { useTenantSwitchStore } from './store/slices/tenantSwitchSlice';
import { useTranslation } from 'react-i18next';

function App() {
  const { t } = useTranslation();
  // Session gating (checking → authenticated | anonymous) lives in the
  // shared AuthGate via `SessionGate` below; the store flag only drives
  // the claim-sync / profile-load effects.
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
  const sessionRole = useAuthStore(selectSessionRole);
  const { user, updateUser, logout } = useAuthStore();
  const theme = useSettingsStore(state => state.theme);
  const loadSettings = useSettingsStore(state => state.loadSettings);

  // Sync effect
  useEffect(() => {
    const handleOnline = () => {
      offlineService.processQueue();
    };

    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', () => {});

    // Initial check and sync
    if (navigator.onLine) {
      offlineService.processQueue();
    }

    return () => {
      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', () => {});
    };
  }, []);

  // Register PWA service worker
  const {
    offlineReady: [offlineReady, setOfflineReady],
    needRefresh: [needRefresh, setNeedRefresh],
    updateServiceWorker,
  } = useRegisterSW({
    onRegistered(r: any) {
      console.log('SW Registered: ' + r);
    },
    onRegisterError(error: any) {
      console.log('SW registration error', error);
    },
  });

  const close = () => {
    setOfflineReady(false);
    setNeedRefresh(false);
  };

  // Request Notification Permission on login
  useEffect(() => {
    if (isAuthenticated && !nativeNotificationService.isPermissionGranted()) {
      nativeNotificationService.requestPermission();
    }
    if (isAuthenticated) {
      import('./services/conceptService').then(({ loadDocumentCategories }) =>
        loadDocumentCategories(),
      );
    }
  }, [isAuthenticated]);

  useEffect(() => {
    if (theme === 'dark') {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
  }, [theme]);

  // Sync tenant-switch state from the session claims on boot.
  // §10 (plan 16 H3): the JWT is HttpOnly — /auth/validate (via the auth
  // store's `claims`) is the source of truth; the persisted store can get
  // out of sync if localStorage was partially cleared.
  const syncTenantSwitch = useTenantSwitchStore((s) => s.syncFromToken);
  const tenantSwitchSwitched = useTenantSwitchStore((s) => s.switched);
  const scopedTenantId = useTenantSwitchStore((s) => s.scopedTenant?.id ?? null);
  const accessTenantId = useAccessStore((s) => s.tenant?.id ?? null);
  const sessionClaims = useAuthStore((s) => s.claims);
  useEffect(() => {
    if (isAuthenticated && sessionClaims) {
      syncTenantSwitch(sessionClaims);
    }
  }, [isAuthenticated, sessionClaims, syncTenantSwitch]);

  const boundaryTracker = useRef<ReturnType<typeof createLayerBoundaryTracker> | null>(null);
  if (!boundaryTracker.current) boundaryTracker.current = createLayerBoundaryTracker();
  useEffect(() => {
    if (!boundaryTracker.current) return;
    applyLayerBoundaryUpdate(boundaryTracker.current, {
      tenantId: sessionClaims?.tenant_id ?? null,
      role: sessionClaims?.role ?? null,
      claimsSwitched: sessionClaims?.switched ?? null,
      accessTenantId,
      storeSwitched: sessionClaims?.switched === true ? true : tenantSwitchSwitched,
      scopedTenantId,
    });
  }, [
    sessionClaims?.tenant_id,
    sessionClaims?.role,
    sessionClaims?.switched,
    accessTenantId,
    tenantSwitchSwitched,
    scopedTenantId,
  ]);

  useEffect(() => {
    if (isAuthenticated && !user) {
      getCurrentUser()
        .then((userData) => {
          updateUser(userData);
        })
        .catch((error) => {
          console.error('Failed to load user profile', error);
          // §10: the JWT is HttpOnly — the server-verified session claims
          // (from /auth/validate via the auth store) drive the fallback.
          if (sessionClaims) {
            // Demo mode: a /me 404 means the session is stale — the
            // daily reset wiped the DB volume + re-seeded, so the user_id
            // in this session no longer exists. Don't mask it with a
            // claims fallback; logout so /login auto-calls
            // /auth/demo-login and mints a fresh session against the
            // re-seeded data. Demo sessions carry `auth_mode: "demo"`
            // (family identity-auth §8/§13).
            if (sessionClaims.auth_mode === 'demo') {
              logout();
              return;
            }
            // Non-demo fallback: populate a minimal user object from the
            // session claims so the app remains usable (e.g. during a
            // tenant switch where /me may transiently 404).
            if (sessionClaims.user_id) {
              updateUser({
                id: sessionClaims.user_id,
                email: sessionClaims.email || '',
                role: (sessionClaims.role as any) || 'USER',
                tenant_id: sessionClaims.tenant_id || undefined,
                settings: {},
              });
            }
          }
        });
    }
  }, [isAuthenticated, user, updateUser, logout, sessionClaims]);

  useEffect(() => {
    if (isAuthenticated) {
      loadSettings();
    }
  }, [isAuthenticated, loadSettings]);

  // The shared gate owns the machine: while boot runs it renders the
  // checking splash; while anonymous it renders health's login node (the
  // `Login` page — which also hosts the first-run setup wizard and the MFA
  // step). The authenticated route tree below renders only after `boot`
  // resolved a live cookie session.
  return (
    <SessionGate>
      <StepUpProvider>
      <ToastContainer position="bottom-right" />
      <Routes>
        <Route element={<Layout />}>
          <Route path="/" element={<Navigate to="/dashboard" replace />} />
          <Route path="/setup/wizard" element={<RoleSetupWizard />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/calendar" element={<CalendarPage />} />
          <Route path="/alerts" element={<Navigate to="/allergies" replace />} />
          <Route path="/allergies" element={<AllergyList />} />
          <Route path="/allergies/details/:allergyId" element={<AllergyDetail />} />
          <Route path="/notifications" element={<NotificationManagement />} />
          <Route path="/notifications/settings" element={<Navigate to="/settings/notifications" replace />} />
          <Route path="/notifications/:tab?" element={<NotificationManagement />} />
          <Route path="/analytics/correlative" element={<CorrelativeAnalytics />} />
          <Route path="/biomarkers" element={<BiomarkerTrends />} />
          {/* Unified catalog workspace (Phase C) — replaces the per-type
              catalog pages. `/{type}/catalog` redirects to `/catalogs?type=`. */}
          <Route path="/catalogs" element={<CatalogWorkspace />} />
          <Route path="/biomarkers/catalog" element={<Navigate to="/catalogs?type=biomarker" replace />} />
          <Route path="/vaccines/catalog" element={<Navigate to="/catalogs?type=vaccine" replace />} />
          <Route path="/allergies/catalog" element={<Navigate to="/catalogs?type=allergy" replace />} />
          <Route path="/biomarkers/details/:biomarkerId/:activeTab?" element={<BiomarkerDetail />} />
          <Route path="/biomarkers/:categoryParam" element={<BiomarkerTrends />} />
          <Route path="/documents" element={<Documents />} />
          <Route path="/documents/:documentId" element={<DocumentDetail />} />
          <Route path="/examinations" element={<Examinations />} />
          <Route path="/examinations/categories" element={<Navigate to="/catalogs?type=concept" replace />} />
          <Route path="/examinations/upload" element={<ExaminationUpload />} />
          <Route path="/examinations/:examinationId/:activeTab?" element={<ExaminationDetail />} />
          <Route path="/task-monitor" element={<TaskManager />} />
          <Route path="/patients" element={<Patients />} />
          <Route path="/patients/:patientId/setup" element={<PatientSetupWizard />} />
          <Route path="/patients/:patientId/:activeTab?" element={<PatientDetail />} />
          <Route path="/events" element={<ClinicalEventList />} />
          <Route path="/events/:eventId" element={<ClinicalEventDetail />} />
          <Route path="/anatomy/:slug?" element={<AnatomyExplorer />} />
          <Route path="/medications" element={<MedicationList />} />
          <Route path="/vaccinations" element={<VaccinationList />} />
          <Route path="/medications/catalog" element={<Navigate to="/catalogs?type=medication" replace />} />
          <Route path="/medications/details/:medicationId" element={<MedicationDetail />} />
          <Route path="/doctors" element={<Doctors />} />
          <Route path="/doctors/:doctorId" element={<DoctorDetail />} />
          <Route path="/organizations" element={<Organizations />} />
          <Route path="/organizations/:organizationId" element={<OrganizationDetail />} />
          
          {/* System Administration (System Admin Only) */}
          {sessionRole === 'SYSTEM_ADMIN' && (
            <>
              {/* Catalog workspace moved to /catalogs (all users, Phase C).
                  Stale admin bookmarks redirect there. */}
              <Route path="/admin/catalogs" element={<Navigate to="/catalogs" replace />} />
              {/* Legacy system admin paths redirect into the System Settings shell. */}
              <Route path="/admin/anatomy-atlas" element={<RedirectWithSearch to="/admin/system/anatomy-atlas" />} />

              {/* Every system admin surface shares the SettingsShell navigation. */}
              <Route element={<SettingsShell nav={systemSettingsNav} header={systemSettingsHeader} />}>
                <Route path="/admin/system/settings" element={<RequirePermission permission="settings:read"><SystemSettingsPage /></RequirePermission>} />
                <Route path="/admin/system/tenants" element={<RequirePermission permission="tenant:read"><TenantManagement /></RequirePermission>} />
                <Route path="/admin/system/tenants/:tenantId" element={<RequirePermission permission="tenant:read"><TenantDetail /></RequirePermission>} />
                <Route path="/admin/system/users" element={<RequirePermission permission="user:read"><UserManagement /></RequirePermission>} />
                <Route path="/admin/system/users/:userId" element={<RequirePermission permission="user:read"><UserDetail /></RequirePermission>} />
                <Route path="/admin/system/storage" element={<RequirePermission permission="settings:read"><StorageStatusPage /></RequirePermission>} />
                <Route path="/admin/system/ai-config" element={<RequirePermission permission="ai:config_read"><AIConfig scope="global" /></RequirePermission>} />
                <Route path="/admin/system/data-cost" element={<RequirePermission permission="ai:config_read"><DataCost scope="global" /></RequirePermission>} />
                <Route path="/admin/system/tools" element={<RequirePermission permission="ai:config_read"><ToolsConfig scope="global" /></RequirePermission>} />
                <Route path={ADMIN_SYSTEM_PERSONAS_PATH} element={<RequirePermission permission="persona:read"><PersonasAdmin scope="system" /></RequirePermission>} />
                <Route path={`${ADMIN_SYSTEM_PERSONAS_PATH}/new`} element={<RequirePermission permission="persona:write"><PersonaAdminEditor scope="system" /></RequirePermission>} />
                <Route path={`${ADMIN_SYSTEM_PERSONAS_PATH}/:personaId`} element={<RequirePermission permission="persona:read"><PersonaAdminEditor scope="system" /></RequirePermission>} />
                <Route path="/admin/system/integrations" element={<RequirePermission permission="integration:manage"><SystemIntegrations /></RequirePermission>} />
                <Route path="/admin/system/catalogs" element={<RequirePermission permission={['catalog:read', 'seed_source:read']}><CatalogManagement /></RequirePermission>} />
                <Route path="/admin/system/seed-sources" element={<RequirePermission permission="seed_source:read"><SeedSources scope="system" /></RequirePermission>} />
                <Route path="/admin/system/elevations" element={<RequirePermission permission="break_glass:approve"><ElevationQueue scope="system" /></RequirePermission>} />
                <Route path="/admin/system/anatomy-atlas" element={<RequirePermission permission="catalog:read"><AtlasManager /></RequirePermission>} />
                <Route path="/admin/system/taxonomy" element={<Navigate to="/catalogs?type=concept" replace />} />
              </Route>
            </>
          )}

          {/* Tenant Management (Admin & System Admin) */}
          {(sessionRole === 'ADMIN' || sessionRole === 'MANAGER' || sessionRole === 'SYSTEM_ADMIN') && (
            <>
              {/* Legacy audit URL redirects into the Tenant Settings shell. */}
              <Route path="/admin/audit" element={<RedirectWithSearch to="/admin/tenant/audit" />} />

              {/* Every tenant admin surface shares the SettingsShell navigation. */}
              <Route element={<SettingsShell nav={tenantSettingsNav} header={tenantSettingsHeader} />}>
                <Route path="/admin/tenant/settings" element={<RequirePermission permission="settings:read"><TenantSettingsPage /></RequirePermission>} />
                <Route path="/admin/tenant/security" element={<RequirePermission permission="settings:read"><TenantSecurityPolicyPage /></RequirePermission>} />
                <Route path="/admin/tenant/identity" element={<RequirePermission permission={['settings:read', 'tenant:manage']}><EnterpriseIdentity /></RequirePermission>} />
                <Route path="/admin/tenant/access" element={<RequirePermission permission={['patient:grant', 'settings:read']}><AccessManagement /></RequirePermission>} />
                {/* user:read / integration:manage are ADMIN-side in the
                    permission baseline (ADR 0054) — MANAGER hitting these
                    paths lands on /no-access instead of a 403 loop. */}
                <Route path="/admin/tenant/users" element={<RequirePermission permission="user:read"><UserManagement /></RequirePermission>} />
                <Route path="/admin/tenant/users/:userId" element={<RequirePermission permission="user:read"><UserDetail /></RequirePermission>} />
                <Route path="/admin/tenant/elevations" element={<RequirePermission permission="break_glass:request"><ElevationQueue scope="tenant" /></RequirePermission>} />
                <Route path="/admin/tenant/ai-config" element={<RequirePermission permission="ai:config_read"><AIConfig scope="tenant" /></RequirePermission>} />
                <Route path="/admin/tenant/data-cost" element={<RequirePermission permission="ai:config_read"><DataCost scope="tenant" /></RequirePermission>} />
                <Route path="/admin/tenant/tools" element={<RequirePermission permission="ai:config_read"><ToolsConfig scope="tenant" /></RequirePermission>} />
                <Route path={ADMIN_TENANT_PERSONAS_PATH} element={<RequirePermission permission="persona:read"><PersonasAdmin scope="tenant" /></RequirePermission>} />
                <Route path={`${ADMIN_TENANT_PERSONAS_PATH}/new`} element={<RequirePermission permission="persona:write"><PersonaAdminEditor scope="tenant" /></RequirePermission>} />
                <Route path={`${ADMIN_TENANT_PERSONAS_PATH}/:personaId`} element={<RequirePermission permission="persona:read"><PersonaAdminEditor scope="tenant" /></RequirePermission>} />
                <Route path="/admin/tenant/seed-sources" element={<RequirePermission permission="seed_source:read"><SeedSources scope="tenant" /></RequirePermission>} />
                <Route path="/admin/tenant/oauth-clients" element={<RequirePermission permission="integration:manage"><OAuthClients /></RequirePermission>} />
                {/* Audit viewer (ADR 0054 phase 3 UI) — audit:read is
                    ADMIN/SYSTEM_ADMIN; MANAGER lands on /no-access. */}
                <Route path="/admin/tenant/audit" element={<RequirePermission permission="audit:read"><AuditViewer /></RequirePermission>} />
              </Route>
            </>
          )}


          <Route path="/ai-assistant/:sessionId?" element={<AIChatPage />} />
          {/* Pathless shell keeps the settings subnav mounted across ALL its
              tabs — including /profile, which previously sat outside and
              unmounted the whole shell on every Profile visit. */}
          <Route element={<SettingsShell nav={userSettingsNav} header={userSettingsHeader} />}>
            <Route path="/profile" element={<MyAccount />} />
            <Route path="/settings" element={<SettingsLandingRedirect />} />
            <Route path={SETTINGS_GENERAL_PATH} element={<GeneralSettings />} />
            <Route path="/settings/security" element={<Security />} />
            <Route path={SETTINGS_APPEARANCE_PATH} element={<AppearanceSettings />} />
            <Route path={SETTINGS_NOTIFICATIONS_PATH} element={<NotificationPreferences />} />
            <Route path="/settings/ai-config" element={<AIConfig scope="user" />} />
            <Route path="/settings/integrations" element={<Integrations />} />
            <Route path={SETTINGS_PERSONAS_PATH} element={<RequirePermission permission="persona:read"><Personas /></RequirePermission>} />
            <Route path={`${SETTINGS_PERSONAS_PATH}/new`} element={<RequirePermission permission="persona:write"><PersonaEditor /></RequirePermission>} />
            <Route path={`${SETTINGS_PERSONAS_PATH}/:personaId`} element={<RequirePermission permission="persona:read"><PersonaEditor /></RequirePermission>} />
            {/* Export/import is reachable by anyone allowed to export their
                own patient record; the page hides group/system scopes unless
                the matching export permission is held (BUG-010). */}
            <Route path={SETTINGS_EXPORT_IMPORT_PATH} element={<RequirePermission permission={EXPORT_IMPORT_PERMISSION}><ExportImport /></RequirePermission>} />
          </Route>
          <Route path="/settings/integrations/:id" element={<IntegrationDetail />} />
          <Route path="/integrations/:domain/connected" element={<OAuthConnected />} />
          <Route path="/about" element={<AboutPage />} />
          {/* The guarded-route landing state (ADR 0054): a clear no-access
              page instead of a blank screen or a 403 loop. */}
          <Route path="/no-access" element={<NoAccessPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>

      {/* PWA Update / Offline Toast */}
      {(offlineReady || needRefresh) && !window.__HA_SCREENSHOT_CAPTURE__ && (
        <div className="fixed bottom-4 right-4 z-toast bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 shadow-xl rounded-lg p-4 max-w-sm flex flex-col gap-2">
          <div className="flex justify-between items-start">
            <span className="text-sm font-medium text-slate-900 dark:text-white">
              {offlineReady ? 'App is ready for offline use' : 'A new version is available!'}
            </span>
            <button onClick={close} aria-label={t('common.close')} className="text-slate-600 hover:text-slate-500 transition-colors">
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
          {needRefresh && (
            <button
              onClick={() => updateServiceWorker(true)}
              className="bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold py-2 px-3 rounded-sm transition-colors"
            >{t('common.update_now')}</button>
          )}
        </div>
      )}
      </StepUpProvider>
    </SessionGate>
  );
}

export default App;
