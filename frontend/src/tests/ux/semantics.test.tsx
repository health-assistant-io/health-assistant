/**
 * Plan 0022 W2 — heading/landmark semantics, tabs/listbox patterns, citation
 * popover and focusable scroll regions.
 *
 * Covers the ten W2-owned surfaces (UX-SHELL-17/18, UX-REC-29, UX-TRT-11,
 * UX-CAT-14/21/22, UX-ADM-S-09, UX-XC-10/11) with DOM/behaviour tests,
 * heading-outline and overflow-scanner detectors (with negative fixtures),
 * overlay-open axe scans on document.body with heading-order enabled, and
 * permission-store/service-mocked admin component coverage without
 * HA_SYSTEM_* credentials.
 *
 * jsdom limitation: axe cannot measure scrollable geometry, so the overflow
 * source scanner proves focusable/named wrappers statically; real keyboard
 * scrolling remains W5/demo-matrix evidence.
 */
import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { axe } from 'jest-axe';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';

import i18n from '../../i18n';
import en from '../../locales/en.json';

const fx = vi.hoisted(() => ({
  patients: [
    {
      id: 'patient-1',
      user_id: 'u1',
      name: { given: ['Maria'], family: 'Papadopoulou' },
      gender: 'female',
      birth_date: '1990-01-01',
      mrn: 'MRN-1',
    },
  ],
  medications: [] as any[],
  allergyRecords: [] as any[],
  immunizations: [] as any[],
  events: [] as any[],
  eventDetail: null as any,
  notificationInbox: [] as any[],
  observation: null as any,
  document: null as any,
  examination: null as any,
  doctor: {
    id: 'doctor-1',
    name: 'House',
    specialty: 'Diagnostics',
    phone: '555-0100',
    email: 'house@clinic.test',
    telecom: [],
    address: [],
  },
  catalogTypes: [] as any[],
  catalogItems: [] as any[],
  costRows: [] as any[],
  priceOverrides: [] as any[],
  auditEvents: [] as any[],
  seedSources: [] as any[],
  biomarker: null as any,
  observationService: vi.fn(),
  saveAIPrice: vi.fn(async () => undefined),
  deleteAIPrice: vi.fn(async () => undefined),
  setPreference: vi.fn(async () => undefined),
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
        if (url.includes('/task-monitor/stats')) {
          return {
            data: {
              documents: { by_status: {}, stalled: 0 },
              examinations: { by_status: {}, stalled: 0 },
            },
          };
        }
        if (url.includes('/clinical-events')) return { data: fx.events };
        return { data: [] };
      }),
      post: vi.fn(async () => ({ data: {} })),
    },
  };
});

vi.mock('../../api/aiConfig', () => ({
  getAICosts: vi.fn(async () => ({
    rows: fx.costRows,
    total_cost_micros: 0,
    total_calls: 0,
  })),
  getAIPrices: vi.fn(async () => ({
    overrides: fx.priceOverrides,
    effective: [],
  })),
  saveAIPrice: fx.saveAIPrice,
  deleteAIPrice: fx.deleteAIPrice,
}));

vi.mock('../../api/personas', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/personas')>();
  return {
    ...actual,
    getPersonaBootstrap: vi.fn(async () => ({
      enabled: false,
      personas: [],
      default: null,
      pinned: null,
      pinned_locale: null,
      tool_catalog: [],
      unavailable_tools: [],
    })),
    listPersonas: vi.fn(async () => []),
    listAdminPersonas: vi.fn(async () => []),
    getAdminDefault: vi.fn(async () => null),
    setAdminDefault: vi.fn(async () => null),
    setAdminDefaultLock: vi.fn(async () => null),
    setPersonaDefault: vi.fn(async () => null),
    duplicatePersona: vi.fn(async () => ({ id: 'copy-1' })),
    duplicatePersonaForScope: vi.fn(async () => ({ id: 'copy-1' })),
    archivePersona: vi.fn(async () => undefined),
    deletePersonaForScope: vi.fn(async () => undefined),
    personaErrorDetail: vi.fn(() => null),
    getToolPolicy: vi.fn(async () => ({ scope: 'tenant', allowlist_mode: 'open', rules: [] })),
    listPersonaTools: vi.fn(async () => ({ tools: [], rules: [], unavailable_tools: [] })),
  };
});

vi.mock('react-grid-layout/legacy', () => ({ // # gate-allow: *, package subpath
  Responsive: ({ children }: { children?: React.ReactNode }) => <div>{children}</div>,
  WidthProvider: (Component: React.ComponentType<any>) => Component,
}));

vi.mock('../../services/dashboardLayoutService', () => ({
  createPatientLayout: vi.fn(async () => ({
    id: 'layout-default',
    name: 'Default',
    is_default: true,
    layout_config: { lg: [], md: [], sm: [], xs: [], xxs: [] },
    cards_config: [],
  })),
  updatePatientLayout: vi.fn(async () => ({})),
  getPatientLayouts: vi.fn(async () => [
    {
      id: 'layout-default',
      name: 'Default',
      is_default: true,
      layout_config: { lg: [], md: [], sm: [], xs: [], xxs: [] },
      cards_config: [],
    },
  ]),
  deletePatientLayout: vi.fn(async () => undefined),
}));

vi.mock('../../services/notificationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/notificationService')>();
  return {
    ...actual,
    notificationService: {
      ...actual.notificationService,
      getInbox: vi.fn(async () => ({ items: fx.notificationInbox, total: fx.notificationInbox.length })),
      getUnreadCount: vi.fn(async () => 0),
      markRead: vi.fn(async () => undefined),
      markDismissed: vi.fn(async () => undefined),
      markAllRead: vi.fn(async () => undefined),
      getPreferences: vi.fn(async () => []),
      setPreference: fx.setPreference,
      getAdminFeed: vi.fn(async () => ({ items: [], total: 0 })),
      getAdminStats: vi.fn(async () => ({
        by_source: {},
        by_category: {},
        delivery: {},
        recipients: 0,
        unique_recipients: 0,
        total: 0,
      })),
      getDeliveryDetail: vi.fn(async () => null),
      broadcast: vi.fn(async () => ({})),
      listRules: vi.fn(async () => []),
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
    getPatient: vi.fn(async () => fx.patients[0]),
    deletePatient: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/tenantService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/tenantService')>();
  return {
    ...actual,
    getMyTenant: vi.fn(async () => ({
      id: 't1',
      name: 'Clinic',
      slug: 'clinic',
      is_active: true,
      settings: {},
    })),
    listTenants: vi.fn(async () => ({
      items: [{ id: 't1', name: 'Clinic', slug: 'clinic', is_active: true, settings: {} }],
      total: 1,
    })),
  };
});

vi.mock('../../services/settingsService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/settingsService')>();
  return {
    ...actual,
    settingsService: {
      ...actual.settingsService,
      getDefinitions: vi.fn(async () => ({ definitions: [], categories: [] })),
      getOverrides: vi.fn(async () => ({ overrides: [] })),
      getEffective: vi.fn(async () => ({
        effective: { 'appearance.show_reference_ranges': true },
        sources: {},
      })),
      updateOverride: vi.fn(async () => ({})),
      resetOverride: vi.fn(async () => ({})),
    },
  };
});

vi.mock('../../services/doctorService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/doctorService')>();
  return {
    ...actual,
    listDoctors: vi.fn(async () => []),
    getDoctor: vi.fn(async () => fx.doctor),
    getExaminations: vi.fn(async () => []),
    createDoctor: vi.fn(async () => ({ id: 'doctor-2', name: 'New' })),
    deleteDoctor: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/organizationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/organizationService')>();
  return {
    ...actual,
    listOrganizations: vi.fn(async () => []),
    getOrganization: vi.fn(async () => null),
    createOrganization: vi.fn(async () => ({ id: 'org-1', name: 'Clinic' })),
    deleteOrganization: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/examinationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/examinationService')>();
  return {
    ...actual,
    getExaminations: vi.fn(async () => []),
    getExamination: vi.fn(async () => ({
      id: 'exam-1',
      category: 'Blood Panel',
      examination_date: '2026-01-02T00:00:00Z',
      patient_id: 'patient-1',
      doctors: [],
      documents: [],
      diagnoses: [],
      medications: [],
      extraction_status: 'completed',
    })),
    getExaminationDocuments: vi.fn(async () => []),
    updateExamination: vi.fn(async () => ({})),
    deleteExamination: vi.fn(async () => undefined),
    extractExamination: vi.fn(async () => ({})),
    getExaminationStatus: vi.fn(async () => ({ status: 'completed' })),
    getExaminationCategories: vi.fn(async () => []),
    createExaminationCategory: vi.fn(async () => ({ id: 'cat-1', name: 'Clinical', slug: 'clinical' })),
    createExamination: vi.fn(async () => ({ id: 'exam-new' })),
  };
});

vi.mock('../../services/documentService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/documentService')>();
  return {
    ...actual,
    getDocument: vi.fn(async () => fx.document),
    uploadDocument: vi.fn(async () => ({})),
    updateDocument: vi.fn(async () => ({})),
    getTempPreviewUrl: vi.fn(async () => ({ url: 'blob:mock', totalPages: 1 })),
    getDocumentDownloadUrl: vi.fn(async () => ({ url: 'blob:mock' })),
    triggerDocumentDownload: vi.fn(async () => undefined),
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
      getBiomarkerById: vi.fn(async () => fx.biomarker),
      getAllBiomarkers: vi.fn(async () => []),
      getUnits: vi.fn(async () => []),
      retryMigration: vi.fn(async () => fx.biomarker),
    },
  };
});

vi.mock('../../services/analyticsService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/analyticsService')>();
  return {
    ...actual,
    getDashboardData: vi.fn(async () => ({
      summary: { total_documents: 0, total_observations: 0, last_upload: '' },
      recent_documents: [],
      alerts: [],
      latest_examination: null,
      latest_imaging: [],
      latest_labs: [],
    })),
    getCachedDashboardData: vi.fn(async () => null),
    getBiomarkerTrends: vi.fn(async () => ({ biomarkers: {} })),
    getCachedBiomarkerTrends: vi.fn(async () => null),
    getCgmAnalytics: vi.fn(async () => ({})),
  };
});

vi.mock('../../services/observationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/observationService')>();
  return {
    ...actual,
    getObservation: vi.fn(async () => fx.observation),
    deleteObservation: vi.fn(async () => ({ message: 'ok' })),
  };
});

vi.mock('../../services/medicationService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/medicationService')>();
  return {
    ...actual,
    getMedication: vi.fn(async () => ({
      id: 'med-1',
      name: 'Metformin',
      status: 'active',
      code: { text: 'Metformin' },
      dosage: '500 mg',
      frequency: { type: 'daily' },
      side_effects: [],
    })),
    getCatalogMedication: vi.fn(async () => ({ id: 'med-1', name: 'Metformin' })),
    getPatientMedications: vi.fn(async () => fx.medications),
    deletePatientMedication: vi.fn(async () => ({ message: 'ok' })),
    addPatientMedication: vi.fn(),
    updatePatientMedication: vi.fn(),
    getPatientMedicationUsage: vi.fn(async () => []),
    listMedications: vi.fn(async () => ({
      items: [
        {
          id: 'med-1',
          name: 'Metformin',
          status: 'active',
          code: { text: 'Metformin' },
          dosage: '500 mg',
          frequency: { type: 'daily' },
          side_effects: [],
        },
      ],
      total: 1,
    })),
    getMedicationById: vi.fn(async () => ({
      id: 'med-1',
      name: 'Metformin',
      status: 'active',
      code: { text: 'Metformin' },
      dosage: '500 mg',
      frequency: { type: 'daily' },
      side_effects: [],
    })),
  };
});

