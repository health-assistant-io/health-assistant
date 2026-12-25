/**
 * Plan 0022 W1 — accessibility contract (accessible names, labels, switch
 * semantics and form associations).
 *
 * Covers every W1-owned surface with jest-axe renders (including open
 * overlays/menus), a negative fixture proving the detector reports unnamed
 * icon buttons / unlabelled selects / switch semantics, the static raw-select
 * inventory over the enumerated owned source files, and the regression
 * assertions required by the plan (permission-gated export options, settings
 * switch onChange once, upload accept/onChange, static-i18n AI names).
 */
import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { axe } from 'jest-axe';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';

import i18n from '../../i18n';
import en from '../../locales/en.json';

const fx = vi.hoisted(() => ({
  medications: [] as any[],
  immunizations: [] as any[],
  allergies: [] as any[],
  events: [] as any[],
  eventDetail: null as any,
  rules: [] as any[],
  patients: [] as any[],
  adminFeed: [] as any[],
  adminStats: {
    by_source: { SYSTEM: 1 },
    by_category: { system: 1 },
    delivery: { IN_APP: { DELIVERED: 1 } },
    recipients: 1,
    unique_recipients: 1,
    total: 1,
  },
  deliveryDetail: null as any,
  preferences: [] as any[],
  setPreference: vi.fn(async () => undefined),
  updateAISettings: vi.fn(async () => undefined),
  importCatalogFromUrl: vi.fn(async () => ({ message: 'Import started' })),
  importCatalogFromFile: vi.fn(async () => ({ message: 'Import started' })),
  uploadDocument: vi.fn(async () => ({})),
  getTempPreviewUrl: vi.fn(async () => ({ url: 'blob:mock', totalPages: 1 })),
  createExamination: vi.fn(async () => ({ id: 'exam-1' })),
  importBackupFile: vi.fn(),
  createExportJob: vi.fn(),
  atlasState: {
    figures: {} as Record<string, any>,
    figureOrder: [] as string[],
    imageUrls: {} as Record<string, string>,
    loaded: true,
    loading: false,
    error: null as string | null,
    load: vi.fn(async () => undefined),
    ensureLoaded: vi.fn(async () => undefined),
    getImage: vi.fn(async () => null),
    reset: vi.fn(),
  },
  getPersonaBootstrap: vi.fn(async () => ({
    enabled: false,
    personas: [],
    default: null,
    pinned: null,
    pinned_locale: null,
    tool_catalog: [],
    unavailable_tools: [],
  })),
}));

vi.mock('react-toastify', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
    warn: vi.fn(),
  },
}));

vi.mock('../../api/axios', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/axios')>();
  return {
    ...actual,
    default: {
      ...actual.default,
      get: vi.fn(async (url: string) => {
        if (url.includes('/task-monitor/documents/processing')) return { data: [] };
        if (url.includes('/task-monitor/examinations/processing')) return { data: [] };
        if (url.includes('/task-monitor/stats')) {
          return {
            data: {
              documents: { by_status: {}, stalled: 0 },
              examinations: { by_status: {}, stalled: 0 },
            },
          };
        }
        return { data: url.includes('/clinical-events') ? fx.events : [] };
      }),
      post: vi.fn(async () => ({ data: {} })),
    },
  };
});

vi.mock('../../services/notificationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/notificationService')>();
  return {
    ...actual,
    notificationService: {
      ...actual.notificationService,
      getInbox: vi.fn(async () => ({ items: [], total: 0 })),
      getUnreadCount: vi.fn(async () => 0),
      markRead: vi.fn(async () => undefined),
      markDismissed: vi.fn(async () => undefined),
      markAllRead: vi.fn(async () => undefined),
      getPreferences: vi.fn(async () => fx.preferences),
      setPreference: fx.setPreference,
      getAdminFeed: vi.fn(async () => ({ items: fx.adminFeed, total: fx.adminFeed.length })),
      getAdminStats: vi.fn(async () => fx.adminStats),
      getDeliveryDetail: vi.fn(async () => fx.deliveryDetail),
      broadcast: vi.fn(async () => ({})),
      listRules: vi.fn(async () => fx.rules),
      updateRule: vi.fn(async () => ({})),
      createRule: vi.fn(async () => ({})),
      testRule: vi.fn(async () => undefined),
      deleteRule: vi.fn(async () => undefined),
      getTriggers: vi.fn(async () => []),
      testTrigger: vi.fn(async () => undefined),
      deleteTrigger: vi.fn(async () => undefined),
    },
  };
});

vi.mock('../../services/patientService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/patientService')>();
  return {
    ...actual,
    listPatients: vi.fn(async () => ({ items: fx.patients, total: fx.patients.length })),
    getPatient: vi.fn(async () => fx.patients[0] ?? null),
    deletePatient: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/tenantService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/tenantService')>();
  return {
    ...actual,
    getMyTenant: vi.fn(async () => ({
      id: 'tenant-1',
      name: 'Clinic',
      slug: 'clinic',
      is_active: true,
      settings: {},
    })),
    listTenants: vi.fn(async () => ({ items: [], total: 0 })),
  };
});

vi.mock('../../services/settingsService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/settingsService')>();
  return {
    ...actual,
    settingsService: {
      ...actual.settingsService,
      getDefinitions: vi.fn(),
      getOverrides: vi.fn(),
      getEffective: vi.fn(),
      updateOverride: vi.fn(),
      resetOverride: vi.fn(),
    },
  };
});

vi.mock('../../services/backupService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/backupService')>();
  return {
    ...actual,
    createExportJob: fx.createExportJob,
    listExportJobs: vi.fn(async () => ({ items: [], total: 0 })),
    getExportJob: vi.fn(),
    downloadExportFile: vi.fn(async () => undefined),
    importBackupFile: fx.importBackupFile,
    getImportJob: vi.fn(),
    listImportJobs: vi.fn(async () => ({ items: [], total: 0 })),
  };
});

vi.mock('../../services/adminService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/adminService')>();
  return {
    ...actual,
    importCatalogFromUrl: fx.importCatalogFromUrl,
    importCatalogFromFile: fx.importCatalogFromFile,
  };
});

vi.mock('../../services/anatomyService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/anatomyService')>();
  return {
    ...actual,
    anatomyService: {
      ...actual.anatomyService,
      list: vi.fn(async () => ({ items: [], total: 0 })),
      get: vi.fn(async () => null),
      getRelated: vi.fn(async () => ({ incoming: [], outgoing: [] })),
      listFigures: vi.fn(async () => []),
    },
  };
});

vi.mock('../../services/examinationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/examinationService')>();
  return {
    ...actual,
    createExamination: fx.createExamination,
    getExaminationCategories: vi.fn(async () => []),
    createExaminationCategory: vi.fn(async () => ({ id: 'cat-1', name: 'Clinical', slug: 'clinical' })),
    getExaminations: vi.fn(async () => []),
  };
});

vi.mock('../../services/doctorService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/doctorService')>();
  return {
    ...actual,
    listDoctors: vi.fn(async () => []),
    getDoctor: vi.fn(),
    createDoctor: vi.fn(),
    deleteDoctor: vi.fn(),
  };
});

vi.mock('../../services/organizationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/organizationService')>();
  return {
    ...actual,
    listOrganizations: vi.fn(async () => []),
    getOrganization: vi.fn(),
    createOrganization: vi.fn(),
    deleteOrganization: vi.fn(),
  };
});

vi.mock('../../services/documentService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/documentService')>();
  return {
    ...actual,
    uploadDocument: fx.uploadDocument,
    getTempPreviewUrl: fx.getTempPreviewUrl,
  };
});

vi.mock('../../services/offlineService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/offlineService')>();
  return {
    ...actual,
    offlineService: {
      ...actual.offlineService,
      saveDraft: vi.fn(async () => undefined),
      getDraft: vi.fn(async () => null),
      deleteDraft: vi.fn(async () => undefined),
    },
  };
});

vi.mock('../../services/biomarkerService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/biomarkerService')>();
  return {
    ...actual,
    default: {
      ...actual.default,
      getAllBiomarkers: vi.fn(async () => []),
    },
  };
});

vi.mock('../../services/medicationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/medicationService')>();
  return {
    ...actual,
    getPatientMedications: vi.fn(async () => fx.medications),
    deletePatientMedication: vi.fn(async () => ({ message: 'ok' })),
    addPatientMedication: vi.fn(),
    updatePatientMedication: vi.fn(),
  };
});

vi.mock('../../services/vaccineService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/vaccineService')>();
  return {
    ...actual,
    getPatientImmunizations: vi.fn(async () => fx.immunizations),
    deletePatientImmunization: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/allergyService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/allergyService')>();
  return {
    ...actual,
    getPatientAllergies: vi.fn(async () => fx.allergies),
    deletePatientAllergy: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/clinicalEventService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/clinicalEventService')>();
  return {
    ...actual,
    getEventCategories: vi.fn(async () => []),
    getPatientEvents: vi.fn(async () => fx.events),
    getEvent: vi.fn(async () => fx.eventDetail),
    updateEvent: vi.fn(async () => fx.eventDetail),
    deleteEvent: vi.fn(async () => undefined),
  };
});