vi.mock('../../services/allergyService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/allergyService')>();
  return {
    ...actual,
    getPatientAllergies: vi.fn(async () => fx.allergyRecords),
    deletePatientAllergy: vi.fn(async () => ({ message: 'ok' })),
    getAllergy: vi.fn(async () => ({
      id: 'alg-1',
      name: 'Penicillin',
      category: 'MEDICATION',
      typical_reactions: [],
      reactions: [],
      code: { text: 'Penicillin' },
    })),
    getAllergyUsage: vi.fn(async () => []),
    getCatalogAllergy: vi.fn(async () => ({
      id: 'alg-1',
      name: 'Penicillin',
      category: 'MEDICATION',
      typical_reactions: [],
      reactions: [],
    })),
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

vi.mock('../../services/adminAuditService', () => ({
  listAuditEvents: vi.fn(async () => ({
    items: fx.auditEvents,
    total: fx.auditEvents.length,
  })),
  exportAuditEvents: vi.fn(async () => ({ truncated: false, totalMatched: 0 })),
  getAuditRetention: vi.fn(async () => ({
    policies: [],
    legal_holds: null,
    notes: 'Audit rows are never deleted.',
  })),
  verifyAuditChain: vi.fn(async () => ({
    chain: { chain_key: 'system', ok: true, entries: 0, head_seq: 0, first_bad_seq: null, reason: 'ok' },
  })),
}));

vi.mock('../../services/seedSourcesService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/seedSourcesService')>();
  return {
    ...actual,
    listSeedSources: vi.fn(async () => fx.seedSources),
    syncSeedSource: vi.fn(),
    checkSeedSourceUpdates: vi.fn(),
    pinSeedSource: vi.fn(),
    retireSeedSource: vi.fn(),
    revokeSeedVersion: vi.fn(),
    approveSeedVersion: vi.fn(),
    adoptSeedUpdates: vi.fn(),
    planSeedVersion: vi.fn(),
    installDefaultCatalog: vi.fn(),
    setSeedSourceEnabled: vi.fn(),
  };
});

vi.mock('../../services/seedService', () => ({
  downloadSeedsZip: vi.fn(async () => undefined),
}));

vi.mock('../../services/catalogService', () => ({
  listCatalogTypes: vi.fn(async () => ({ types: fx.catalogTypes })),
  listCatalogItems: vi.fn(async () => ({ items: fx.catalogItems, total: fx.catalogItems.length })),
  getCatalogItem: vi.fn(async () => fx.catalogItems[0] ?? null),
  createCatalogItem: vi.fn(),
  updateCatalogItem: vi.fn(),
  deleteCatalogItem: vi.fn(),
  promoteCatalogItem: vi.fn(),
  searchCatalogs: vi.fn(async () => ({ results: [] })),
  getCatalogRelations: vi.fn(async () => ({ start: null, nodes: [], edges: [] })),
  getCatalogGraph: vi.fn(async () => ({ nodes: [], edges: [], truncated: false })),
  getCatalogItemHistory: vi.fn(async () => ({ items: [] })),
  loadRelationTypes: vi.fn(async () => []),
  getRelationTypes: vi.fn(() => []),
  getRelationType: vi.fn(() => undefined),
  invalidateRelationTypes: vi.fn(),
}));

vi.mock('../../services/conceptService', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../services/conceptService')>();
  return {
    ...actual,
    restoreConcept: vi.fn(async () => ({})),
    createConcept: vi.fn(),
    updateConcept: vi.fn(),
    deleteConcept: vi.fn(),
    createEdge: vi.fn(),
    deleteEdge: vi.fn(),
  };
});

vi.mock('../../components/anatomy/atlas', () => ({
  useAnatomyAtlas: (selector: (s: any) => unknown) =>
    selector({
      figures: {},
      figureOrder: [],
      imageUrls: {},
      loaded: true,
      loading: false,
      error: null,
      load: vi.fn(async () => undefined),
      ensureLoaded: vi.fn(async () => undefined),
      getImage: vi.fn(async () => null),
      reset: vi.fn(),
    }),
  figuresByGroup: () => ({}),
  getMarker: () => null,
  markerForStructure: () => ({}),
}));

vi.mock('../../components/anatomy/OrganPreview', () => ({ OrganPreview: () => null }));
vi.mock('../../components/anatomy/AnatomyGraphModal', () => ({ AnatomyGraphModal: () => null }));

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
vi.mock('../../components/patients/PatientAccessPanel', () => ({
  PatientAccessPanel: () => <div data-testid="patient-access-panel">Access panel</div>,
}));
vi.mock('../../components/dashboard/shared/SearchableBiomarkerSelect', () => ({
  SearchableBiomarkerSelect: () => null,
}));
vi.mock('../../components/layout/SidebarFooter', () => ({ SidebarFooter: () => null }));
vi.mock('../../components/ui/CreateMenu', () => ({ default: () => null }));
vi.mock('../../components/ui/ImageViewer', () => ({ ImageViewer: () => null }));

// PatientDetail summary cards carry their own heading trees outside W2 scope.
vi.mock('../../components/patients/AllergySummary', () => ({
  AllergySummary: () => <div data-testid="allergy-summary" />,
}));
vi.mock('../../components/patients/MedicationSummary', () => ({
  MedicationSummary: () => <div data-testid="medication-summary" />,
}));
vi.mock('../../components/patients/BiomarkerSummary', () => ({
  default: () => <div data-testid="biomarker-summary" />,
}));
vi.mock('../../components/patients/ExaminationSummary', () => ({
  default: () => <div data-testid="examination-summary" />,
}));
vi.mock('../../components/patients/ClinicalEventSummary', () => ({
  default: () => <div data-testid="clinical-event-summary" />,
}));
vi.mock('../../components/patients/ScheduleSummary', () => ({
  default: () => <div data-testid="schedule-summary" />,
}));

vi.mock('../../components/biomarkers/tabs', () => ({
  BiomarkerInfoTab: () => <div data-testid="biomarker-info-tab" />,
  BiomarkerHistoryTab: () => <div data-testid="biomarker-history-tab" />,
  BiomarkerRelationsTab: () => <div data-testid="biomarker-relations-tab" />,
  BiomarkerSnapshotTab: () => <div data-testid="biomarker-snapshot-tab" />,
  BiomarkerTechnicalTab: () => <div data-testid="biomarker-technical-tab" />,
  BiomarkerTrendTab: () => <div data-testid="biomarker-trend-tab" />,
}));
vi.mock('../../components/biomarkers/BiomarkerSnapshotCard', () => ({
  BiomarkerSnapshotCard: () => null,
}));
vi.mock('../../components/biomarkers/MigrationProgressIndicator', () => ({
  MigrationProgressIndicator: () => null,
}));
vi.mock('../../components/biomarkers/LogBiomarkerReadingModal', () => ({
  LogBiomarkerReadingModal: () => null,
}));
vi.mock('../../components/biomarkers/EditBiomarkerReadingModal', () => ({
  EditBiomarkerReadingModal: () => null,
}));

// ExaminationDetail child chrome is outside the tab/scroll semantics under test.
vi.mock('../../components/ui/TaskProgressIndicator', () => ({
  TaskProgressIndicator: () => null,
}));
vi.mock('../../components/ui/DynamicIcon', () => ({ DynamicIcon: () => null }));
vi.mock('../../components/examinations/ExtractionStatusLine', () => ({
  ExtractionStatusLine: () => null,
}));
vi.mock('../../components/examinations/AddBiomarkerModal', () => ({
  AddBiomarkerModal: () => null,
}));
vi.mock('../../components/ui/ExaminationAIActions', () => ({
  ExaminationAIActions: () => null,
}));
vi.mock('../../components/ui/MedicationAIActions', () => ({
  MedicationAIActions: () => null,
}));
vi.mock('../../components/events/AssociatedEvents', () => ({
  AssociatedEvents: () => null,
}));
vi.mock('../../components/ui/AuthenticatedThumbnail', () => ({
  AuthenticatedThumbnail: () => null,
}));
vi.mock('../../components/ui/AuthenticatedImageViewer', () => ({
  AuthenticatedImageViewer: () => null,
}));
vi.mock('../../components/ui/AuthenticatedDicomViewer', () => ({
  AuthenticatedDicomViewer: () => null,
}));
vi.mock('../../components/ui/AuthenticatedPdfViewer', () => ({
  AuthenticatedPdfViewer: () => null,
}));
vi.mock('../../components/ui/AuthenticatedTextViewer', () => ({
  AuthenticatedTextViewer: () => null,
}));

// AIChat / AIChatInterface keep real chat chrome; only leave chat context lean.
vi.mock('../../components/chat/SessionList', () => ({
  SessionList: () => <div data-testid="session-list" />,
}));
vi.mock('../../components/chat/persona/HealthPersonaSwitcher', () => ({
  HealthPersonaSwitcher: () => null,
}));

import { useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import { useSettingsStore } from '../../store/slices/settingsSlice';

import { PageHeader } from '../../components/ui/PageHeader';
import Header from '../../components/layout/Header';
import Sidebar from '../../components/layout/Sidebar';
import DoctorDetail from '../../pages/Doctors/DoctorDetail';
import AboutPage from '../../pages/About/AboutPage';
import Dashboard from '../../pages/Dashboard/Dashboard';
import { DataCost } from '../../pages/Settings/DataCost';
import { PersonaListPage } from '../../components/settings/personas/PersonaListPage';
import { SetupLayout } from '../../components/setup/SetupLayout';
import PatientDetail from '../../pages/Patients/PatientDetail';
import ExaminationDetail from '../../pages/Examinations/ExaminationDetail';
import BiomarkerDetail from '../../pages/Biomarkers/BiomarkerDetail';
import { CatalogWorkspace } from '../../pages/Catalogs/CatalogWorkspace';
import { CatalogBrowser } from '../../components/catalog/CatalogBrowser';
import AIChatPage from '../../pages/AI/AIChat';
import { AIChatInterface } from '../../components/layout/AIChatInterface';
import { CitationButton } from '../../components/ai/CitationButton';
import { DataCostTab } from '../../components/settings/DataCostTab';
import SeedSources from '../../pages/Admin/SeedSources';
import AuditViewer from '../../pages/Admin/AuditViewer';
import MedicationList from '../../pages/Medications/MedicationList';
import MedicationDetail from '../../pages/Medications/MedicationDetail';
import AllergyList from '../../pages/Allergies/AllergyList';
import AllergyDetail from '../../pages/Allergies/AllergyDetail';
import { VaccinationList } from '../../pages/Vaccinations/VaccinationList';
import { ClinicalEventList } from '../../pages/Events/ClinicalEventList';
import ClinicalEventDetail from '../../pages/Events/ClinicalEventDetail';
import { getExamination, getExaminationDocuments } from '../../services/examinationService';
import { updateDocument } from '../../services/documentService';
import { offlineService } from '../../services/offlineService';
import NotificationManagement from '../../pages/Notifications/NotificationManagement';

const SRC_ROOT = join(dirname(fileURLToPath(import.meta.url)), '../..');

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
  const results = await axe(container, {
    ...options,
    rules: {
      ...(options?.rules ?? {}),
      'heading-order': { enabled: true },
    },
  });
  expect(results.violations).toEqual([]);
}