vi.mock('../../services/analyticsService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/analyticsService')>();
  return {
    ...actual,
    getBiomarkerTrends: vi.fn(async () => ({ biomarkers: {} })),
    getCachedBiomarkerTrends: vi.fn(async () => null),
  };
});

vi.mock('../../services/aiAssistanceService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/aiAssistanceService')>();
  return {
    ...actual,
    streamAIAssistance: vi.fn(),
    resumeHitlSession: vi.fn(),
    getChatSessionMessages: vi.fn(async () => []),
    listChatSessions: vi.fn(async () => []),
    deleteChatSession: vi.fn(async () => undefined),
    renameChatSession: vi.fn(),
    transcribeAudio: vi.fn(),
    editChatMessageStream: vi.fn(),
    regenerateChatMessageStream: vi.fn(),
    selectChatMessage: vi.fn(),
    getChatTree: vi.fn(),
  };
});

vi.mock('../../api/personas', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/personas')>();
  return {
    ...actual,
    getPersonaBootstrap: fx.getPersonaBootstrap,
  };
});

vi.mock('../../components/anatomy/atlas', () => ({
  useAnatomyAtlas: (selector: (s: typeof fx.atlasState) => unknown) =>
    selector(fx.atlasState),
  figuresByGroup: () => ({}),
  getMarker: () => null,
  markerForStructure: () => ({}),
}));

vi.mock('../../components/anatomy/AnatomySearchPopup', () => ({ AnatomySearchPopup: () => null }));
vi.mock('../../components/anatomy/BodyMapSVG', () => ({ BodyMapSVG: () => null }));
vi.mock('../../components/anatomy/AnatomyDetail', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/anatomy/AnatomyDetail')>();
  return { ...actual, AnatomyDetail: () => null };
});
vi.mock('../../components/anatomy/AnatomyGraphModal', () => ({ AnatomyGraphModal: () => null }));
vi.mock('../../components/anatomy/AnatomyStructureForm', () => ({ AnatomyStructureForm: () => null }));
vi.mock('../../components/anatomy/PositionEditor', () => ({ PositionEditor: () => null }));

vi.mock('../../pages/Examinations/ExaminationGroupManager', () => ({
  ExaminationGroupManager: () => null,
}));
vi.mock('../../components/ui/RichTextEditor', () => ({ RichTextEditor: () => null }));
vi.mock('../../components/ui/AIMagicFillModal', () => ({ AIMagicFillModal: () => null }));
vi.mock('../../components/ui/AIAssistButton', () => ({ AIAssistButton: () => null }));
vi.mock('../../components/ui/DatePicker', () => ({ DatePicker: () => null }));
vi.mock('../../components/ui/CategorySelector', () => ({ CategorySelector: () => null }));
vi.mock('../../components/ui/DoctorSelector', () => ({ DoctorSelector: () => null }));
vi.mock('../../components/ui/OrganizationSelector', () => ({ OrganizationSelector: () => null }));
vi.mock('../../components/ui/FilePreviewManager', () => ({ FilePreviewManager: () => null }));

vi.mock('../../components/patients/MedicationModal', () => ({ MedicationModal: () => null }));
vi.mock('../../components/vaccinations/VaccinationModal', () => ({ VaccinationModal: () => null }));
vi.mock('../../components/patients/AllergyModal', () => ({ AllergyModal: () => null }));
vi.mock('../../components/events/ClinicalEventModal', () => ({ ClinicalEventModal: () => null }));
vi.mock('../../components/shared/PatientContextBanner', () => ({ PatientContextBanner: () => null }));
vi.mock('../../components/patients/PatientFormWizard', () => ({ PatientFormWizard: () => null }));
vi.mock('../../components/setup/SetupChecklistCard', () => ({ SetupChecklistCard: () => null }));
vi.mock('../../components/patients/PatientAccessPanel', () => ({ PatientAccessPanel: () => null }));
vi.mock('../../components/dashboard/shared/SearchableBiomarkerSelect', () => ({
  SearchableBiomarkerSelect: () => null,
}));
vi.mock('../../components/layout/SidebarFooter', () => ({ SidebarFooter: () => null }));
vi.mock('../../components/ui/CreateMenu', () => ({ default: () => null }));
vi.mock('../../components/ui/ImageViewer', () => ({ ImageViewer: () => null }));

import { settingsService } from '../../services/settingsService';
import { notificationService } from '../../services/notificationService';
import { useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import { useAIConfigStore } from '../../store/slices/aiConfigSlice';
import { useNotificationStore } from '../../store/notificationStore';

import Header from '../../components/layout/Header';
import Sidebar from '../../components/layout/Sidebar';
import { NotificationBell } from '../../components/layout/NotificationBell';
import { SettingsPanel } from '../../components/settings/SettingsPanel';
import { NotificationSettings } from '../../components/notifications/NotificationSettings';
import { AdminNotificationCenter } from '../../components/notifications/AdminNotificationCenter';
import { NotificationRules } from '../../components/notifications/NotificationRules';
import ExportImport from '../../pages/Settings/ExportImport';
import AppearanceSettings from '../../pages/Settings/AppearanceSettings';
import { ToolsConfig } from '../../pages/Settings/ToolsConfig';
import CorrelativeAnalytics from '../../pages/Analytics/CorrelativeAnalytics';
import CatalogManagement from '../../pages/Admin/CatalogManagement';
import { AnatomyExplorer } from '../../pages/Anatomy/AnatomyExplorer';
import { AtlasManager } from '../../pages/Admin/AtlasManager';
import ExaminationUpload from '../../pages/Examinations/ExaminationUpload';
import NotificationManagement from '../../pages/Notifications/NotificationManagement';
import MedicationList from '../../pages/Medications/MedicationList';
import { VaccinationList } from '../../pages/Vaccinations/VaccinationList';
import AllergyList from '../../pages/Allergies/AllergyList';
import { ClinicalEventList } from '../../pages/Events/ClinicalEventList';
import ClinicalEventDetail from '../../pages/Events/ClinicalEventDetail';
import AIChatPage from '../../pages/AI/AIChat';
import { AIChatInterface } from '../../components/layout/AIChatInterface';
import TaskManager from '../../pages/TaskManager';
import { ChatAttachmentPicker, ChatAttachmentPreviewRail } from '../../components/ai/ChatAttachmentPicker';
import { ChatAttachmentStatus } from '../../types/ai';
import { listChatSessions, getChatSessionMessages } from '../../services/aiAssistanceService';
import DoctorDetail from '../../pages/Doctors/DoctorDetail';
import OrganizationDetail from '../../pages/Organizations/OrganizationDetail';
import PatientDetail from '../../pages/Patients/PatientDetail';
import { BiomarkerCard } from '../../components/dashboard/cards/BiomarkerCard';

const SETTING_DEFINITIONS = [
  {
    key: 'appearance.show_reference_ranges',
    category: 'appearance',
    type: 'boolean',
    default: true,
    storage: 'tiered',
    allowed_levels: ['system', 'tenant', 'user'],
    label_key: 'settings.show_reference_ranges',
    description_key: 'settings.show_reference_ranges_desc',
    order: 10,
  },
  {
    key: 'localization.language',
    category: 'localization',
    type: 'enum',
    default: 'en',
    storage: 'tiered',
    allowed_levels: ['system', 'tenant', 'user'],
    label_key: 'settings.language',
    description_key: 'settings.language_desc',
    options: [{ value: 'en' }, { value: 'el' }],
    order: 10,
  },
  {
    key: 'appearance.biomarker_precision',
    category: 'appearance',
    type: 'integer',
    default: 0,
    storage: 'tiered',
    allowed_levels: ['system', 'tenant', 'user'],
    label_key: 'settings.biomarker_precision',
    description_key: 'settings.biomarker_precision_desc',
    min: 0,
    max: 6,
    order: 20,
  },
  {
    key: 'mobile.client_base_url',
    category: 'mobile',
    type: 'string',
    default: '',
    storage: 'tiered',
    allowed_levels: ['system', 'tenant', 'user'],
    label_key: 'settings.mobile_client_base_url',
    description_key: 'settings.mobile_client_base_url_desc',
    order: 10,
  },
] as const;

const SETTING_CATEGORIES = [
  {
    key: 'appearance',
    label_key: 'settings.category.appearance',
    description_key: 'settings.category.appearance_desc',
    order: 10,
  },
  {
    key: 'localization',
    label_key: 'settings.category.localization',
    description_key: 'settings.category.localization_desc',
    order: 20,
  },
  {
    key: 'mobile',
    label_key: 'settings.category.mobile',
    description_key: 'settings.category.mobile_desc',
    order: 40,
  },
] as const;

function renderWithProviders(ui: React.ReactElement, route = '/') {
  return render(
    <I18nextProvider i18n={i18n}>
      <MemoryRouter initialEntries={[route]}>
        <main>{ui}</main>
      </MemoryRouter>
    </I18nextProvider>,
  );
}

async function expectNoAxeViolations(
  container: Element = document.body,
  options?: Parameters<typeof axe>[1],
) {
  const results = await axe(container, options);
  expect(results.violations).toEqual([]);
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

beforeEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  await i18n.changeLanguage('en');

  fx.medications = [];
  fx.immunizations = [];
  fx.allergies = [];
  fx.events = [];
  fx.eventDetail = null;
  fx.rules = [];
  fx.patients = [
    {
      id: 'patient-1',
      name: { given: ['Maria'], family: 'Papadopoulou' },
      gender: 'female',
      birth_date: '1990-01-01',
      mrn: 'MRN-1',
    },
  ];
  fx.adminFeed = [];
  fx.deliveryDetail = null;
  fx.atlasState.figures = {};
  fx.atlasState.figureOrder = [];
  fx.atlasState.imageUrls = {};
  vi.mocked(listChatSessions).mockResolvedValue([]);
  vi.mocked(getChatSessionMessages).mockResolvedValue([]);
  fx.preferences = [
    {
      kind_id: 'source:SYSTEM',
      label: 'System notifications',
      group: 'source',
      mutable: true,
      default_enabled: true,
      enabled: true,
      manage_url: '/notifications/settings',
    },
    {
      kind_id: 'channel:PUSH',
      label: 'Push notifications',
      group: 'channel',
      mutable: true,
      default_enabled: true,
      enabled: false,
      manage_url: '/notifications/settings',
    },
    {
      kind_id: 'integration:band:sensor',
      label: 'Sensor alert — My Band',
      group: 'integration',
      mutable: false,
      default_enabled: true,
      enabled: true,
      manage_url: '/settings/integrations/band',
    },
  ];

  useAuthStore.setState({
    user: {
      id: 'user-1',
      email: 'admin@example.com',
      role: 'SYSTEM_ADMIN',
      tenant_id: 'tenant-1',
      settings: {},
    },
    isAuthenticated: false,
    logout: vi.fn(async () => undefined),
  } as any);

  useAccessStore.setState({
    permissions: new Set(['export:patient', 'export:group', 'export:system']),
    roles: ['SYSTEM_ADMIN'],
    tenant: { id: 'tenant-1', name: 'Clinic' },
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  } as any);

  usePatientStore.setState({
    patients: fx.patients,
    currentPatient: fx.patients[0],
  } as any);

  useUIStore.setState({
    sidebarOpen: false,
    sidebarCollapsed: false,
    aiDrawerOpen: false,
    pageHeaderConfig: null,
    pageSearchTerm: '',
    isSearchLauncherOpen: false,
    lastNonAiPath: '/',
    showConfirmation: vi.fn(),
    currentExaminationId: null,
    currentBiomarkerId: null,
    currentMedicationId: null,
    currentAllergyId: null,
  } as any);

  useSettingsStore.setState({
    theme: 'light',
    language: 'en',
    notificationsEnabled: true,
    settingsLoaded: true,
    settingsSources: {},
    setTheme: vi.fn(),
    setLanguage: vi.fn(),
    setNotificationsEnabled: vi.fn(),
    applyEffectivePatch: vi.fn(),
    resetLanguage: vi.fn(async () => 'en'),
  } as any);

  useAIConfigStore.setState({
    providers: [],
    models: [],
    taskAssignments: [],
    configSummary: { ai_agent_max_iterations: 20 },
    isLoading: false,
    error: null,
    updateAISettings: fx.updateAISettings,
  } as any);

  useNotificationStore.setState({
    inbox: [],
    unreadCount: 0,
    loading: false,
    error: null,
    connected: true,
    fetchInbox: vi.fn(async () => undefined),
    markRead: vi.fn(async () => undefined),
    markDismissed: vi.fn(async () => undefined),
    markAllRead: vi.fn(async () => undefined),
  } as any);

  const settingsMock = settingsService as any;
  settingsMock.getDefinitions.mockResolvedValue({
    definitions: SETTING_DEFINITIONS,
    categories: SETTING_CATEGORIES,
  });
  settingsMock.getOverrides.mockResolvedValue({
    level: 'tenant',
    settings: { 'appearance.show_reference_ranges': true },
  });
  settingsMock.getEffective.mockResolvedValue({
    settings: {
      'appearance.show_reference_ranges': true,
      'localization.language': 'en',
      'appearance.biomarker_precision': 2,
      'mobile.client_base_url': '',
    },
    sources: {},
  });
  settingsMock.updateOverride.mockResolvedValue({});
  settingsMock.resetOverride.mockResolvedValue({});

  (notificationService as any).getPreferences.mockResolvedValue(fx.preferences);
});