/** Custom heading-outline detector: exactly one h1 and no skipped levels. */
function headingOutlineIssues(root: ParentNode): string[] {
  const headings = Array.from(root.querySelectorAll('h1,h2,h3,h4,h5,h6'));
  const issues: string[] = [];
  const h1s = headings.filter((h) => h.tagName === 'H1');
  if (h1s.length === 0) issues.push('missing h1');
  if (h1s.length > 1) issues.push(`multiple h1 (${h1s.length})`);
  let previous = 0;
  for (const heading of headings) {
    const level = Number(heading.tagName.slice(1));
    if (previous > 0 && level > previous + 1) {
      issues.push(
        `skipped heading level h${previous}->h${level}: ${heading.textContent?.trim().slice(0, 40)}`,
      );
    }
    previous = level;
  }
  return issues;
}

function parseOpeningTagAt(
  source: string,
  start: number,
): { text: string; name: string } | null {
  if (source[start] !== '<') return null;
  const nameMatch = /^<([A-Za-z][\w.]*)/.exec(source.slice(start));
  if (!nameMatch) return null;
  const afterName = source[start + 1 + nameMatch[1].length];
  if (!afterName || !/[\s/>]/.test(afterName)) return null;
  let brace = 0;
  let quote: string | null = null;
  let j = start + 1;
  for (; j < source.length; j++) {
    const ch = source[j];
    if (quote) {
      if (ch === '\\') {
        j++;
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === '`') {
      quote = ch;
      continue;
    }
    if (ch === '{') brace++;
    else if (ch === '}') brace = Math.max(0, brace - 1);
    else if (ch === '>' && brace === 0) break;
  }
  return {
    text: source.slice(start, Math.min(j + 1, source.length)),
    name: nameMatch[1],
  };
}

function findJsxTags(source: string): Array<{ text: string; name: string }> {
  const tags: Array<{ text: string; name: string }> = [];
  const startRe = /<([A-Za-z][\w.]*)\b/g;
  let match: RegExpExecArray | null;
  while ((match = startRe.exec(source))) {
    const tag = parseOpeningTagAt(source, match.index);
    if (tag) tags.push(tag);
  }
  return tags;
}

function classNameOfTag(tag: string): string {
  const match =
    /className\s*=\s*(?:"([^"]*)"|'([^']*)'|\{\s*`([^`]*)`\s*\}|\{\s*"([^"]*)"\s*\})/.exec(
      tag,
    );
  return match ? (match[1] ?? match[2] ?? match[3] ?? match[4] ?? '') : '';
}

/**
 * Source scanner: every overflow-auto/x-auto/y-auto JSX wrapper must be a
 * library ScrollRegion (or data-as=scroll-region) or carry
 * role="region" + tabIndex={0} + a static non-empty aria-label.
 */
function overflowScannerReport(source: string): { violations: string[]; accepted: number } {
  const violations: string[] = [];
  let accepted = 0;
  for (const tag of findJsxTags(source)) {
    const classes = classNameOfTag(tag.text);
    const hasOverflowAuto = /(?:^|\s)overflow-(?:x-auto|y-auto|auto)(?:\s|$)/.test(classes);
    const isScrollRegion = tag.name === 'ScrollRegion';
    if (!isScrollRegion && !hasOverflowAuto) continue;
    const acceptedSemantics =
      isScrollRegion ||
      tag.text.includes('data-as="scroll-region"') ||
      (/role\s*=\s*["']region["']/.test(tag.text) &&
        /tabIndex\s*=\s*\{\s*0\s*\}/.test(tag.text) &&
        /aria-label\s*=\s*(?:"[^"]+"|'[^']+'|\{\s*t\(\s*['"][^'"]+['"]\s*\)\s*\})/.test(
          tag.text,
        ));
    if (acceptedSemantics) {
      accepted++;
    } else {
      violations.push(`bare overflow wrapper: ${tag.text.replace(/\s+/g, ' ').slice(0, 140)}`);
    }
  }
  return { violations, accepted };
}

function citationTriggerViolations(el: Element | null): string[] {
  if (!el) return ['missing trigger'];
  const issues: string[] = [];
  if (el.tagName !== 'BUTTON') issues.push('trigger must be a native button');
  if (el.getAttribute('aria-haspopup') !== 'dialog') issues.push('missing aria-haspopup="dialog"');
  const expanded = el.getAttribute('aria-expanded');
  if (expanded === null) issues.push('missing aria-expanded');
  if (expanded === 'true' && !el.getAttribute('aria-controls')) {
    issues.push('missing aria-controls while expanded');
  }
  if (expanded === 'false' && el.getAttribute('aria-controls')) {
    issues.push('aria-controls must not reference an unmounted dialog while closed');
  }
  return issues;
}

function focusFetchViolations(callsOnFocus: number): string[] {
  return callsOnFocus === 0 ? [] : ['fetched citation data on focus-only'];
}

const ENUMERATED_W2_SCROLLER_FILES = [
  'components/biomarkers/BiomarkerList.tsx',
  'components/biomarkers/tabs/BiomarkerHistoryTab.tsx',
  'pages/Examinations/ExaminationDetail.tsx',
  'pages/Documents/DocumentDetail.tsx',
  'components/settings/DataCostTab.tsx',
  'pages/Admin/SeedSources.tsx',
  'pages/Admin/AuditViewer.tsx',
  'pages/Medications/MedicationDetail.tsx',
  'pages/Allergies/AllergyDetail.tsx',
  'components/catalog/CatalogBrowser.tsx',
  'pages/Catalogs/CatalogWorkspace.tsx',
  'components/ai/CitationButton.tsx',
  'components/layout/AIChatInterface.tsx',
  'pages/Events/ClinicalEventList.tsx',
  'pages/Doctors/DoctorDetail.tsx',
];

function LocationProbe() {
  const location = useLocation();
  return <span data-testid="location-probe">{location.pathname + location.search}</span>;
}

beforeEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  await i18n.changeLanguage('en');
  fx.medications = [];
  fx.allergyRecords = [];
  fx.immunizations = [];
  fx.events = [];
  fx.eventDetail = null;
  fx.notificationInbox = [];
  fx.observation = null;
  fx.document = null;
  fx.examination = null;
  fx.catalogTypes = [];
  fx.catalogItems = [];
  fx.costRows = [];
  fx.priceOverrides = [];
  fx.auditEvents = [];
  fx.seedSources = [];
  fx.biomarker = null;
  useAuthStore.setState({
    user: {
      id: 'u1',
      role: 'SYSTEM_ADMIN',
      email: 'admin@clinic.test',
      tenant_id: 't1',
      settings: {},
    },
    isAuthenticated: true,
    logout: vi.fn(async () => undefined),
  } as never);
  useAccessStore.setState({
    permissions: new Set([
      'patient:read',
      'patient:grant',
      'settings:read',
      'settings:write',
      'audit:read',
      'seed_source:read',
      'seed_source:manage',
      'seed_source:approve',
      'catalog:read',
      'catalog:create',
      'catalog:update',
      'catalog:delete',
    ]),
    roles: ['SYSTEM_ADMIN'],
    tenant: { id: 't1', name: 'Clinic' },
    patientGrants: [],
    pendingGrants: [],
    isHydrated: true,
    hasError: false,
  } as never);
  usePatientStore.setState({
    currentPatient: fx.patients[0],
    patients: fx.patients,
  } as never);
  useSettingsStore.setState({
    language: 'en',
    theme: 'light',
    showReferenceRanges: true,
  } as never);
  useUIStore.setState({
    pageHeaderConfig: null,
    pageSearchTerm: '',
    sidebarOpen: false,
    sidebarCollapsed: false,
    isSearchLauncherOpen: false,
    currentExaminationId: null,
    currentBiomarkerId: null,
    currentMedicationId: null,
  } as never);
  window.matchMedia = vi.fn((query: string) => ({
    matches: false,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    onchange: null,
    dispatchEvent: vi.fn(),
  })) as never;
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('W2 headings and landmarks', () => {
  it('PageHeader implements the responsive/focused single-h1 visibility matrix and heading={false} suppresses it', () => {
    // Phone <sm and focused shells render the h1 visibly; desktop non-focused
    // keeps it accessible (sr-only) because the Header shows the page title.
    renderWithProviders(<PageHeader title="Dashboard" />, '/dashboard');
    const h1s = screen.getAllByRole('heading', { level: 1 });
    expect(h1s).toHaveLength(1);
    expect(h1s[0]).toHaveTextContent('Dashboard');
    expect(h1s[0].className).toContain('sm:sr-only');
    expect(h1s[0].classList.contains('sr-only')).toBe(false);
    expect(h1s[0].closest('[data-page-header-visibility]')?.getAttribute('data-page-header-visibility')).toBe('responsive');
    cleanup();

    const focused = renderWithProviders(<PageHeader title="General" />, '/settings/general');
    const focusedH1 = focused.container.querySelector('h1');
    expect(focusedH1).not.toBeNull();
    expect(focusedH1).toHaveTextContent('General');
    expect(focusedH1!.className).not.toContain('sr-only');
    expect(focusedH1!.closest('[data-page-header-visibility]')?.getAttribute('data-page-header-visibility')).toBe('focused');
    cleanup();

    renderWithProviders(
      <>
        <PageHeader title="Dashboard" heading={false} />
        <h1>Owned by page</h1>
      </>,
      '/dashboard',
    );
    const headings = screen.getAllByRole('heading', { level: 1 });
    expect(headings).toHaveLength(1);
    expect(headings[0]).toHaveTextContent('Owned by page');
  });

  it('Header and Sidebar contain no h1 while preserving title/brand text', async () => {
    const header = renderWithProviders(<Header focused />);
    await waitFor(() => expect(header.container.querySelector('header')).not.toBeNull());
    expect(header.container.querySelector('header h1')).toBeNull();
    expect(header.container.querySelector('header')?.textContent).toContain('Health Assistant');
    cleanup();

    const { container } = renderWithProviders(<Header />);
    await waitFor(() => expect(container.querySelector('header')).not.toBeNull());
    expect(container.querySelector('header h1')).toBeNull();

    const sidebar = renderWithProviders(<Sidebar />);
    expect(sidebar.container.querySelector('#app-sidebar-nav h1')).toBeNull();
    expect(sidebar.container.textContent).toContain('Health Assistant');
  });

  it('DoctorDetail hero is h2 with a single h1 and valid heading order', async () => {
    const { getDoctor } = await import('../../services/doctorService');
    vi.mocked(getDoctor).mockResolvedValueOnce(fx.doctor as any);
    renderWithProviders(
      <Routes>
        <Route path="/doctors/:doctorId" element={<DoctorDetail />} />
      </Routes>,
      '/doctors/doctor-1',
    );

    await screen.findByRole('button', { name: en.doctors.delete_doctor_title });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(screen.getByRole('heading', { level: 2, name: /House/ })).toBeInTheDocument();
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
  });

  it('AboutPage delegates the sole h1 to AboutPanel via heading={false}', async () => {
    renderWithProviders(<AboutPage />);
    await waitFor(() => {
      expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    });
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
  });

  it('SetupLayout right pane is a section and exposes no nested main', () => {
    const { container } = renderWithProviders(
      <SetupLayout
        title="Patient setup"
        completion={0.5}
        steps={[{ id: 's1', label: 'Profile', status: 'active' } as any]}
        activeStepId="s1"
        onSelectStep={vi.fn()}
      >
        <p>Step body</p>
      </SetupLayout>,
    );
    expect(container.querySelectorAll('main')).toHaveLength(1);
    expect(container.querySelector('main main')).toBeNull();
    const section = container.querySelector('section');
    expect(section).not.toBeNull();
    expect(section?.textContent).toContain('Step body');
    expect(container.querySelectorAll('h1')).toHaveLength(1);
  });

  it('Dashboard, settings, CatalogWorkspace and persona pages each expose exactly one h1 with a valid outline', async () => {
    renderWithProviders(<Dashboard />);
    await waitFor(() => {
      expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
      expect(headingOutlineIssues(document.body)).toEqual([]);
    });
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(en.dashboard.title);
    cleanup();

    renderWithProviders(<DataCost scope="tenant" />);
    expect(
      await screen.findByRole('heading', { level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(headingOutlineIssues(document.body)).toEqual([]);
    cleanup();

    renderWithProviders(
      <Routes>
        <Route path="/settings/personas" element={<PersonaListPage scope="user" />} />
      </Routes>,
      '/settings/personas',
    );
    expect(await screen.findByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(headingOutlineIssues(document.body)).toEqual([]);
    cleanup();
  });

  it('treatment/event/notification pages normalize heading levels (empty and populated)', async () => {
    renderWithProviders(<MedicationList />);
    expect(await screen.findByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: en.medications.no_medications_found })).toBeInTheDocument();
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
    cleanup();

    fx.allergyRecords = [];
    renderWithProviders(<AllergyList />);
    await screen.findByRole('heading', { name: en.allergies.no_allergies_found });
    expect(screen.queryByRole('heading', { level: 4 })).not.toBeInTheDocument();
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
    cleanup();

    fx.immunizations = [];
    renderWithProviders(<VaccinationList />);
    expect(await screen.findByRole('heading', { name: en.vaccinations.no_records_found })).toBeInTheDocument();
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
    cleanup();

    fx.events = [];
    renderWithProviders(
      <Routes>
        <Route path="/events" element={<ClinicalEventList />} />
      </Routes>,
      '/events',
    );
    await waitFor(() => expect(document.querySelector('h1')).not.toBeNull());
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
    cleanup();

    fx.eventDetail = {
      id: 'e1',
      patient_id: 'patient-1',
      title: 'Migraine',
      status: 'ACTIVE',
      type_details: { name: 'Neurology', slug: 'migraine', color: '#6366f1', category_concept_id: 'c1' },
      onset_date: '2026-01-01T00:00:00Z',
      event_metadata: {},
      occurrences: [],
      examinations: [],
      observations: [],
      coding_system: 'SNOMED',
      code: '1234',
    };
    renderWithProviders(
      <Routes>
        <Route path="/events/:eventId" element={<ClinicalEventDetail />} />
      </Routes>,
      '/events/e1',
    );
    await screen.findByRole('heading', { name: en.events.clinical_overview });
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
    cleanup();

    renderWithProviders(
      <Routes>
        <Route path="/notifications/:tab" element={<NotificationManagement />} />
      </Routes>,
      '/notifications/triggers',
    );
    await waitFor(() => expect(document.querySelector('h1')).not.toBeNull());
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
    cleanup();
  });

  it('medication/allergy detail pages normalize top-level and nested headings', async () => {
    renderWithProviders(
      <Routes>
        <Route path="/medications/details/:medicationId" element={<MedicationDetail />} />
        <Route path="/allergies/details/:allergyId" element={<AllergyDetail />} />
      </Routes>,
      '/medications/details/med-1',
    );
    await screen.findByRole('heading', { level: 1 });
    expect(headingOutlineIssues(document.body)).toEqual([]);
    cleanup();

    renderWithProviders(
      <Routes>
        <Route path="/allergies/details/:allergyId" element={<AllergyDetail />} />
      </Routes>,
      '/allergies/details/alg-1',
    );
    await screen.findByRole('heading', { level: 1 });
    expect(headingOutlineIssues(document.body)).toEqual([]);
  });

  it('heading-outline detector fails negative fixtures (two h1 / h1→h3 skip)', () => {
    const twoH1 = document.createElement('div');
    twoH1.innerHTML = '<h1>One</h1><h2>Section</h2><h1>Two</h1>';
    expect(headingOutlineIssues(twoH1)).toContain('multiple h1 (2)');

    const skipped = document.createElement('div');
    skipped.innerHTML = '<h1>Title</h1><h3>Jump</h3><h2>Section</h2><h4>Deep</h4>';
    const issues = headingOutlineIssues(skipped);
    expect(issues.some((issue) => issue.includes('h1->h3'))).toBe(true);
    expect(issues.some((issue) => issue.includes('h2->h4'))).toBe(true);
  });

  it('persona pages keep SettingsPageHeader as their sole heading owner', () => {
    for (const file of [
      'components/settings/personas/PersonaListPage.tsx',
      'components/settings/personas/PersonaEditorPage.tsx',
    ]) {
      const source = readFileSync(join(SRC_ROOT, file), 'utf8');
      expect(source).toContain('SettingsPageHeader');
      expect(source).not.toMatch(/\bPageHeader\b/);
    }
  });
});

describe('W2 tabs, listbox and CatalogBrowser row semantics', () => {
  it('PatientDetail exposes tablist/tab/tabpanel with roving keyboard routing', async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <Routes>
        <Route path="/patients/:patientId" element={<PatientDetail />} />
        <Route path="/patients/:patientId/:activeTab" element={<PatientDetail />} />
        <Route path="*" element={<LocationProbe />} />
      </Routes>,
      '/patients/patient-1',
    );

    const overview = await screen.findByRole('tab', { name: 'Overview' });
    const access = screen.getByRole('tab', { name: 'Access' });
    expect(overview).toHaveAttribute('aria-selected', 'true');
    expect(overview).toHaveAttribute('tabindex', '0');
    expect(access).toHaveAttribute('tabindex', '-1');
    const panel = screen.getByRole('tabpanel');
    expect(panel).toHaveAttribute('aria-labelledby', overview.id);
    expect(within(panel).getByTestId('allergy-summary')).toBeInTheDocument();

    overview.focus();
    await user.keyboard('{ArrowRight}');
    await waitFor(() => expect(access).toHaveAttribute('aria-selected', 'true'));
    expect(access).toHaveFocus();
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', access.id);
    expect(screen.getByTestId('patient-access-panel')).toBeInTheDocument();

    await user.keyboard('{ArrowLeft}');
    await waitFor(() => expect(overview).toHaveAttribute('aria-selected', 'true'));
    expect(overview).toHaveFocus();

    overview.focus();
    await user.keyboard('{End}');
    await waitFor(() => expect(access).toHaveAttribute('aria-selected', 'true'));
    expect(access).toHaveFocus();
    await user.keyboard('{Home}');
    await waitFor(() => expect(overview).toHaveAttribute('aria-selected', 'true'));
    expect(overview).toHaveFocus();

    // Enter/Space explicitly activate the focused tab via native button semantics.
    access.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(access).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', access.id);
    expect(screen.getByTestId('patient-access-panel')).toBeInTheDocument();
    overview.focus();
    await user.keyboard(' ');
    await waitFor(() => expect(overview).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', overview.id);
    expect(within(screen.getByRole('tabpanel')).getByTestId('allergy-summary')).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('ExaminationDetail main tabs expose valid roles, ids and preserve ?highlight', async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <Routes>
        <Route
          path="/examinations/:examinationId/:activeTab?"
          element={
            <>
              <ExaminationDetail />
              <LocationProbe />
            </>
          }
        />
      </Routes>,
      '/examinations/exam-1/overview?highlight=obs-9',
    );

    const overview = await screen.findByRole('tab', { name: en.examination_detail.tabs.overview });
    const tablist = screen.getByRole('tablist', { name: en.a11y.exam_tabs });
    expect(tablist).toContainElement(overview);
    expect(overview).toHaveAttribute('aria-selected', 'true');
    expect(overview).toHaveAttribute('aria-controls', 'examination-tabpanel');
    const panel = screen.getByRole('tabpanel');
    expect(panel).toHaveAttribute('id', 'examination-tabpanel');
    expect(panel).toHaveAttribute('aria-labelledby', overview.id);

    overview.focus();
    await user.keyboard('{ArrowRight}');
    const biomarkers = await screen.findByRole('tab', { name: en.examination_detail.tabs.biomarkers });
    expect(biomarkers).toHaveAttribute('aria-selected', 'true');
    expect(biomarkers).toHaveFocus();
    expect(biomarkers).toHaveAttribute('tabindex', '0');
    expect(overview).toHaveAttribute('tabindex', '-1');
    await waitFor(() =>
      expect(screen.getByTestId('location-probe')).toHaveTextContent(
        '/examinations/exam-1/biomarkers?highlight=obs-9',
      ),
    );
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', biomarkers.id);

    await user.keyboard('{End}');
    const repository = screen.getByRole('tab', { name: en.examination_detail.tabs.repository });
    expect(repository).toHaveFocus();
    expect(repository).toHaveAttribute('aria-selected', 'true');

    await user.keyboard('{Home}');
    const overviewAgain = screen.getByRole('tab', { name: en.examination_detail.tabs.overview });
    expect(overviewAgain).toHaveFocus();
    expect(overviewAgain).toHaveAttribute('aria-selected', 'true');
    await waitFor(() =>
      expect(screen.getByTestId('location-probe')).toHaveTextContent(
        '/examinations/exam-1/overview?highlight=obs-9',
      ),
    );

    // Native Enter/Space activation on non-selected tabs preserves query/highlight.
    const biomarkersAgain = screen.getByRole('tab', { name: en.examination_detail.tabs.biomarkers });
    biomarkersAgain.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(biomarkersAgain).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', biomarkersAgain.id);
    expect(screen.getByTestId('location-probe')).toHaveTextContent(
      '/examinations/exam-1/biomarkers?highlight=obs-9',
    );
    overviewAgain.focus();
    await user.keyboard(' ');
    await waitFor(() => expect(overviewAgain).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', overviewAgain.id);
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();
  });

  it('W4 changed ExaminationDetail controls render >=24px target classes and keep handlers (rendered DOM)', async () => {
    const user = userEvent.setup();
    vi.mocked(getExamination).mockResolvedValueOnce({
      id: 'exam-1',
      category: 'Blood Panel',
      examination_date: '2026-01-02T00:00:00Z',
      patient_id: 'patient-1',
      doctors: [],
      organization: { id: 'org-1', name: 'Clinic One' },
      documents: [],
      diagnoses: [],
      medications: [],
      extraction_status: 'completed',
    } as never);
    vi.mocked(offlineService.getDraft)
      .mockResolvedValueOnce({ data: 'notes draft' } as never)
      .mockResolvedValueOnce({ data: 'patient notes draft' } as never);
    renderWithProviders(
      <Routes>
        <Route path="/examinations/:examinationId/:activeTab?" element={<ExaminationDetail />} />
      </Routes>,
      '/examinations/exam-1/overview',
    );

    const orgLink = await screen.findByRole('link', { name: 'Clinic One' });
    expect(orgLink.className).toContain('px-3 py-1.5');

    const restoreButtons = await screen.findAllByRole('button', {
      name: en.examination_detail.overview.restore_draft,
    });
    expect(restoreButtons).toHaveLength(2);
    for (const button of restoreButtons) {
      expect(button.className).toContain('py-1.5');
    }
    vi.mocked(offlineService.getDraft).mockClear();
    await user.click(restoreButtons[0]!);
    await waitFor(() => expect(offlineService.getDraft).toHaveBeenCalledTimes(1));

    const fullReport = screen.getByRole('button', {
      name: new RegExp(en.examination_detail.widgets.full_report, 'i'),
    });
    expect(fullReport.className).toContain('min-h-6');
    await user.click(fullReport);
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: en.examination_detail.tabs.biomarkers })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    );
  });

  it('W4 ExaminationDetail repository controls render >=24px target classes and keep handlers (rendered DOM)', async () => {
    const user = userEvent.setup();
    vi.mocked(getExaminationDocuments).mockResolvedValueOnce([
      {
        id: 'doc-1',
        filename: 'report.pdf',
        status: 'failed',
        include_in_extraction: true,
        error_message: 'e'.repeat(60),
        entities: {},
      },
    ] as never);
    const { container } = renderWithProviders(
      <Routes>
        <Route path="/examinations/:examinationId/:activeTab?" element={<ExaminationDetail />} />
      </Routes>,
      '/examinations/exam-1/documents',
    );

    const table = await waitFor(() => {
      const found = container.querySelector('[data-as="data-table-table"]') as HTMLElement | null;
      expect(found, 'DataTable desktop table must render').not.toBeNull();
      return found!;
    });
    const scope = within(table);
    const errorSpan = await scope.findByText('e'.repeat(60));
    expect(errorSpan.className).toContain('min-h-6');

    const showMore = await scope.findByRole('button', { name: en.common.show_more });
    expect(showMore.className).toContain('min-h-6');
    await user.click(showMore);
    const showLess = await scope.findByRole('button', { name: en.common.show_less });
    expect(showLess.className).toContain('min-h-6');
    await user.click(showLess);
    await scope.findByRole('button', { name: en.common.show_more });

    const aiToggle = await scope.findByRole('button', {
      name: en.examination_detail.repository.ai_extract,
      pressed: true,
    });
    expect(aiToggle.className).toContain('py-1.5');
    vi.mocked(updateDocument).mockClear();
    vi.mocked(getExaminationDocuments).mockResolvedValueOnce([
      {
        id: 'doc-1',
        filename: 'report.pdf',
        status: 'failed',
        include_in_extraction: false,
        error_message: 'e'.repeat(60),
        entities: {},
      },
    ] as never);
    await user.click(aiToggle);
    await waitFor(() => expect(updateDocument).toHaveBeenCalledTimes(1));

    expect(screen.getByRole('tablist', { name: en.a11y.exam_tabs })).toBeInTheDocument();
    expect(container.querySelector('[role="region"]')).not.toBeNull();
  });

  it('BiomarkerDetail tabs rove with arrows and keep TabInfoButton outside the tablist', async () => {
    const user = userEvent.setup();
    fx.biomarker = {
      id: 'bio-1',
      slug: 'glucose',
      name: 'Glucose',
      coding_system: 'loinc',
      code: '2339-0',
      aliases: [],
      available_reports: [],
      preferred_unit_symbol: 'mg/dL',
      reference_range_min: 70,
      reference_range_max: 99,
      value_type: 'quantity',
    };
    renderWithProviders(
      <Routes>
        <Route path="/biomarkers/details/:biomarkerId/:activeTab" element={<BiomarkerDetail />} />
      </Routes>,
      '/biomarkers/details/bio-1/trend',
    );

    const trend = await screen.findByRole('tab', { name: 'Trend' });
    const tablist = screen.getByRole('tablist', { name: en.a11y.biomarker_tabs });
    expect(trend).toHaveAttribute('tabindex', '0');
    expect(trend).toHaveAttribute('aria-controls', 'biomarker-tabpanel');
    const panel = screen.getByRole('tabpanel');
    expect(panel).toHaveAttribute('aria-labelledby', trend.id);
    expect(screen.getByTestId('biomarker-trend-tab')).toBeInTheDocument();

    trend.focus();
    await user.keyboard('{ArrowRight}');
    const info = await screen.findByRole('tab', { name: en.biomarkers.tab_clinical });
    expect(info).toHaveAttribute('aria-selected', 'true');
    expect(info).toHaveFocus();
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', info.id);
    expect(screen.getByTestId('biomarker-info-tab')).toBeInTheDocument();

    await user.keyboard('{End}');
    const technical = screen.getByRole('tab', { name: en.biomarkers.tab_technical });
    expect(technical).toHaveFocus();
    expect(technical).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', technical.id);
    await user.keyboard('{Home}');
    const trendAgain = screen.getByRole('tab', { name: 'Trend' });
    expect(trendAgain).toHaveFocus();
    expect(trendAgain).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', trendAgain.id);

    info.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(info).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByTestId('biomarker-info-tab')).toBeInTheDocument();
    const history = screen.getByRole('tab', { name: en.biomarkers.tab_history });
    history.focus();
    await user.keyboard(' ');
    await waitFor(() => expect(history).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', history.id);
    expect(screen.getByTestId('biomarker-history-tab')).toBeInTheDocument();

    const infoButton = screen.getByRole('button', { name: /^About / });
    expect(infoButton).toBeInTheDocument();
    expect(tablist.contains(infoButton)).toBe(false);
  });

  it('CatalogWorkspace preview tabs expose valid semantics, unique ids and r/Escape shortcuts', async () => {
    const user = userEvent.setup();
    fx.catalogTypes = [
      {
        type: 'medication',
        ui: { label_key: 'x', icon: 'Pill', color: 'blue', admin_route: '/x' },
        has_concept_link: true,
        edge_endpoint_type: 'medication',
        search_columns: [],
        write: { create_fields: ['name'], update_fields: ['name'], supports_promote: false },
      },
    ];
    fx.catalogItems = [
      {
        id: 'med-1',
        name: 'Metformin',
        slug: 'metformin',
        scope: 'system',
        created_by: null,
        description: 'First line',
        updated_at: '2026-01-01T00:00:00Z',
        relation_count: 0,
        class_concept_name: 'Biguanide',
        class_concept_slug: 'biguanide',
      },
    ];
    renderWithProviders(<CatalogWorkspace />, '/?type=medication&item=med-1');

    const infoTab = await screen.findByRole('tab', { name: en.catalogs.tab_info });
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    expect(headingOutlineIssues(document.body)).toEqual([]);
    const relationsTab = screen.getByRole('tab', { name: en.catalogs.tab_relations });
    const tablist = screen.getByRole('tablist', { name: en.a11y.catalog_tabs });
    expect(tablist).toContainElement(infoTab);
    expect(infoTab).toHaveAttribute('aria-selected', 'true');
    expect(infoTab).toHaveAttribute('aria-controls', infoTab.getAttribute('aria-controls')!);
    const panelId = infoTab.getAttribute('aria-controls')!;
    const panel = document.getElementById(panelId);
    expect(panel).not.toBeNull();
    expect(panel).toHaveAttribute('role', 'tabpanel');
    expect(panel).toHaveAttribute('aria-labelledby', infoTab.id);
    expect(document.querySelectorAll(`#${CSS.escape(infoTab.id)}`)).toHaveLength(1);

    infoTab.focus();
    await user.keyboard('{ArrowRight}');
    await waitFor(() => expect(relationsTab).toHaveAttribute('aria-selected', 'true'));
    expect(relationsTab).toHaveFocus();
    expect(relationsTab).toHaveAttribute('aria-controls', panelId);
    expect(document.getElementById(panelId)).toHaveAttribute('aria-labelledby', relationsTab.id);
    expect(document.querySelectorAll('[role="tabpanel"]')).toHaveLength(1);

    await user.keyboard('{ArrowLeft}');
    const infoAgain = screen.getByRole('tab', { name: en.catalogs.tab_info });
    await waitFor(() => expect(infoAgain).toHaveAttribute('aria-selected', 'true'));
    fireEvent.keyDown(window, { key: 'r' });
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: en.catalogs.tab_relations })).toHaveAttribute(
        'aria-selected',
        'true',
      ),
    );
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() =>
      expect(screen.getByText(en.catalogs.preview_none)).toBeInTheDocument(),
    );
  });

  it('CatalogWorkspace mobile popup preview tabs keep unique ids and keyboard semantics', async () => {
    const user = userEvent.setup();
    const originalWidth = window.innerWidth;
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 });
    fx.catalogTypes = [
      {
        type: 'medication',
        ui: { label_key: 'x', icon: 'Pill', color: 'blue', admin_route: '/x' },
        has_concept_link: true,
        edge_endpoint_type: 'medication',
        search_columns: [],
        write: { create_fields: ['name'], update_fields: ['name'], supports_promote: false },
      },
    ];
    fx.catalogItems = [
      {
        id: 'med-1',
        name: 'Metformin',
        slug: 'metformin',
        scope: 'system',
        created_by: null,
        description: 'First line',
        updated_at: '2026-01-01T00:00:00Z',
        relation_count: 0,
      },
    ];
    try {
      renderWithProviders(<CatalogWorkspace />, '/?type=medication&item=med-1');
      const tablist = await screen.findByRole('tablist', { name: en.a11y.catalog_tabs });
      const tabs = within(tablist).getAllByRole('tab');
      expect(tabs).toHaveLength(2);
      expect(new Set(tabs.map((tab) => tab.id)).size).toBe(2);
      const panel = screen.getByRole('tabpanel');
      expect(tabs[0]).toHaveAttribute('aria-controls', panel.id);
      const infoTab = within(tablist).getByRole('tab', { name: en.catalogs.tab_info });
      const relationsTab = within(tablist).getByRole('tab', { name: en.catalogs.tab_relations });
      expect(infoTab).toHaveAttribute('aria-selected', 'true');
      expect(panel).toHaveAttribute('aria-labelledby', infoTab.id);

      infoTab.focus();
      await user.keyboard('{ArrowRight}');
      await waitFor(() => expect(relationsTab).toHaveAttribute('aria-selected', 'true'));
      expect(relationsTab).toHaveFocus();
      expect(document.getElementById(panel.id)).toHaveAttribute('aria-labelledby', relationsTab.id);

      await user.keyboard('{Home}');
      await waitFor(() => expect(infoTab).toHaveAttribute('aria-selected', 'true'));
      expect(infoTab).toHaveFocus();
      await user.keyboard('{End}');
      await waitFor(() => expect(relationsTab).toHaveAttribute('aria-selected', 'true'));
      expect(relationsTab).toHaveFocus();

      infoTab.focus();
      await user.keyboard('{Enter}');
      await waitFor(() => expect(infoTab).toHaveAttribute('aria-selected', 'true'));
      expect(document.getElementById(panel.id)).toHaveAttribute('aria-labelledby', infoTab.id);
      relationsTab.focus();
      await user.keyboard(' ');
      await waitFor(() => expect(relationsTab).toHaveAttribute('aria-selected', 'true'));
      expect(document.getElementById(panel.id)).toHaveAttribute('aria-labelledby', relationsTab.id);
      await expectNoAxeViolations();
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth });
    }
  });

  it('AIChat page labels its tabpanel for the active SegmentedTab', async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <Routes>
        <Route path="/ai-assistant" element={<AIChatPage />} />
      </Routes>,
      '/ai-assistant',
    );

    await screen.findByRole('tablist', { name: en.ai_chat.tabs.label });
    const panel = screen.getByRole('tabpanel', { name: en.ai_chat.tabs.chat });
    expect(panel).toHaveAttribute('id', 'ai-chat-tabpanel');

    await user.click(screen.getByRole('tab', { name: en.ai_chat.tabs.insights }));
    await waitFor(() =>
      expect(screen.getByRole('tabpanel', { name: en.ai_chat.tabs.insights })).toBeInTheDocument(),
    );
    await expectNoAxeViolations();
  });

  it('AIChatInterface header tabs use tablist/tab/tabpanel with roving keyboard', async () => {
    const user = userEvent.setup();
    renderWithProviders(<AIChatInterface isFullScreen hideHeader={false} />);

    const chat = await screen.findByRole('tab', { name: en.ai_chat.tabs.chat });
    const insights = screen.getByRole('tab', { name: en.ai_chat.tabs.insights });
    expect(screen.getByRole('tablist', { name: en.ai_chat.tabs.label })).toBeInTheDocument();
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(chat).toHaveAttribute('aria-controls', chat.getAttribute('aria-controls')!);
    const panel = screen.getByRole('tabpanel', { name: en.ai_chat.tabs.chat });
    expect(chat).toHaveAttribute('aria-controls', panel.id);

    chat.focus();
    await user.keyboard('{ArrowRight}');
    await waitFor(() => expect(insights).toHaveAttribute('aria-selected', 'true'));
    expect(insights).toHaveFocus();
    expect(screen.getByRole('tabpanel', { name: en.ai_chat.tabs.insights })).toBeInTheDocument();

    await user.keyboard('{End}');
    const actions = screen.getByRole('tab', { name: en.ai_chat.tabs.actions });
    expect(actions).toHaveFocus();
    expect(actions).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel', { name: en.ai_chat.tabs.actions })).toBeInTheDocument();

    await user.keyboard('{Home}');
    expect(chat).toHaveFocus();
    expect(chat).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel', { name: en.ai_chat.tabs.chat })).toBeInTheDocument();
    insights.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(insights).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel', { name: en.ai_chat.tabs.insights })).toBeInTheDocument();
    actions.focus();
    await user.keyboard(' ');
    await waitFor(() => expect(actions).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getByRole('tabpanel', { name: en.ai_chat.tabs.actions })).toBeInTheDocument();
    await expectNoAxeViolations();
  });

  it('AIChatInterface mobile header row uses tab semantics with roving keyboard', async () => {
    const user = userEvent.setup();
    window.matchMedia = vi.fn((query: string) => ({
      matches: query.includes('639'),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      onchange: null,
      dispatchEvent: vi.fn(),
    })) as never;
    renderWithProviders(<AIChatInterface isFullScreen hideHeader={false} />);

    const chatTabs = await screen.findAllByRole('tab', { name: en.ai_chat.tabs.chat });
    const mobileChat = chatTabs.find((tab) => tab.id.includes('-mobile-'));
    const mobileInsights = screen
      .getAllByRole('tab', { name: en.ai_chat.tabs.insights })
      .find((tab) => tab.id.includes('-mobile-'));
    expect(mobileChat).toBeDefined();
    expect(mobileInsights).toBeDefined();
    const mobileTablist = mobileChat!.closest('[role="tablist"]') as HTMLElement;
    expect(mobileTablist).not.toBeNull();
    expect(mobileChat).toHaveAttribute('aria-selected', 'true');
    expect(mobileInsights).toHaveAttribute('tabindex', '-1');

    mobileChat!.focus();
    await user.keyboard('{ArrowRight}');
    await waitFor(() => expect(mobileInsights).toHaveAttribute('aria-selected', 'true'));
    expect(mobileInsights).toHaveFocus();
    expect(screen.getAllByRole('tabpanel', { name: en.ai_chat.tabs.insights })).toHaveLength(1);

    const mobileTab = (name: string) =>
      screen
        .getAllByRole('tab', { name })
        .find((tab) => tab.id.includes('-mobile-'))!;
    await user.keyboard('{End}');
    const mobileActions = mobileTab(en.ai_chat.tabs.actions);
    expect(mobileActions).toHaveFocus();
    expect(mobileActions).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{Home}');
    expect(mobileTab(en.ai_chat.tabs.chat)).toHaveFocus();
    expect(mobileTab(en.ai_chat.tabs.chat)).toHaveAttribute('aria-selected', 'true');

    mobileTab(en.ai_chat.tabs.insights).focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(mobileTab(en.ai_chat.tabs.insights)).toHaveAttribute('aria-selected', 'true'));
    mobileTab(en.ai_chat.tabs.actions).focus();
    await user.keyboard(' ');
    await waitFor(() => expect(mobileTab(en.ai_chat.tabs.actions)).toHaveAttribute('aria-selected', 'true'));
    expect(screen.getAllByRole('tabpanel', { name: en.ai_chat.tabs.actions })).toHaveLength(1);
    await expectNoAxeViolations();
  });

  it('CatalogBrowser list/card rows are real buttons with sibling controls and scoped keys', async () => {
    const items = [
      {
        id: 'i1',
        name: 'Alpha',
        slug: 'alpha',
        scope: 'system',
        created_by: null,
        description: 'First item',
        updated_at: '2026-01-01T00:00:00Z',
        relation_count: 2,
        class_concept_name: 'Class A',
        class_concept_slug: 'class-a',
      },
      {
        id: 'i2',
        name: 'Beta',
        slug: 'beta',
        scope: 'tenant',
        created_by: 'u1',
        description: 'Second item',
        updated_at: '2026-01-02T00:00:00Z',
        relation_count: 0,
      },
    ] as any[];
    const onSelectItem = vi.fn();
    const onScopeClick = vi.fn();
    const onClassClick = vi.fn();
    const onLoadMore = vi.fn();
    function BrowserHarness({ viewMode }: { viewMode: 'list' | 'card' }) {
      const [selected, setSelected] = React.useState<string | undefined>(undefined);
      return (
        <CatalogBrowser
          items={items}
          loading={false}
          total={2}
          viewMode={viewMode}
          selectedItemId={selected}
          onSelectItem={(id) => {
            onSelectItem(id);
            setSelected(id || undefined);
          }}
          domainRoute={(item) => (viewMode === 'list' ? `/catalogs?item=${item.id}` : null)}
          onScopeClick={onScopeClick}
          onClassClick={onClassClick}
          hasMore={viewMode === 'list'}
          onLoadMore={onLoadMore}
        />
      );
    }

    const view = renderWithProviders(<BrowserHarness viewMode="list" />);

    const alphaButton = screen.getByRole('button', { name: /Alpha/ });
    const betaButton = screen.getByRole('button', { name: /Beta/ });
    expect(alphaButton.querySelector('button, a')).toBeNull();
    expect(alphaButton.closest('li')).not.toBeNull();
    const domainLinks = screen.getAllByRole('link', { name: en.catalogs.open_in_domain });
    expect(domainLinks).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: /Class A/ }).length).toBeGreaterThan(0);

    const scrollRegion = screen.getByRole('region', { name: en.a11y.catalog_items });
    scrollRegion.focus();
    fireEvent.keyDown(scrollRegion, { key: 'ArrowDown' });
    expect(onSelectItem).toHaveBeenLastCalledWith('i1');
    await waitFor(() => expect(alphaButton).toHaveFocus());
    fireEvent.keyDown(alphaButton, { key: 'ArrowDown' });
    expect(onSelectItem).toHaveBeenLastCalledWith('i2');
    await waitFor(() => expect(betaButton).toHaveFocus());

    // Native activation fires once for pointer and keyboard.
    onSelectItem.mockClear();
    await userEvent.setup().click(betaButton);
    expect(onSelectItem).toHaveBeenCalledTimes(1);
    expect(onSelectItem).toHaveBeenCalledWith('i2');
    onSelectItem.mockClear();
    betaButton.focus();
    await userEvent.setup().keyboard('{Enter}');
    expect(onSelectItem).toHaveBeenCalledTimes(1);
    expect(onSelectItem).toHaveBeenCalledWith('i2');

    // Badge/action clicks are not hijacked or treated as row selection.
    onSelectItem.mockClear();
    onScopeClick.mockClear();
    const scopeButtons = screen.getAllByRole('button', { name: /System/ });
    await userEvent.setup().click(scopeButtons[0]);
    expect(onScopeClick).toHaveBeenCalledWith('system');
    expect(onSelectItem).not.toHaveBeenCalled();

    // Load more click is not hijacked by container arrow/escape handling.
    onLoadMore.mockClear();
    onSelectItem.mockClear();
    await userEvent.setup().click(screen.getByRole('button', { name: en.catalogs.load_more }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    expect(onSelectItem).not.toHaveBeenCalled();

    // Escape clears once and does not bubble to a workspace window listener.
    onSelectItem.mockClear();
    const workspaceEscape = vi.fn();
    window.addEventListener('keydown', workspaceEscape);
    betaButton.focus();
    fireEvent.keyDown(betaButton, { key: 'Escape' });
    expect(onSelectItem).toHaveBeenCalledTimes(1);
    expect(onSelectItem).toHaveBeenCalledWith('');
    expect(workspaceEscape).not.toHaveBeenCalled();
    window.removeEventListener('keydown', workspaceEscape);

    // Escape while focus is on an action/link is not hijacked.
    onSelectItem.mockClear();
    const link = screen.getAllByRole('link', { name: en.catalogs.open_in_domain })[0];
    link.focus();
    fireEvent.keyDown(link, { key: 'Escape' });
    expect(onSelectItem).not.toHaveBeenCalled();
    view.unmount();

    // Card view has the same real-button row body and sibling controls.
    renderWithProviders(<BrowserHarness viewMode="card" />);
    const cardButtons = screen.getAllByRole('button', { name: /Alpha|Beta/ });
    expect(cardButtons).toHaveLength(2);
    for (const button of cardButtons) {
      expect(button.querySelector('button, a')).toBeNull();
    }
    await userEvent.setup().click(cardButtons[0]);
    expect(onSelectItem).toHaveBeenCalledWith('i1');
  });

  it('including a negative fixture: plain-button tab strips lack tab semantics', () => {
    function invalidTabIssues(root: ParentNode): string[] {
      const buttons = Array.from(root.querySelectorAll('button'));
      const issues: string[] = [];
      if (!root.querySelector('[role="tablist"]')) issues.push('missing tablist');
      if (buttons.some((button) => button.getAttribute('role') !== 'tab')) {
        issues.push('tabs are plain buttons');
      }
      if (!root.querySelector('[role="tabpanel"]')) issues.push('missing tabpanel');
      return issues;
    }
    const plain = document.createElement('div');
    plain.innerHTML = '<button>Info</button><button>Relations</button><div>Body</div>';
    expect(invalidTabIssues(plain)).toEqual([
      'missing tablist',
      'tabs are plain buttons',
      'missing tabpanel',
    ]);
  });
});