afterEach(() => {
  cleanup();
});

describe('W1 accessible names, labels and switch semantics', () => {
  it('Header: mobile menu/search/AI controls are named and the menu exposes expanded state', async () => {
    const user = userEvent.setup();
    renderWithProviders(<Header />);

    const menuButton = screen.getByRole('button', { name: en.nav.open_sidebar });
    expect(menuButton).toHaveAttribute('aria-expanded', 'false');
    expect(menuButton).toHaveAttribute('aria-controls', 'app-sidebar-nav');

    const searchButtons = screen.getAllByRole('button', { name: en.common.search });
    expect(searchButtons.length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole('button', { name: en.common.ai_assistant })).toBeInTheDocument();

    await expectNoAxeViolations();

    await user.click(menuButton);
    expect(
      screen.getByRole('button', { name: en.nav.close_sidebar }),
    ).toHaveAttribute('aria-expanded', 'true');
  });

  it('Header/mobile menu open: app-sidebar-nav target and close button exist and pass axe', async () => {
    useUIStore.setState({ sidebarOpen: true } as any);
    const { container } = renderWithProviders(
      <>
        <Header />
        <Sidebar />
      </>,
    );

    const header = container.querySelector('header') as HTMLElement;
    const menuButton = within(header).getByRole('button', {
      name: en.nav.close_sidebar,
    });
    expect(menuButton).toHaveAttribute('aria-expanded', 'true');
    expect(menuButton).toHaveAttribute('aria-controls', 'app-sidebar-nav');

    const navTarget = document.getElementById('app-sidebar-nav');
    expect(navTarget).not.toBeNull();
    expect(navTarget?.querySelector('nav')).not.toBeNull();
    expect(
      within(navTarget as HTMLElement).getByRole('button', {
        name: en.nav.close_sidebar,
      }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('NotificationBell open panel: bell state, dialog name and axe over populated inbox', async () => {
    const user = userEvent.setup();
    const item = {
      recipient_id: 'r1',
      status: 'unread',
      notification: {
        id: 'n1',
        title: 'Appointment reminder',
        body: 'Tomorrow at 10:00',
        category: 'reminder',
        severity: 'info',
        source: 'SYSTEM',
        type: 'REMINDER',
        created_at: '2026-01-01T00:00:00Z',
        payload: {
          actions: [{ id: 'a1', label: 'Open appointment', type: 'link', url: '/calendar' }],
        },
      },
    };
    useNotificationStore.setState({
      inbox: [item],
      unreadCount: 1,
      connected: true,
      fetchInbox: vi.fn(async () => undefined),
      markRead: vi.fn(async () => undefined),
      markAllRead: vi.fn(async () => undefined),
    } as any);
    renderWithProviders(<NotificationBell />);

    const bell = screen.getByRole('button', { name: new RegExp(`^${en.common.notifications}`) });
    expect(bell).toHaveAttribute('aria-expanded', 'false');
    expect(bell).toHaveAttribute('aria-controls', 'notification-bell-panel');
    await user.click(bell);
    expect(bell).toHaveAttribute('aria-expanded', 'true');
    const panel = screen.getByRole('dialog', { name: en.common.notifications });
    expect(panel).toHaveAttribute('id', 'notification-bell-panel');
    expect(within(panel).getByText('Appointment reminder')).toBeInTheDocument();
    await expectNoAxeViolations();

    await user.click(within(panel).getByText('Appointment reminder'));
    const detailDialog = await screen.findByRole('dialog', {
      name: en.notifications.detail_title,
    });
    expect(
      within(detailDialog).getByText('Appointment reminder'),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('SettingsPanel tenant: controls are associated with translated row labels and handlers fire once', async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <SettingsPanel level="tenant" title="Tenant Settings" />,
    );

    const toggle = await screen.findByRole('switch', {
      name: en.settings.show_reference_ranges,
    });
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(
      screen.getByRole('combobox', { name: en.settings.language }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('spinbutton', { name: en.settings.biomarker_precision }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: en.settings.mobile_client_base_url }),
    ).toBeInTheDocument();

    await expectNoAxeViolations();

    await user.click(toggle);
    await waitFor(() => {
      expect((settingsService as any).updateOverride).toHaveBeenCalledTimes(1);
    });
    expect((settingsService as any).updateOverride).toHaveBeenCalledWith(
      'tenant',
      'appearance.show_reference_ranges',
      false,
    );

    const reset = screen.getByRole('button', {
      name: en.settings.reset_to_inherited,
    });
    await user.click(reset);
    await waitFor(() => {
      expect((settingsService as any).resetOverride).toHaveBeenCalledTimes(1);
    });
    expect((settingsService as any).resetOverride).toHaveBeenCalledWith(
      'tenant',
      'appearance.show_reference_ranges',
    );
  });

  it('SettingsPanel system: system-admin controls are labelled without HA_SYSTEM_* env', async () => {
    renderWithProviders(
      <SettingsPanel level="system" title="System Settings" />,
    );

    expect(
      await screen.findByRole('switch', {
        name: en.settings.show_reference_ranges,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.settings.language }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('NotificationSettings: master and kind toggles are named switches', async () => {
    const user = userEvent.setup();
    renderWithProviders(<NotificationSettings />);

    const master = await screen.findByRole('switch', {
      name: en.settings.notifications_enabled,
    });
    expect(master).toHaveAttribute('aria-checked', 'true');

    const sourceToggle = await screen.findByRole('switch', {
      name: 'System notifications',
    });
    expect(sourceToggle).toHaveAttribute('aria-checked', 'true');
    const locked = screen.getByRole('switch', { name: 'Sensor alert — My Band' });
    expect(locked).toBeDisabled();

    await expectNoAxeViolations();

    await user.click(sourceToggle);
    await waitFor(() => expect(fx.setPreference).toHaveBeenCalledTimes(1));
  });

  it('AdminNotificationCenter: broadcast selects/inputs are labelled and the delivery dialog is accessible', async () => {
    fx.adminFeed = [
      {
        id: 'n1',
        title: 'Maintenance notice',
        body: 'Tonight at 22:00',
        source: 'SYSTEM',
        category: 'system',
        severity: 'info',
        type: 'SYSTEM_ANNOUNCEMENT',
        created_at: '2026-01-01T00:00:00Z',
      },
    ];
    fx.deliveryDetail = {
      notification: {
        id: 'n1',
        title: 'Maintenance notice',
        body: 'Tonight at 22:00',
        source: 'SYSTEM',
        category: 'system',
        severity: 'info',
        type: 'SYSTEM_ANNOUNCEMENT',
        created_at: '2026-01-01T00:00:00Z',
      },
      sender: { email: 'admin@example.com' },
      recipient_count: 1,
      recipients: [
        {
          user_id: 'user-1',
          user_email: 'admin@example.com',
          inbox_status: 'DELIVERED',
          deliveries: [{ channel: 'IN_APP', status: 'DELIVERED' }],
        },
      ],
    };
    const user = userEvent.setup();
    renderWithProviders(<AdminNotificationCenter />);

    expect(
      await screen.findByRole('combobox', { name: en.notifications.admin.severity }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.notifications.admin.scope }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: en.notifications.admin.notice_title }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.common.refresh }),
    ).toBeInTheDocument();

    await expectNoAxeViolations();

    await user.click(screen.getByText('Maintenance notice'));
    const dialog = await screen.findByRole('dialog', {
      name: en.notifications.admin.delivery_details,
    });
    expect(dialog).toBeInTheDocument();
    expect(within(dialog).getByText('Maintenance notice')).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('NotificationRules: rule switches/actions are named and the form selects are labelled', async () => {
    fx.rules = [
      {
        id: 'r1',
        rule_type: 'BIOMARKER_THRESHOLD',
        biomarker_id: 'b1',
        operator: '>',
        value: 5,
        severity: 'warning',
        cooldown_minutes: 60,
        enabled: true,
        targets: [{ kind: 'PATIENT', id: 'patient-1' }],
        title_template: 'Glucose alert',
        body_template: null,
        last_fired_at: null,
      },
    ];
    const user = userEvent.setup();
    renderWithProviders(<NotificationRules />);

    const ruleSwitch = await screen.findByRole('switch', {
      name: en.notifications.rules.toggle_rule,
    });
    expect(ruleSwitch).toHaveAttribute('aria-checked', 'true');
    expect(
      screen.getByRole('button', { name: en.notifications.rules.test }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.common.delete }),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: en.notifications.rules.new }),
    );
    expect(
      await screen.findByRole('combobox', { name: en.notifications.rules.condition }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.notifications.rules.severity }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('ExportImport: tabs, selects, checkboxes and dropzone are labelled; permission gating is unchanged', async () => {
    const user = userEvent.setup();
    const { unmount } = renderWithProviders(<ExportImport />);

    expect(
      await screen.findByRole('tab', { name: en.export_import.tab_export }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.export_import.scope }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.export_import.format }),
    ).toBeInTheDocument();
    const typeHint = screen.getByText(en.export_import.type_fhir_only_hint);
    expect(typeHint.className).toContain('text-xs');
    expect(typeHint.className).toContain('text-[var(--as-muted-fg)]');
    // Heading hierarchy on this W1-owned surface is outside W2's normalized
    // treatment/event/notification set; the shared shell h1 now exposes it.
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });

    await user.click(screen.getByRole('tab', { name: en.export_import.tab_import }));
    const fileInput = await screen.findByLabelText(en.export_import.drop_hint);
    expect(fileInput).toHaveAttribute('type', 'file');
    expect(fileInput).toHaveAttribute('accept', '.zip,.json');
    expect(
      screen.getByRole('checkbox', { name: new RegExp(en.export_import.auto_map) }),
    ).toBeInTheDocument();

    const dropzone = fileInput.parentElement as HTMLElement;
    expect(dropzone.className).toContain('focus-within:ring-2');
    expect(dropzone.className).toContain('border-gray-200');
    fileInput.focus();
    expect(fileInput).toHaveFocus();
    fireEvent.dragEnter(dropzone);
    expect(dropzone.className).toContain('border-[var(--as-primary)]');
    fireEvent.dragLeave(dropzone);
    expect(dropzone.className).toContain('border-gray-200');

    const dropFormats = screen.getByText(en.export_import.drop_formats);
    expect(dropFormats.className).toContain('text-xs');
    expect(dropFormats.className).toContain('text-[var(--as-muted-fg)]');

    const showConfirmation = useUIStore.getState().showConfirmation as any;
    vi.mocked(fx.importBackupFile).mockResolvedValue({
      id: 'import-job-1',
      status: 'PENDING',
      processed_records: 0,
      failed_records: 0,
    } as any);
    const file = new File(['{}'], 'backup.json', { type: 'application/json' });
    fireEvent.change(fileInput, { target: { files: [file] } });
    expect(showConfirmation).toHaveBeenCalledTimes(1);
    const confirmOptions = showConfirmation.mock.calls[0][0];
    expect(confirmOptions.onConfirm).toEqual(expect.any(Function));
    confirmOptions.onConfirm();
    await waitFor(() =>
      expect(fx.importBackupFile).toHaveBeenCalledWith(file, true, false),
    );

    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });
    unmount();

    useAccessStore.setState({
      permissions: new Set(['export:patient']),
      roles: ['USER'],
      tenant: { id: 'tenant-1', name: 'Clinic' },
      patientGrants: [],
      pendingGrants: [],
      isHydrated: true,
      hasError: false,
    } as any);
    useAuthStore.setState({
      user: {
        id: 'user-1',
        email: 'user@example.com',
        role: 'USER',
        tenant_id: 'tenant-1',
        settings: {},
      },
      isAuthenticated: false,
      logout: vi.fn(async () => undefined),
    } as any);
    renderWithProviders(<ExportImport />);
    const scopeSelect = await screen.findByRole('combobox', {
      name: en.export_import.scope,
    });
    expect(
      within(scopeSelect).getByRole('option', {
        name: new RegExp(escapeRegExp(en.export_import.scope_group)),
      }),
    ).toBeDisabled();
    expect(
      within(scopeSelect).getByRole('option', {
        name: new RegExp(escapeRegExp(en.export_import.scope_system)),
      }),
    ).toBeDisabled();
    expect(
      within(scopeSelect).getByRole('option', {
        name: new RegExp(escapeRegExp(en.export_import.scope_patient)),
      }),
    ).toBeEnabled();
  });

  it('ToolsConfig/AgentSettings: localized titles, labelled range/number and dirty save state', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ToolsConfig scope="tenant" />);

    await waitFor(() => {
      expect(useUIStore.getState().pageHeaderConfig?.title).toBe(
        en.settings.tools_title_tenant,
      );
    });
    const slider = screen.getByRole('slider', {
      name: en.admin.agent_max_iterations,
    });
    const number = screen.getByRole('spinbutton', {
      name: en.admin.agent_max_iterations,
    });
    expect(slider).toBeInTheDocument();
    expect(number).toBeInTheDocument();
    const save = screen.getByRole('button', { name: en.admin.agent_save });
    expect(save).toBeDisabled();
    await expectNoAxeViolations();

    fireEvent.change(number, { target: { value: '25' } });
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(fx.updateAISettings).toHaveBeenCalledTimes(1));
    expect(fx.updateAISettings).toHaveBeenCalledWith(
      { ai_agent_max_iterations: 25 },
      undefined,
      undefined,
      'TENANT',
    );
  });

  it('CatalogManagement: URL input has a visible label and file input has a name/focus/drag state', async () => {
    const user = userEvent.setup();
    renderWithProviders(<CatalogManagement />);

    const urlInput = screen.getByLabelText(en.catalogs.import_from_url);
    expect(urlInput).toHaveAttribute('type', 'url');
    const fileInput = screen.getByLabelText(en.catalogs.drop_file);
    expect(fileInput).toHaveAttribute('type', 'file');
    expect(fileInput).toHaveAttribute('accept', '.json');
    const dropzone = fileInput.parentElement as HTMLElement;
    expect(dropzone.className).toContain('focus-within:ring-2');
    expect(dropzone.className).toContain('border-gray-200');
    fileInput.focus();
    expect(fileInput).toHaveFocus();
    fireEvent.dragEnter(dropzone);
    expect(dropzone.className).toContain('border-[var(--as-primary)]');
    fireEvent.dragLeave(dropzone);
    expect(dropzone.className).toContain('border-gray-200');
    const jsonOnly = screen.getByText(en.catalogs.json_only);
    expect(jsonOnly.className).toContain('text-xs');
    expect(jsonOnly.className).toContain('text-[var(--as-muted-fg)]');
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });

    const file = new File(['{}'], 'catalog.json', { type: 'application/json' });
    fireEvent.change(fileInput, { target: { files: [file] } });
    await waitFor(() =>
      expect(fx.importCatalogFromFile).toHaveBeenCalledWith(file),
    );
    await user.click(screen.getByRole('button', { name: /Sync Catalog/i }));
    await waitFor(() =>
      expect(fx.importCatalogFromUrl).toHaveBeenCalledWith(
        expect.stringContaining('https://'),
      ),
    );
  });

  it('AppearanceSettings: user settings controls are labelled and pass axe', async () => {
    renderWithProviders(<AppearanceSettings />);

    expect(
      await screen.findByRole('switch', { name: en.settings.show_reference_ranges }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('spinbutton', { name: en.settings.biomarker_precision }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('CorrelativeAnalytics: date range select and print/reload controls are labelled', async () => {
    renderWithProviders(<CorrelativeAnalytics />);

    expect(
      await screen.findByRole('combobox', { name: en.analytics.timeline }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.analytics.print }),
    ).toHaveAttribute('aria-label', en.analytics.print);
    expect(
      screen.getByRole('button', { name: en.analytics.reload }),
    ).toHaveAttribute('aria-label', en.analytics.reload);
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });
  });

  it('AnatomyExplorer: figure select is labelled and category filters expose pressed state', async () => {
    renderWithProviders(<AnatomyExplorer />);

    const select = await screen.findByRole('combobox', {
      name: en.anatomy.figure_select,
    });
    expect(select).toBeInTheDocument();
    const filter = screen.getAllByRole('button', { name: /Organ/i })[0];
    expect(filter).toHaveAttribute('aria-pressed', 'false');
    await expectNoAxeViolations();
  });

  it('AtlasManager: list delete, figure-form fields and hidden upload input are labelled and pass axe', async () => {
    const user = userEvent.setup();
    fx.atlasState.figures = {
      'heart-front': {
        slug: 'heart-front',
        label: 'Heart',
        figure_key: 'heart',
        view_key: 'front',
        sort_order: 1,
        is_active: true,
      },
    };
    fx.atlasState.figureOrder = ['heart-front'];
    fx.atlasState.imageUrls = {
      'heart-front': 'data:image/png;base64,AAAA',
    };
    renderWithProviders(<AtlasManager />);
    expect(
      await screen.findByRole('button', { name: en.common.delete }),
    ).toHaveAttribute('aria-label', en.common.delete);
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });

    await user.click(
      screen.getByRole('button', { name: en.anatomy.atlas_add }),
    );
    const labelInput = await screen.findByLabelText(en.anatomy.atlas_label);
    expect(labelInput).toHaveAttribute('placeholder', 'Male — Front');
    const slugInput = screen.getByLabelText(en.anatomy.atlas_slug);
    expect(slugInput).toHaveAttribute('placeholder', 'man-front');
    const groupSelect = screen.getByLabelText(en.anatomy.atlas_figure_key);
    expect(groupSelect.tagName).toBe('SELECT');
    const viewSelect = screen.getByLabelText(en.anatomy.atlas_view_key);
    expect(viewSelect.tagName).toBe('SELECT');
    expect(screen.getByLabelText(en.anatomy.atlas_source_image)).toHaveAttribute(
      'aria-label',
      en.anatomy.atlas_source_image,
    );
    const uploadInput = screen.getByLabelText(en.anatomy.atlas_upload);
    expect(uploadInput).toHaveAttribute('type', 'file');
    expect(uploadInput).toHaveAttribute(
      'aria-label',
      en.anatomy.atlas_upload,
    );
    expect(screen.getByLabelText(en.anatomy.atlas_sort)).toHaveAttribute(
      'type',
      'number',
    );
    expect(
      screen.getByRole('checkbox', { name: en.common.active }),
    ).toBeInTheDocument();
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });

    await user.selectOptions(groupSelect, '__new__');
    await user.selectOptions(viewSelect, '__new__');
    expect(screen.getByLabelText(en.anatomy.atlas_figure_key).tagName).toBe(
      'INPUT',
    );
    expect(screen.getByLabelText(en.anatomy.atlas_view_key).tagName).toBe(
      'INPUT',
    );
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });
  });

  it('ExaminationUpload: Smart/Bulk toggles are switches and upload input keeps accept/onChange', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ExaminationUpload />);

    const smart = await screen.findByRole('switch', {
      name: new RegExp(en.ai_labels.smart_extraction_ai),
    });
    const bulk = screen.getByRole('switch', {
      name: new RegExp(en.examinations.upload_bulk_create),
    });
    expect(smart).toHaveAttribute('aria-checked', 'true');
    expect(bulk).toHaveAttribute('aria-checked', 'false');
    await expectNoAxeViolations();

    await user.click(smart);
    const fileInput = await screen.findByLabelText(en.examinations.select_documents);
    expect(fileInput).toHaveAttribute('type', 'file');
    expect(fileInput).toHaveAttribute(
      'accept',
      '.pdf,.jpg,.jpeg,.png,.docx,.txt,.dcm',
    );
    const file = new File(['x'], 'scan.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [file] } });
    expect(await screen.findByText('scan.pdf')).toBeInTheDocument();
  });

  it('NotificationManagement: filters and refresh are labelled', async () => {
    renderWithProviders(
      <Routes>
        <Route path="/notifications/:tab" element={<NotificationManagement />} />
      </Routes>,
      '/notifications/all',
    );

    expect(
      await screen.findByRole('combobox', { name: en.common.source }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.common.category }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('combobox', { name: en.common.status }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.common.refresh }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('treatment and event lists: phone primary actions keep names and view toggles expose pressed state', async () => {
    fx.medications = [
      {
        id: 'm1',
        status: 'active',
        code: { text: 'Aspirin' },
        dosage: '100 mg',
        frequency: { type: 'daily', frequency: 1 },
        start_date: '2026-01-01',
      },
    ];
    fx.immunizations = [
      {
        id: 'v1',
        status: 'completed',
        vaccine_code: { text: 'Influenza' },
        administered_at: '2026-01-01',
      },
    ];
    fx.allergies = [
      {
        id: 'a1',
        clinical_status: 'ACTIVE',
        criticality: 'HIGH',
        code: { text: 'Penicillin' },
        category: 'MEDICATION',
      },
    ];
    fx.events = [];

    const med = renderWithProviders(<MedicationList />);
    const medCatalog = await screen.findByRole('button', { name: en.medications.open_catalog });
    const medAdd = screen.getByRole('button', { name: en.medications.add_drug });
    const medGrid = screen.getByRole('button', { name: en.common.grid_view });
    expect(medCatalog.closest('[data-sticky-toolbar="true"]')?.className).toContain('flex-wrap');
    expect(medCatalog.className).toContain('shrink-0');
    expect(medCatalog.className).toContain('whitespace-nowrap');
    expect(medAdd.className).toContain('shrink-0');
    expect(medAdd.className).toContain('whitespace-nowrap');
    expect(medGrid).toHaveAttribute('aria-pressed', 'true');
    expect(medGrid.closest('.flex-wrap')).not.toBeNull();
    expect(medGrid.parentElement?.className).toContain('shrink-0');
    expect(screen.getByRole('button', { name: en.common.actions })).toBeInTheDocument();
    await expectNoAxeViolations();
    med.unmount();

    const vac = renderWithProviders(<VaccinationList />);
    const vacCatalog = await screen.findByRole('button', { name: en.vaccinations.open_catalog });
    const vacAdd = screen.getByRole('button', { name: en.vaccinations.add_vaccine });
    const vacList = screen.getByRole('button', { name: en.common.list_view });
    expect(vacCatalog.closest('[data-sticky-toolbar="true"]')?.className).toContain('flex-wrap');
    expect(vacCatalog.className).toContain('shrink-0');
    expect(vacCatalog.className).toContain('whitespace-nowrap');
    expect(vacAdd.className).toContain('shrink-0');
    expect(vacAdd.className).toContain('whitespace-nowrap');
    expect(vacList).toHaveAttribute('aria-pressed', 'false');
    expect(vacList.closest('.flex-wrap')).not.toBeNull();
    await expectNoAxeViolations();
    vac.unmount();

    const allergy = renderWithProviders(<AllergyList />);
    const allergyCatalog = await screen.findByRole('button', { name: en.allergies.open_catalog });
    const allergyAdd = screen.getByRole('button', { name: en.allergies.add_allergy });
    const allergyGrid = screen.getByRole('button', { name: en.common.grid_view });
    expect(allergyCatalog.closest('[data-sticky-toolbar="true"]')?.className).toContain('flex-wrap');
    expect(allergyCatalog.className).toContain('shrink-0');
    expect(allergyCatalog.className).toContain('whitespace-nowrap');
    expect(allergyAdd.className).toContain('shrink-0');
    expect(allergyAdd.className).toContain('whitespace-nowrap');
    expect(allergyGrid.closest('.flex-wrap')).not.toBeNull();
    await expectNoAxeViolations();
    allergy.unmount();

    const events = renderWithProviders(<ClinicalEventList />);
    const eventCreate = await screen.findByRole('button', { name: en.events.record_new_event });
    const eventGrid = screen.getByRole('button', { name: en.common.grid_view });
    expect(eventCreate.closest('[data-sticky-toolbar="true"]')?.className).toContain('flex-wrap');
    expect(eventCreate.className).toContain('shrink-0');
    expect(eventCreate.className).toContain('whitespace-nowrap');
    expect(eventGrid).toHaveAttribute('aria-pressed', 'false');
    expect(eventGrid.closest('.flex-wrap')).not.toBeNull();
    await expectNoAxeViolations();
    events.unmount();

    fx.eventDetail = {
      id: 'e1',
      patient_id: 'patient-1',
      title: 'Migraine episode',
      status: 'ACTIVE',
      description: 'Throbbing pain',
      onset_date: '2026-01-01',
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      type_details: { name: 'Migraine', slug: 'pain-episode', color: '#6366f1' },
      occurrences: [],
      examinations: [],
      observations: [],
      event_metadata: {},
    };
    renderWithProviders(
      <Routes>
        <Route path="/events/:eventId" element={<ClinicalEventDetail />} />
      </Routes>,
      '/events/e1',
    );
    expect(
      await screen.findByRole('button', { name: en.common.edit }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.common.delete }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('AIChat page: labelled tabs/More menu, single New Chat, history bottom sheet and overlay axe', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AIChatPage />, '/ai-assistant');

    expect(
      await screen.findByRole('tablist', { name: en.ai_chat.tabs.label }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('tab', { name: en.ai_chat.tabs.chat }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('tab', { name: en.ai_chat.tabs.insights }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('tab', { name: en.ai_chat.tabs.actions }),
    ).toBeInTheDocument();

    const historyButton = screen.getByRole('button', {
      name: en.ai_chat.tooltips.history,
    });
    expect(historyButton).toHaveAttribute('aria-expanded', 'false');
    const newChatButtons = screen.getAllByRole('button', {
      name: en.ai_chat.tooltips.new_chat,
    });
    const toolbarNewChat = newChatButtons.find((button) => button.closest('aside') === null);
    expect(toolbarNewChat).toBeDefined();
    expect(toolbarNewChat?.className).toContain('lg:hidden');
    expect(newChatButtons.filter((button) => button.closest('aside') === null)).toHaveLength(1);
    expect(vi.mocked(listChatSessions)).toHaveBeenCalledWith('patient-1');
    expect(
      vi.mocked(listChatSessions).mock.calls.every(([pid]) => pid === 'patient-1'),
    ).toBe(true);
    await expectNoAxeViolations();

    const moreButton = screen.getByRole('button', { name: en.ai_chat.more });
    expect(moreButton).toHaveAttribute('aria-expanded', 'false');
    await user.click(moreButton);
    expect(moreButton).toHaveAttribute('aria-expanded', 'true');
    const menu = screen.getByRole('menu', { name: en.ai_chat.more });
    expect(
      within(menu).getByRole('menuitem', {
        name: en.ai_chat.tooltips.agent_capabilities,
      }),
    ).toBeInTheDocument();
    expect(
      within(menu).getByRole('menuitem', { name: en.ai_chat.tooltips.ledger }),
    ).toBeInTheDocument();
    expect(
      within(menu).getByRole('menuitem', { name: en.ai_chat.tooltips.minimize }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();

    await user.click(historyButton);
    const sheet = await screen.findByRole('dialog', {
      name: en.ai_chat.history.title,
    });
    expect(sheet).toBeInTheDocument();
    const closeButton = within(sheet).getByRole('button', {
      name: en.common.close,
    });
    expect(closeButton).toHaveFocus();
    expect(sheet.contains(document.activeElement)).toBe(true);
    expect(vi.mocked(listChatSessions)).toHaveBeenCalledWith('patient-1');
    expect(
      vi.mocked(listChatSessions).mock.calls.every(([pid]) => pid === 'patient-1'),
    ).toBe(true);
    await expectNoAxeViolations();

    const sheetFocusables = Array.from(
      sheet.querySelectorAll<HTMLElement>(
        'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
    const lastFocusable = sheetFocusables[sheetFocusables.length - 1];
    lastFocusable.focus();
    await user.tab();
    expect(closeButton).toHaveFocus();

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: en.ai_chat.history.title }),
      ).not.toBeInTheDocument(),
    );
    expect(historyButton).toHaveFocus();

    await user.click(historyButton);
    const reopenedSheet = await screen.findByRole('dialog', {
      name: en.ai_chat.history.title,
    });
    const closeReopened = within(reopenedSheet).getByRole('button', {
      name: en.common.close,
    });
    expect(closeReopened).toHaveFocus();
    await user.click(closeReopened);
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: en.ai_chat.history.title }),
      ).not.toBeInTheDocument(),
    );
    expect(historyButton).toHaveFocus();
  });

  it('AIChat page phone New Chat starts fresh without reopening the old session (scoping unchanged)', async () => {
    vi.mocked(listChatSessions).mockResolvedValue([
      { id: 's1', title: 'Old consultation', updated_at: '2026-01-01T00:00:00Z' } as any,
    ]);
    vi.mocked(getChatSessionMessages).mockResolvedValue([
      {
        id: 'm1',
        role: 'assistant',
        content: { text: 'old session content' },
        created_at: '2026-01-01T00:00:00Z',
      } as any,
    ]);
    const user = userEvent.setup();
    renderWithProviders(
      <Routes>
        <Route path="/ai-assistant" element={<AIChatPage />} />
        <Route path="/ai-assistant/:sessionId" element={<AIChatPage />} />
      </Routes>,
      '/ai-assistant/s1',
    );

    expect(await screen.findByText('old session content')).toBeInTheDocument();
    expect(vi.mocked(getChatSessionMessages)).toHaveBeenCalledWith('s1');
    expect(vi.mocked(listChatSessions)).toHaveBeenCalledWith('patient-1');

    const newChatButtons = screen.getAllByRole('button', {
      name: en.ai_chat.tooltips.new_chat,
    });
    const toolbarNewChat = newChatButtons.find((button) => button.closest('aside') === null);
    expect(toolbarNewChat).toBeDefined();
    expect(toolbarNewChat?.className).toContain('lg:hidden');
    await user.click(toolbarNewChat!);

    await waitFor(() =>
      expect(screen.queryByText('old session content')).not.toBeInTheDocument(),
    );
    expect(
      vi.mocked(getChatSessionMessages).mock.calls.filter(([id]) => id === 's1'),
    ).toHaveLength(1);
    expect(
      vi.mocked(listChatSessions).mock.calls.every(([pid]) => pid === 'patient-1'),
    ).toBe(true);
  });

  it('TaskManager: status filter, search and log buttons are named', async () => {
    renderWithProviders(<TaskManager />);

    expect(
      await screen.findByRole('combobox', { name: en.common.status }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: en.common.search }),
    ).toBeInTheDocument();
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });
  });

  it('Doctor/Organization/Patient detail: destructive icon buttons are named', async () => {
    const { getDoctor } = await import('../../services/doctorService');
    vi.mocked(getDoctor).mockResolvedValue({
      id: 'doctor-1',
      name: 'House',
      specialty: 'Diagnostics',
    } as any);
    const doctor = renderWithProviders(
      <Routes>
        <Route path="/doctors/:doctorId" element={<DoctorDetail />} />
      </Routes>,
      '/doctors/doctor-1',
    );
    expect(
      await screen.findByRole('button', { name: en.doctors.delete_doctor_title }),
    ).toBeInTheDocument();
    // DoctorDetail heading order is normalized in W2 (single h1, hero h2).
    await expectNoAxeViolations();
    doctor.unmount();

    const { getOrganization } = await import('../../services/organizationService');
    vi.mocked(getOrganization).mockResolvedValue({
      id: 'org-1',
      name: 'Clinic',
      telecom: [],
      address: [],
      doctors: [],
      departments: [],
    } as any);
    const org = renderWithProviders(
      <Routes>
        <Route path="/organizations/:organizationId" element={<OrganizationDetail />} />
      </Routes>,
      '/organizations/org-1',
    );
    expect(
      await screen.findByRole('button', {
        name: en.organizations.delete_organization_title,
      }),
    ).toBeInTheDocument();
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });
    org.unmount();

    fx.allergies = [
      {
        id: 'a1',
        clinical_status: 'ACTIVE',
        criticality: 'HIGH',
        code: { text: 'Penicillin' },
        category: 'MEDICATION',
        reactions: [],
      },
      {
        id: 'a2',
        clinical_status: 'RESOLVED',
        criticality: 'LOW',
        code: { text: 'Pollen' },
        category: 'ENVIRONMENT',
        reactions: [],
        resolved_date: '2025-01-01',
      },
    ];
    fx.medications = [
      {
        id: 'm1',
        status: 'active',
        code: { text: 'Aspirin' },
        dosage: '100 mg',
        frequency: { type: 'daily', frequency: 1 },
        start_date: '2026-01-01',
      },
    ];
    const { getPatient } = await import('../../services/patientService');
    vi.mocked(getPatient).mockResolvedValue(fx.patients[0] as any);
    renderWithProviders(
      <Routes>
        <Route path="/patients/:patientId" element={<PatientDetail />} />
      </Routes>,
      '/patients/patient-1',
    );
    expect(
      await screen.findByRole('button', { name: en.patients.delete_patient }),
    ).toBeInTheDocument();
    // Real summaries are rendered (not mocked): their audited controls exist and are named.
    expect((await screen.findAllByText('Penicillin')).length).toBeGreaterThan(0);
    expect((await screen.findAllByText('Aspirin')).length).toBeGreaterThan(0);
    const compactButtons = screen.getAllByRole('button', {
      name: en.allergies.compact_view,
    });
    expect(compactButtons.length).toBeGreaterThanOrEqual(2);
    expect(
      compactButtons.every(
        (button) =>
          button.getAttribute('aria-label') === en.allergies.compact_view &&
          button.hasAttribute('aria-pressed'),
      ),
    ).toBe(true);
    const timelineButtons = screen.getAllByRole('button', {
      name: en.allergies.timeline_view,
    });
    expect(timelineButtons.length).toBeGreaterThanOrEqual(2);
    expect(
      timelineButtons.every(
        (button) =>
          button.getAttribute('aria-label') === en.allergies.timeline_view &&
          button.hasAttribute('aria-pressed'),
      ),
    ).toBe(true);
    const calendarButton = screen.getByRole('button', {
      name: en.dashboard.cards.unified_schedule,
    });
    expect(calendarButton).toHaveAttribute(
      'aria-label',
      en.dashboard.cards.unified_schedule,
    );
    expect(calendarButton).toHaveAttribute('aria-pressed', 'false');
    const editButtons = screen.getAllByRole('button', { name: en.common.edit });
    expect(editButtons.length).toBeGreaterThanOrEqual(1);
    expect(
      editButtons.every((button) => button.getAttribute('aria-label') === en.common.edit),
    ).toBe(true);
    const deleteButtons = screen.getAllByRole('button', { name: en.common.delete });
    expect(deleteButtons.length).toBeGreaterThanOrEqual(1);
    expect(
      deleteButtons.every((button) => button.getAttribute('aria-label') === en.common.delete),
    ).toBe(true);
    await expectNoAxeViolations(document.body, {
      rules: { 'heading-order': { enabled: false } },
    });
  });

  it('BiomarkerCard: empty state shows only a dash, keeps full titles and has no log-reading CTA', () => {
    renderWithProviders(
      <BiomarkerCard
        id="card-empty"
        config={{ biomarker: 'systolic-bp', icon: 'activity', showSparkline: false }}
        isEditMode={false}
        availableBiomarkers={[{ slug: 'systolic-bp', name: 'Systolic blood pressure' }]}
        data={[]}
        onUpdateConfig={vi.fn()}
      />,
    );
    expect(screen.queryByText(en.common.no_data)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: en.biomarkers.log_reading.button })).not.toBeInTheDocument();
    expect(screen.getByText('--')).toBeInTheDocument();
    const title = screen.getByRole('heading', { level: 3, name: 'Systolic blood pressure' });
    expect(title.className).toContain('line-clamp-2');
    expect(title.className).toContain('break-words');
    expect(title.className).not.toContain('truncate');
  });

  it('BiomarkerCard: decorative icon is not a button and edit controls are named', async () => {
    const config = { biomarker: 'glucose', icon: 'activity', showSparkline: false };
    const data = [
      {
        date: '2026-01-01',
        value: 5.1,
        unit: 'mmol/L',
        status: 'Normal',
        biomarker_id: 'b1',
      },
    ];
    const view = renderWithProviders(
      <BiomarkerCard
        id="card-1"
        config={config}
        isEditMode={false}
        availableBiomarkers={[]}
        data={data}
        onUpdateConfig={vi.fn()}
      />,
    );
    expect(screen.queryByRole('button', { name: en.dashboard.change_icon })).not.toBeInTheDocument();
    await expectNoAxeViolations();
    view.unmount();

    renderWithProviders(
      <BiomarkerCard
        id="card-1"
        config={config}
        isEditMode={true}
        availableBiomarkers={[]}
        data={data}
        onUpdateConfig={vi.fn()}
      />,
    );
    expect(
      screen.getByRole('button', { name: en.dashboard.change_icon }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.dashboard.toggle_sparkline }),
    ).toHaveAttribute('aria-pressed', 'false');
    await expectNoAxeViolations();
  });

  it('ChatAttachmentPicker and preview rail: i18n names and keyboard-operable media', async () => {
    const attachment = (id: string, name: string) => ({
      id,
      name,
      size: 100,
      mimeType: 'image/png',
      status: ChatAttachmentStatus.Ready,
      dataUrl: 'data:image/png;base64,AAAA',
    });
    const onRemove = vi.fn();
    const user = userEvent.setup();
    const picker = renderWithProviders(
      <ChatAttachmentPicker attachments={[]} onChange={vi.fn()} />,
    );
    const pickerInput = picker.container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement;
    expect(pickerInput).toHaveAttribute('type', 'file');
    expect(pickerInput).toHaveAttribute('aria-label', en.ai_chat.attachments.add);
    expect(
      screen.getByRole('button', { name: en.ai_chat.attachments.add }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
    picker.unmount();

    renderWithProviders(
      <ChatAttachmentPreviewRail
        attachments={[attachment('a1', 'scan.png'), attachment('a2', 'xray.png')]}
        onRemove={onRemove}
      />,
    );
    expect(
      screen.getAllByRole('button', { name: en.ai_chat.attachments.preview }),
    ).toHaveLength(2);
    expect(screen.getByAltText('scan.png')).toBeInTheDocument();
    const removeButtons = screen.getAllByRole('button', {
      name: en.ai_chat.attachments.remove,
    });
    expect(removeButtons).toHaveLength(2);
    const removeFirst = removeButtons[0];
    await expectNoAxeViolations();
    removeFirst.focus();
    expect(removeFirst).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(onRemove).toHaveBeenCalledWith('a1');

    const firstPreview = screen.getAllByRole('button', {
      name: en.ai_chat.attachments.preview,
    })[0];
    firstPreview.focus();
    await user.keyboard(' ');
    expect(
      screen.getByRole('button', { name: en.ai_chat.attachments.previous }),
    ).toHaveAttribute('aria-label', en.ai_chat.attachments.previous);
    expect(
      screen.getByRole('button', { name: en.ai_chat.attachments.next }),
    ).toHaveAttribute('aria-label', en.ai_chat.attachments.next);
    await expectNoAxeViolations();
  });

  it('AIChatInterface: header controls keep static-i18n accessible names', async () => {
    renderWithProviders(<AIChatInterface isFullScreen />, '/ai-assistant');

    expect(
      await screen.findByRole('button', { name: en.ai_chat.tooltips.new_chat }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.ai_chat.tooltips.agent_capabilities }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.ai_chat.tooltips.ledger }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.ai_chat.tooltips.minimize }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: en.ai_chat.tooltips.history }),
    ).toBeInTheDocument();
    await expectNoAxeViolations();
  });
});

describe('W1 negative fixture — the detector reports broken controls', () => {
  it('axe reports an unnamed icon button, an unlabelled select and a switch missing aria-checked', async () => {
    const { container } = render(
      <div>
        <button type="button" data-testid="negative-icon-button">
          <svg aria-hidden="true" width="16" height="16" />
        </button>
        <select data-testid="negative-select" defaultValue="a">
          <option value="a">A</option>
        </select>
        <button type="button" role="switch" data-testid="negative-switch">
          <span />
        </button>
      </div>,
    );

    const results = await axe(container);
    const ruleIds = results.violations.map((violation) => violation.id);
    expect(ruleIds).toContain('button-name');
    expect(ruleIds.some((id) => id === 'select-name' || id === 'label')).toBe(true);
    expect(ruleIds).toContain('aria-required-attr');

    // A toggle that is not a switch also fails the switch contract helper.
    const nonSwitchToggle = document.createElement('button');
    nonSwitchToggle.textContent = 'Smart mode';
    expect(switchContractViolations(nonSwitchToggle)).toEqual([
      'missing role="switch"',
      'missing aria-checked',
    ]);
  });
});

function switchContractViolations(element: Element): string[] {
  const violations: string[] = [];
  if (element.getAttribute('role') !== 'switch') violations.push('missing role="switch"');
  if (!element.hasAttribute('aria-checked')) violations.push('missing aria-checked');
  return violations;
}