describe('W2 citation popover (UX-CAT-14)', () => {
  const REFERENCE = 'observation=11111111-1111-1111-1111-111111111111';

  beforeEach(() => {
    fx.observation = {
      id: '11111111-1111-1111-1111-111111111111',
      resourceType: 'Observation',
      code: { text: 'Glucose' },
      effective_datetime: '2026-01-02T00:00:00Z',
      value_quantity: { value: 5.4, unit: 'mmol/L' },
      interpretation: 'normal',
    };
  });

  async function renderCitation(extra?: React.ReactNode) {
    const { getObservation } = await import('../../services/observationService');
    renderWithProviders(
      <div>
        <h1>Assistant</h1>
        <CitationButton reference={REFERENCE} toolCalls={[]} />
        {extra}
      </div>,
    );
    return { getObservation: vi.mocked(getObservation) };
  }

  it('focus and hover open previews without stealing focus, fetching, or referencing a closed dialog', async () => {
    const user = userEvent.setup();
    const { getObservation } = await renderCitation();
    const trigger = screen.getByRole('button', { name: 'observation' });
    expect(citationTriggerViolations(trigger)).toEqual([]);
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(trigger).not.toHaveAttribute('aria-controls');

    trigger.focus();
    const dialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(trigger).toHaveAttribute('aria-controls', dialog.id);
    expect(citationTriggerViolations(trigger)).toEqual([]);
    expect(trigger).toHaveFocus();
    expect(getObservation).not.toHaveBeenCalled();
    expect(focusFetchViolations(getObservation.mock.calls.length)).toEqual([]);

    // Hover on a fresh trigger opens the preview without moving focus or fetching.
    cleanup();
    const second = await renderCitation(<button type="button">Outside</button>);
    const hoverTrigger = screen.getByRole('button', { name: 'observation' });
    const outside = screen.getByRole('button', { name: 'Outside' });
    expect(hoverTrigger).not.toHaveAttribute('aria-controls');
    outside.focus();
    act(() => {
      fireEvent.mouseEnter(hoverTrigger);
    });
    const hoverDialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    expect(outside).toHaveFocus();
    expect(hoverTrigger).not.toHaveFocus();
    expect(hoverTrigger).toHaveAttribute('aria-controls', hoverDialog.id);
    expect(second.getObservation).not.toHaveBeenCalled();
    expect(focusFetchViolations(second.getObservation.mock.calls.length)).toEqual([]);

    // Only the explicit click fetches, once, and moves focus into the dialog.
    await user.click(hoverTrigger);
    await waitFor(() => expect(second.getObservation).toHaveBeenCalledTimes(1));
    const openDialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    expect(hoverTrigger).toHaveAttribute('aria-controls', openDialog.id);
    await waitFor(() => expect(openDialog.contains(document.activeElement)).toBe(true));
  });

  it.each([
    ['click', 'click'],
    ['Enter', 'Enter'],
    ['Space', 'Space'],
  ])('explicit %s opens, fetches once and moves focus into the dialog', async (_label, mode) => {
    const user = userEvent.setup();
    const { getObservation } = await renderCitation();
    const trigger = screen.getByRole('button', { name: 'observation' });

    if (mode === 'click') {
      await user.click(trigger);
    } else if (mode === 'Enter') {
      trigger.focus();
      await user.keyboard('{Enter}');
    } else {
      trigger.focus();
      await user.keyboard(' ');
    }

    const dialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    await waitFor(() => expect(getObservation).toHaveBeenCalledTimes(1));
    expect(getObservation).toHaveBeenCalledWith('11111111-1111-1111-1111-111111111111');
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
  });

  it('Escape and outside pointer click dismiss and restore focus to the trigger', async () => {
    const user = userEvent.setup();
    await renderCitation(<button type="button">Outside</button>);

    let trigger = screen.getByRole('button', { name: 'observation' });
    await user.click(trigger);
    await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: en.a11y.citation_preview })).not.toBeInTheDocument(),
    );
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    await user.click(trigger);
    await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    await user.click(screen.getByRole('button', { name: 'Outside' }));
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: en.a11y.citation_preview })).not.toBeInTheDocument(),
    );
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
  });

  it('a stale focus-restore timer cannot steal focus after a later citation opens', async () => {
    await renderCitation(
      <>
        <CitationButton reference="medication=22222222-2222-2222-2222-222222222222" toolCalls={[]} />
        <button type="button">Outside</button>
      </>,
    );
    const first = screen.getByRole('button', { name: 'observation' });
    const second = screen.getByRole('button', { name: 'medication' });

    fireEvent.click(first);
    expect(screen.getByRole('dialog', { name: en.a11y.citation_preview })).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(first).toHaveFocus();

    await act(async () => {
      fireEvent.click(second);
    });
    const dialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(second).toHaveAttribute('aria-controls', dialog.id);
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(first).not.toHaveFocus();
  });

  it('keeps the medication instance→catalog fallback and Origin navigation', async () => {
    const user = userEvent.setup();
    const { getMedication, getCatalogMedication } = await import('../../services/medicationService');
    vi.mocked(getMedication).mockRejectedValueOnce({ response: { status: 404 } });
    vi.mocked(getCatalogMedication).mockResolvedValueOnce({
      id: '22222222-2222-2222-2222-222222222222',
      name: 'Metformin',
      status: 'active',
      code: { text: 'Metformin' },
    } as any);
    const reference = 'medication=22222222-2222-2222-2222-222222222222';
    renderWithProviders(
      <Routes>
        <Route
          path="/"
          element={
            <>
              <h1>Assistant</h1>
              <CitationButton reference={reference} toolCalls={[]} />
              <LocationProbe />
            </>
          }
        />
        <Route path="*" element={<LocationProbe />} />
      </Routes>,
      '/',
    );

    const trigger = screen.getByRole('button', { name: 'medication' });
    await user.click(trigger);
    await waitFor(() => expect(getMedication).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(getCatalogMedication).toHaveBeenCalledTimes(1));
    expect(getCatalogMedication).toHaveBeenCalledWith('22222222-2222-2222-2222-222222222222');
    const dialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    const origin = within(dialog).getByRole('link', { name: 'Origin' });
    expect(origin).toHaveAttribute(
      'href',
      '/catalogs?type=medication&item=22222222-2222-2222-2222-222222222222',
    );
    await user.click(origin);
    await waitFor(() =>
      expect(screen.getByTestId('location-probe')).toHaveTextContent(
        '/catalogs?type=medication&item=22222222-2222-2222-2222-222222222222',
      ),
    );
  });

  it('mouseleave does not close while focus is inside the portal', async () => {
    const user = userEvent.setup();
    await renderCitation();
    const trigger = screen.getByRole('button', { name: 'observation' });
    await user.click(trigger);
    const dialog = await screen.findByRole('dialog', { name: en.a11y.citation_preview });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));

    fireEvent.mouseLeave(trigger);
    fireEvent.mouseLeave(dialog);
    await new Promise((resolve) => setTimeout(resolve, 350));
    expect(screen.getByRole('dialog', { name: en.a11y.citation_preview })).toBeInTheDocument();
    expect(dialog.contains(document.activeElement)).toBe(true);
  });

  it('axe scans document.body with the popover open and heading-order enabled; portal cleans up', async () => {
    const user = userEvent.setup();
    await renderCitation();
    const trigger = screen.getByRole('button', { name: 'observation' });
    await user.click(trigger);
    await screen.findByRole('dialog', { name: en.a11y.citation_preview });

    const region = screen.getByRole('region', { name: en.a11y.citation_content });
    expect(region).toHaveAttribute('tabindex', '0');
    expect(document.querySelectorAll('h4').length).toBe(0);
    expect(headingOutlineIssues(document.body)).toEqual([]);
    await expectNoAxeViolations();

    cleanup();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it('negative fixture proves a mouse-only span and a focus-fetching trigger fail', async () => {
    const mouseOnly = document.createElement('span');
    mouseOnly.textContent = 'observation';
    expect(citationTriggerViolations(mouseOnly)).toEqual(
      expect.arrayContaining([
        'trigger must be a native button',
        'missing aria-haspopup="dialog"',
        'missing aria-expanded',
      ]),
    );
    const closedWithControls = document.createElement('button');
    closedWithControls.setAttribute('aria-haspopup', 'dialog');
    closedWithControls.setAttribute('aria-expanded', 'false');
    closedWithControls.setAttribute('aria-controls', 'citation-popup-missing');
    expect(citationTriggerViolations(closedWithControls)).toEqual([
      'aria-controls must not reference an unmounted dialog while closed',
    ]);

    const spy = vi.fn();
    const Legacy = () => (
      <button type="button" onFocus={spy}>
        Legacy
      </button>
    );
    renderWithProviders(<Legacy />);
    fireEvent.focus(screen.getByRole('button', { name: 'Legacy' }));
    expect(spy).toHaveBeenCalledTimes(1);
    expect(focusFetchViolations(spy.mock.calls.length).length).toBeGreaterThan(0);
    expect(focusFetchViolations(0)).toEqual([]);
  });
});