/**
 * Raw-select inventory (Plan 0022 W1 §5). Every raw `<select>` in the
 * enumerated W1-owned source files must carry `aria-label`, `aria-labelledby`,
 * a matching `<label htmlFor>` or an encapsulated `<label>`.
 */
const SELECT_SCANNED_FILES = [
  'components/layout/Header.tsx',
  'components/layout/Sidebar.tsx',
  'components/layout/NotificationBell.tsx',
  'components/layout/AIChatInterface.tsx',
  'pages/AI/AIChat.tsx',
  'components/settings/SettingsPanel.tsx',
  'components/settings/AgentSettings.tsx',
  'components/notifications/NotificationSettings.tsx',
  'components/notifications/AdminNotificationCenter.tsx',
  'components/notifications/NotificationRules.tsx',
  'pages/Settings/ExportImport.tsx',
  'pages/Settings/AppearanceSettings.tsx',
  'pages/Settings/ToolsConfig.tsx',
  'pages/Admin/CatalogManagement.tsx',
  'pages/Anatomy/AnatomyExplorer.tsx',
  'components/catalog/CatalogRelationsGraph.tsx',
  'pages/Examinations/ExaminationUpload.tsx',
  'pages/Doctors/DoctorDetail.tsx',
  'pages/Organizations/OrganizationDetail.tsx',
  'pages/Patients/PatientDetail.tsx',
  'components/dashboard/cards/BiomarkerCard.tsx',
  'pages/TaskManager.tsx',
  'pages/Notifications/NotificationManagement.tsx',
  'pages/Medications/MedicationList.tsx',
  'pages/Vaccinations/VaccinationList.tsx',
  'pages/Allergies/AllergyList.tsx',
  'pages/Events/ClinicalEventList.tsx',
  'pages/Events/ClinicalEventDetail.tsx',
  'components/medications/MedicationCard.tsx',
  'components/vaccinations/VaccinationCard.tsx',
  'components/allergies/AllergyCard.tsx',
  'pages/Admin/UserManagement.tsx',
  'pages/Admin/TenantDetail.tsx',
  'pages/Admin/AtlasManager.tsx',
  'pages/Analytics/CorrelativeAnalytics.tsx',
];

function openingTag(source: string, start: number): { tag: string; end: number } {
  let index = start + '<select'.length;
  let braceDepth = 0;
  let quote: string | null = null;
  while (index < source.length) {
    const char = source[index];
    if (quote) {
      if (char === quote && source[index - 1] !== '\\') quote = null;
    } else if (char === '"' || char === "'" || char === '`') {
      quote = char;
    } else if (char === '{') {
      braceDepth += 1;
    } else if (char === '}') {
      braceDepth -= 1;
    } else if (char === '>' && braceDepth === 0) {
      break;
    }
    index += 1;
  }
  return { tag: source.slice(start, index + 1), end: index + 1 };
}

function attributeValue(tag: string, name: string): string | null {
  const match = tag.match(
    new RegExp(`\\b${name}=(?:"([^"]+)"|'([^']+)'|\\{\\s*[\`'"]([^\`'"]+)[\`'"]\\s*\\})`),
  );
  if (!match) return null;
  return match[1] ?? match[2] ?? match[3] ?? null;
}

function hasNonEmptyAriaName(tag: string): boolean {
  for (const name of ['aria-label', 'aria-labelledby']) {
    const match = tag.match(
      new RegExp(`\\b${name}=(?:"([^"]*)"|'([^']*)'|\\{\\s*([\\s\\S]*?)\\s*\\})`),
    );
    if (!match) continue;
    if (match[1] !== undefined) {
      if (match[1].trim().length > 0) return true;
      continue;
    }
    if (match[2] !== undefined) {
      if (match[2].trim().length > 0) return true;
      continue;
    }
    const expression = (match[3] ?? '').trim();
    if (expression.length === 0) continue;
    const quoted = expression.match(/^(['"])([\s\S]*)\1$/);
    if (quoted) {
      if (quoted[2].trim().length > 0) return true;
      continue;
    }
    const template = expression.match(/^`([\s\S]*)`$/);
    if (template) {
      if (template[1].includes('${') || template[1].trim().length > 0) {
        return true;
      }
      continue;
    }
    return true;
  }
  return false;
}

function hasEncapsulatingLabel(source: string, selectIndex: number): boolean {
  const before = source.slice(0, selectIndex);
  const lastOpen = before.lastIndexOf('<label');
  if (lastOpen === -1) return false;
  let depth = 0;
  const tagPattern = /<label\b|<\/label\s*>/g;
  tagPattern.lastIndex = lastOpen;
  let tagMatch: RegExpExecArray | null;
  while ((tagMatch = tagPattern.exec(source)) !== null) {
    if (tagMatch[0].startsWith('</')) {
      depth -= 1;
      if (depth === 0) return tagMatch.index > selectIndex;
    } else {
      depth += 1;
    }
  }
  return false;
}

function unlabelledSelects(source: string): number[] {
  const lines: number[] = [];
  const selectPattern = /<select\b/g;
  let match: RegExpExecArray | null;
  while ((match = selectPattern.exec(source)) !== null) {
    const { tag } = openingTag(source, match.index);
    const hasAria = hasNonEmptyAriaName(tag);
    const id = attributeValue(tag, 'id');
    const hasMatchingLabel =
      id !== null &&
      (source.includes(`htmlFor="${id}"`) ||
        source.includes(`htmlFor='${id}'`) ||
        source.includes(`htmlFor={\`${id}\`}`) ||
        source.includes(`htmlFor={"${id}"}`) ||
        source.includes(`htmlFor={'${id}'}`));
    const before = source.slice(0, match.index);
    const encapsulated = hasEncapsulatingLabel(source, match.index);
    if (!hasAria && !hasMatchingLabel && !encapsulated) {
      lines.push(before.split('\n').length);
    }
  }
  return lines;
}

describe('W1 raw-select inventory', () => {
  const srcRoot = join(dirname(fileURLToPath(import.meta.url)), '..', '..');

  it('every raw <select> in the enumerated W1 files is labelled', () => {
    let selectCount = 0;
    const offenders: string[] = [];
    for (const relative of SELECT_SCANNED_FILES) {
      const source = readFileSync(join(srcRoot, relative), 'utf8');
      selectCount += (source.match(/<select\b/g) ?? []).length;
      for (const line of unlabelledSelects(source)) {
        offenders.push(`${relative}:${line}`);
      }
    }
    expect(selectCount).toBeGreaterThanOrEqual(20);
    expect(offenders).toEqual([]);
  });

  it('the scanner itself flags an unlabelled select and accepts a labelled one', () => {
    expect(unlabelledSelects('<div><select><option>A</option></select></div>')).toEqual([1]);
    expect(
      unlabelledSelects(
        '<label htmlFor="x">X</label><select id="x"><option>A</option></select>',
      ),
    ).toEqual([]);
    expect(
      unlabelledSelects('<select aria-label="X"><option>A</option></select>'),
    ).toEqual([]);
    expect(
      unlabelledSelects('<select aria-label=""><option>A</option></select>'),
    ).toEqual([1]);
    expect(
      unlabelledSelects("<select aria-label={''}><option>A</option></select>"),
    ).toEqual([1]);
    expect(
      unlabelledSelects('<select aria-label="   "><option>A</option></select>'),
    ).toEqual([1]);
    expect(
      unlabelledSelects('<select aria-label={t("x")}><option>A</option></select>'),
    ).toEqual([]);
    expect(
      unlabelledSelects(
        '<select aria-labelledby={titleId}><option>A</option></select>',
      ),
    ).toEqual([]);
    expect(
      unlabelledSelects(
        '<label>X</label><select id="other"><option>A</option></select>',
      ),
    ).toEqual([1]);
    expect(
      unlabelledSelects(
        '<label>X</label><select id="other"><option>A</option></select></label>',
      ),
    ).toEqual([1]);
    expect(
      unlabelledSelects(
        '<label>X<select><option>A</option></select><label>Y</label>',
      ),
    ).toEqual([1]);
    expect(
      unlabelledSelects(
        '<label>X<select><option>A</option></select></label>',
      ),
    ).toEqual([]);
  });
});