describe('W2 scrollable regions and admin component coverage (UX-XC-10 / UX-ADM-S-09)', () => {
  it('overflow source scanner passes all enumerated W2 files with expected accepted-scroller totals and fails fixtures', () => {
    let totalAccepted = 0;
    const counts: Record<string, number> = {};
    const datatableAllowedZero = new Set([
      'components/biomarkers/BiomarkerList.tsx',
      'components/biomarkers/tabs/BiomarkerHistoryTab.tsx',
      'pages/Medications/MedicationDetail.tsx',
      'pages/Allergies/AllergyDetail.tsx',
    ]);
    for (const file of ENUMERATED_W2_SCROLLER_FILES) {
      const source = readFileSync(join(SRC_ROOT, file), 'utf8');
      const report = overflowScannerReport(source);
      expect(report.violations, `${file} violations`).toEqual([]);
      const migratedToDataTable = source.includes('DataTable') && !/\<table\b/.test(source);
      if (datatableAllowedZero.has(file) && migratedToDataTable) {
        expect(report.accepted, `${file} accepted semantic scrollers`).toBeGreaterThanOrEqual(0);
      } else {
        expect(report.accepted, `${file} accepted semantic scrollers`).toBeGreaterThanOrEqual(1);
      }
      counts[file] = report.accepted;
      totalAccepted += report.accepted;
    }
    // Verified base (22032872) total = 25; after W3 DataTable migrations and
    // bounded viewer ScrollRegions the exact total is 23.
    expect(counts['components/biomarkers/tabs/BiomarkerHistoryTab.tsx']).toBe(0);
    expect(counts['pages/Examinations/ExaminationDetail.tsx']).toBeGreaterThanOrEqual(1);
    expect(counts['pages/Documents/DocumentDetail.tsx']).toBeGreaterThanOrEqual(1);
    expect(totalAccepted).toBe(23);

    const bare = overflowScannerReport(
      '<div className="overflow-x-auto rounded"><table /></div>',
    );
    expect(bare.violations).toHaveLength(1);
    expect(bare.accepted).toBe(0);
    const explicit = overflowScannerReport(
      `<div className="overflow-y-auto" role="region" tabIndex={0} aria-label={t('a11y.catalog_items')} />`,
    );
    expect(explicit.violations).toEqual([]);
    expect(explicit.accepted).toBe(1);
    const scrollRegion = overflowScannerReport(
      '<ScrollRegion label="x" className="overflow-auto" />',
    );
    expect(scrollRegion.violations).toEqual([]);
    expect(scrollRegion.accepted).toBe(1);
    const dynamicLabel = overflowScannerReport(
      '<div className="overflow-auto" role="region" tabIndex={0} aria-label={dynamicLabel} />',
    );
    expect(dynamicLabel.violations).toHaveLength(1);
    expect(dynamicLabel.accepted).toBe(0);
    expect(overflowScannerReport('<div className="overflow-hidden" />')).toEqual({
      violations: [],
      accepted: 0,
    });
  });

  it('DataCostTab renders focusable named scroll regions and preserves service scope/actions', async () => {
    fx.costRows = [
      {
        provider: 'openai',
        model: 'gpt-4o',
        calls: 2,
        priced_calls: 2,
        unpriced_calls: 0,
        prompt_tokens: 100,
        completion_tokens: 50,
        cost_micros: 1500,
      },
    ];
    fx.priceOverrides = [
      {
        id: 'p1',
        model: 'gpt-4o',
        provider_key: null,
        provider_ref: null,
        input_micros_per_million: 1000000,
        output_micros_per_million: 2000000,
      },
    ];
    const { getAICosts, getAIPrices } = await import('../../api/aiConfig');
    renderWithProviders(<DataCostTab tenantId="t1" scope="tenant" />);

    const costRegion = await screen.findByRole('region', { name: en.a11y.cost_breakdown });
    const overrideRegion = screen.getByRole('region', { name: en.a11y.cost_overrides });
    expect(costRegion).toHaveAttribute('tabindex', '0');
    expect(overrideRegion).toHaveAttribute('tabindex', '0');
    expect(within(costRegion).getByRole('table')).toBeInTheDocument();
    expect(within(overrideRegion).getByRole('table')).toBeInTheDocument();
    expect(getAICosts).toHaveBeenCalledWith(30, 't1', 'tenant');
    expect(getAIPrices).toHaveBeenCalledWith('t1', 'tenant');
    expect(
      screen.getByRole('button', { name: /Delete price override for gpt-4o/i }),
    ).toBeInTheDocument();
    expect(fx.saveAIPrice).not.toHaveBeenCalled();
  });

  it('DataCostTab scope=global uses global signatures and hides override edit/delete UI', async () => {
    fx.priceOverrides = [
      {
        id: 'p1',
        model: 'gpt-4o',
        provider_key: null,
        provider_ref: null,
        input_micros_per_million: 1000000,
        output_micros_per_million: 2000000,
      },
    ];
    const { getAICosts, getAIPrices } = await import('../../api/aiConfig');
    renderWithProviders(<DataCostTab scope="global" />);

    await screen.findByRole('region', { name: en.a11y.cost_breakdown });
    expect(getAICosts).toHaveBeenCalledWith(30, undefined, 'global');
    expect(getAIPrices).toHaveBeenCalledWith(undefined, 'global');
    expect(screen.getByText(en.settings.cost_global_notice)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: en.a11y.cost_overrides })).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: /Delete price override/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: en.settings.cost_add_override }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: en.settings.cost_overrides })).not.toBeInTheDocument();
  });

  it('SeedSources renders named table regions with permission-mocked actions and no HA_SYSTEM_*', async () => {
    delete process.env.HA_SYSTEM_EMAIL;
    delete process.env.HA_SYSTEM_PASSWORD;
    const baseSource = {
      tenant_id: null,
      uri: 'https://github.com/org/catalog-packs.git',
      ref_spec: 'v1.0.0',
      subpath: null,
      priority: 100,
      scope: 'system',
      enabled: true,
      retired: false,
      operator_import: false,
      auth_secret_ref: 'ref',
      current_version_id: 'ver-1',
      last_check_at: '2026-01-01T00:00:00Z',
      last_error: null,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      versions: [],
    };
    fx.seedSources = [
      { ...baseSource, id: 'src-1', kind: 'git' },
      {
        ...baseSource,
        id: 'src-default',
        kind: 'default',
        uri: 'app://default/seed-bundle',
        update_available: { from: '1.0.0', to: '2.0.0' },
      },
    ];
    renderWithProviders(<SeedSources scope="system" />);
    const region = await screen.findByRole('region', { name: en.a11y.seed_sources });
    expect(region).toHaveAttribute('tabindex', '0');
    expect(within(region).getByRole('table')).toBeInTheDocument();
    // Positive permission path: manage actions stay present and work.
    expect(screen.getByRole('button', { name: /Add source/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^Update$/ })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /History/i }).length).toBeGreaterThan(0);
    const syncButtons = screen.getAllByRole('button', { name: /Sync now/i });
    expect(syncButtons.length).toBeGreaterThan(0);
    const seedService = await import('../../services/seedSourcesService');
    await userEvent.setup().click(syncButtons[0]);
    await waitFor(() =>
      expect(vi.mocked(seedService.syncSeedSource)).toHaveBeenCalledWith('src-1'),
    );
    expect(screen.getAllByRole('button', { name: /^Retire$/ }).length).toBeGreaterThan(0);
  });

  it('SeedSources hides manage actions without seed_source:manage while keeping read history', async () => {
    delete process.env.HA_SYSTEM_EMAIL;
    delete process.env.HA_SYSTEM_PASSWORD;
    useAccessStore.setState({
      permissions: new Set(['seed_source:read']),
      roles: ['ADMIN'],
      tenant: { id: 't1', name: 'Clinic' },
      patientGrants: [],
      pendingGrants: [],
      isHydrated: true,
      hasError: false,
    } as never);
    const baseSource = {
      tenant_id: null,
      uri: 'https://github.com/org/catalog-packs.git',
      ref_spec: 'v1.0.0',
      subpath: null,
      priority: 100,
      scope: 'system',
      enabled: true,
      retired: false,
      operator_import: false,
      auth_secret_ref: 'ref',
      current_version_id: 'ver-1',
      last_check_at: '2026-01-01T00:00:00Z',
      last_error: null,
      created_at: '2026-01-01T00:00:00Z',
      updated_at: '2026-01-01T00:00:00Z',
      versions: [],
    };
    fx.seedSources = [
      { ...baseSource, id: 'src-1', kind: 'git' },
      {
        ...baseSource,
        id: 'src-default',
        kind: 'default',
        uri: 'app://default/seed-bundle',
        update_available: { from: '1.0.0', to: '2.0.0' },
      },
    ];
    renderWithProviders(<SeedSources scope="system" />);
    await screen.findByRole('region', { name: en.a11y.seed_sources });
    expect(screen.queryByRole('button', { name: /Add source/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Update$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Sync now/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Retire$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Disable$/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /History/i }).length).toBeGreaterThan(0);
  });

  it('AuditViewer SYSTEM_ADMIN exposes tenant/all/verify/retention controls and a key-focusable table region', async () => {
    fx.auditEvents = [
      {
        id: 'e1',
        tenant_id: 't1',
        user_id: 'u1',
        action: 'auth.login',
        resource_type: 'session',
        resource_id: null,
        outcome: 'denied',
        old_value: null, // # gate-allow: *, audit diff
        new_value: { detail: '[redacted]' },
        created_at: '2026-01-01T00:00:00Z',
        chain_key: 'system',
        seq: 1,
        prev_hash: 'a'.repeat(20),
        entry_hash: 'b'.repeat(20),
      },
    ];
    renderWithProviders(
      <Routes>
        <Route path="/admin/audit" element={<AuditViewer />} />
      </Routes>,
      '/admin/audit',
    );
    const region = await screen.findByRole('region', { name: en.a11y.audit_table });
    expect(region).toHaveAttribute('tabindex', '0');
    expect(within(region).getByRole('table')).toBeInTheDocument();
    expect(screen.getByTestId('audit-export-csv')).toBeInTheDocument();
    expect(screen.getByTestId('audit-export-json')).toBeInTheDocument();
    expect(screen.getByTestId('audit-row')).toBeInTheDocument();
    expect(await screen.findByTestId('audit-tenant-picker')).toBeInTheDocument();
    expect(screen.getByTestId('audit-all-toggle')).toBeInTheDocument();
    expect(screen.getByTestId('audit-verify')).toBeInTheDocument();
    expect(await screen.findByTestId('audit-retention-card')).toBeInTheDocument();
  });

  it('AuditViewer non-SYSTEM_ADMIN hides tenant/all/verify/retention and uses tenant-scoped filters', async () => {
    useAccessStore.setState({
      permissions: new Set(['audit:read']),
      roles: ['ADMIN'],
      tenant: { id: 't1', name: 'Clinic' },
      patientGrants: [],
      pendingGrants: [],
      isHydrated: true,
      hasError: false,
    } as never);
    fx.auditEvents = [
      {
        id: 'e1',
        tenant_id: 't1',
        user_id: 'u1',
        action: 'auth.login',
        resource_type: 'session',
        resource_id: null,
        outcome: 'denied',
        old_value: null, // # gate-allow: *, audit diff
        new_value: { detail: '[redacted]' },
        created_at: '2026-01-01T00:00:00Z',
        chain_key: 'tenant:t1',
        seq: 1,
        prev_hash: 'a'.repeat(20),
        entry_hash: 'b'.repeat(20),
      },
    ];
    const { listAuditEvents } = await import('../../services/adminAuditService');
    const { listTenants } = await import('../../services/tenantService');
    renderWithProviders(
      <Routes>
        <Route path="/admin/audit" element={<AuditViewer />} />
      </Routes>,
      '/admin/audit',
    );
    const region = await screen.findByRole('region', { name: en.a11y.audit_table });
    expect(within(region).getByRole('table')).toBeInTheDocument();
    expect(screen.queryByTestId('audit-tenant-picker')).not.toBeInTheDocument();
    expect(screen.queryByTestId('audit-all-toggle')).not.toBeInTheDocument();
    expect(screen.queryByTestId('audit-verify')).not.toBeInTheDocument();
    expect(screen.queryByTestId('audit-retention-card')).not.toBeInTheDocument();
    expect(listTenants).not.toHaveBeenCalled();
    const calls = vi.mocked(listAuditEvents).mock.calls;
    const lastFilters = calls[calls.length - 1]![0]!;
    expect(lastFilters.tenant_id).toBeNull();
    expect(lastFilters.all).toBeUndefined();
  });
});
