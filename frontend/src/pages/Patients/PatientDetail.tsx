import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getPatient, deletePatient } from '../../services/patientService';
import { Patient } from '../../types/patient';
import { Edit2, Trash2, User } from 'lucide-react';
import { useUIStore } from '../../store/slices/uiSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { AllergySummary } from '../../components/patients/AllergySummary';
import { MedicationSummary } from '../../components/patients/MedicationSummary';
import { PatientFormWizard } from '../../components/patients/PatientFormWizard';
import BiomarkerSummary from '../../components/patients/BiomarkerSummary';
import ExaminationSummary from '../../components/patients/ExaminationSummary';
import ClinicalEventSummary from '../../components/patients/ClinicalEventSummary';
import ScheduleSummary from '../../components/patients/ScheduleSummary';
import { formatAge } from '../../utils/dateUtils';
import { PageHeader } from '../../components/ui/PageHeader';
import { DatePicker } from '../../components/ui/DatePicker';
import { FormModal } from '../../components/ui/FormModal';
import { SetupChecklistCard } from '../../components/setup/SetupChecklistCard';
import { PatientAccessPanel } from '../../components/patients/PatientAccessPanel';
import { toast } from 'react-toastify';
import { apiDetail } from '../../api/axios';
import { LoadingState } from '../../components/ui/LoadingState';

type PatientDetailTab = 'overview' | 'access';

const PATIENT_DETAIL_TABS: { id: PatientDetailTab; labelKey: string; fallback: string }[] = [
  { id: 'overview', labelKey: 'patients.tab_overview', fallback: 'Overview' },
  { id: 'access', labelKey: 'access.tab_title', fallback: 'Access' },
];

function PatientDetail() {
  const { t } = useTranslation();
  const { patientId, activeTab } = useParams<{ patientId: string; activeTab?: string }>();
  const navigate = useNavigate();
  const showConfirmation = useUIStore(state => state.showConfirmation);
  const { currentPatient, setCurrentPatient } = usePatientStore();
  const [patient, setPatient] = useState<Patient | null>(null);
  const [loading, setLoading] = useState(true);
  const tab = activeTab === 'access' ? 'access' : 'overview';
  const tabRefs = useRef<Record<PatientDetailTab, HTMLButtonElement | null>>({
    overview: null,
    access: null,
  });

  const navigateToTab = (nextTab: PatientDetailTab) => {
    navigate(nextTab === 'overview' ? `/patients/${patientId}` : `/patients/${patientId}/${nextTab}`, { replace: true });
  };

  const handleTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    let nextIndex: number;
    if (event.key === 'ArrowLeft') {
      nextIndex = (index - 1 + PATIENT_DETAIL_TABS.length) % PATIENT_DETAIL_TABS.length;
    } else if (event.key === 'ArrowRight') {
      nextIndex = (index + 1) % PATIENT_DETAIL_TABS.length;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = PATIENT_DETAIL_TABS.length - 1;
    } else {
      return;
    }
    event.preventDefault();
    const nextTab = PATIENT_DETAIL_TABS[nextIndex].id;
    navigateToTab(nextTab);
    tabRefs.current[nextTab]?.focus();
  };

  // Sync global patient when this patient is loaded
  useEffect(() => {
    if (patient && (!currentPatient || currentPatient.id !== patient.id)) {
      setCurrentPatient(patient);
    }
  }, [patient, currentPatient, setCurrentPatient]);

  // Edit state
  const [isModalOpen, setIsModalOpen] = useState(false);

  useEffect(() => {
    if (patientId) {
      loadData();
    }
  }, [patientId]);

  const loadData = async () => {
    try {
      setLoading(true);
      const patientData = await getPatient(patientId!);
      setPatient(patientData);
    } catch (error) {
      console.error('Failed to load patient details:', error);
    } finally {
      setLoading(false);
    }
  };

  const handleOpenEditModal = () => {
    setIsModalOpen(true);
  };

  const handleDeletePatient = () => {
    if (!patient) return;
    const fullName = `${patient.name?.given?.join(' ')} ${patient.name?.family}`;
    showConfirmation({
      title: t('patients.delete_profile_title'),
      message: t('patients.delete_profile_confirm', { name: fullName }),
      confirmLabel: t('patients.delete_permanently'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deletePatient(patientId!);
          navigate('/patients');
        } catch (err) {
          console.error('Failed to delete patient:', err);
          toast.error(apiDetail(err) || t('patients.failed_delete'));
        }
      }
    });
  };

  if (loading) {
    return <LoadingState variant="section" message={t('common.loading')} />;
  }

  if (!patient) {
    return <div className="text-center py-10 text-muted-fg">{t('patients.patient_not_found')}</div>;
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title={`${patient.name?.given?.join(' ') ?? ''} ${patient.name?.family ?? ''}`.trim()}
        subtitle={
          <div className="flex flex-wrap items-center gap-1.5" data-testid="patient-identity-chips">
            <span className="inline-flex items-center rounded-full border border-gray-200 bg-gray-50 px-2 py-0.5 text-[11px] font-semibold text-muted-fg dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted">
              {t('patients.mrn')}: {patient.mrn || '—'}
            </span>
            <span data-patient-age-chip className="inline-flex items-center rounded-full border border-gray-200 bg-gray-50 px-2 py-0.5 text-[11px] font-semibold text-muted-fg dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted">
              {formatAge(patient.birth_date)}
            </span>
          </div>
        }
        icon={<User className="size-5" />}
        breadcrumbs={[
          { label: t('patients.directory'), href: '/patients' }
        ]}
        showBackButton={true}
      />

      <div
        data-testid="patient-detail-subheader"
        className="flex min-w-0 flex-wrap items-center justify-between gap-2"
      >
        <div
          role="tablist"
          aria-label={t('a11y.patient_tabs')}
          className="flex max-w-full min-w-0 items-center gap-1 overflow-x-auto rounded-2xl border border-gray-100 bg-gray-50 p-1 dark:border-dark-border dark:bg-dark-bg"
        >
          {PATIENT_DETAIL_TABS.map((tabItem, index) => (
            <button
              key={tabItem.id}
              ref={(el) => {
                tabRefs.current[tabItem.id] = el;
              }}
              type="button"
              id={`patient-tab-${tabItem.id}`}
              role="tab"
              aria-selected={tab === tabItem.id}
              aria-controls="patient-tabpanel"
              tabIndex={tab === tabItem.id ? 0 : -1}
              onClick={() => navigateToTab(tabItem.id)}
              onKeyDown={(event) => handleTabKeyDown(event, index)}
              className={`shrink-0 rounded-xl px-3 py-2 text-xs font-black uppercase tracking-widest transition-all sm:px-4 ${
                tab === tabItem.id
                  ? 'bg-white dark:bg-dark-surface text-blue-600 dark:text-blue-400 shadow-xs'
                  : 'text-muted-fg hover:text-gray-600 dark:hover:text-dark-text'
              }`}
            >
              {t(tabItem.labelKey, tabItem.fallback)}
            </button>
          ))}
        </div>

        <div className="flex min-w-0 shrink-0 items-center gap-1.5 sm:gap-2">
          <button
            type="button"
            onClick={handleOpenEditModal}
            aria-label={t('patients.edit_profile')}
            data-testid="patient-edit-action"
            className="inline-flex min-h-9 items-center gap-1.5 rounded-xl border border-gray-200 px-2.5 py-2 text-xs font-bold text-gray-700 transition-all hover:bg-gray-50 active:scale-95 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-surface sm:px-4 sm:py-2.5"
          >
            <Edit2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span className="hidden sm:inline">{t('patients.edit_profile')}</span>
          </button>
          <button
            type="button"
            onClick={handleDeletePatient}
            data-testid="patient-delete-action"
            className="inline-flex min-h-9 min-w-9 items-center justify-center rounded-xl border border-transparent p-2 text-muted-fg transition-colors hover:border-red-100 hover:bg-red-50 hover:text-red-600 active:scale-95 dark:hover:border-red-900/40 dark:hover:bg-red-900/20"
            title={t('patients.delete_patient')}
            aria-label={t('patients.delete_patient')}
          >
            <Trash2 className="h-5 w-5" aria-hidden="true" />
          </button>
        </div>
      </div>

      <div
        id="patient-tabpanel"
        role="tabpanel"
        aria-labelledby={`patient-tab-${tab}`}
        className="space-y-6"
      >
      {tab === 'access' ? (
        <PatientAccessPanel patient={patient} />
      ) : (
        <>
      <div className="grid grid-cols-1 2xl:grid-cols-4 gap-8 items-start">
        {/* Main Content Area: Content & Summaries */}
        <div className="2xl:col-span-3 order-2 2xl:order-1 space-y-8 min-w-0">
          
          {/* Middle Section: Quick Clinical Overview (Now part of main flow) */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {patientId && <AllergySummary patientId={patientId} />}
            {patientId && <MedicationSummary patientId={patientId} />}
            {patientId && <BiomarkerSummary patientId={patientId} />}
          </div>

          {/* Activity Overview: rich summary cards (replaces former tabbed area) */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {patientId && <ExaminationSummary patientId={patientId} />}
            {patientId && <ClinicalEventSummary patientId={patientId} />}
            {patientId && <ScheduleSummary patientId={patientId} />}
          </div>
        </div>

        {/* Sidebar: Personal Info (Top on small, Side on wide) */}
        <div className="2xl:col-span-1 order-1 2xl:order-2">
          <div className="bg-gray-50 dark:bg-dark-bg/30 rounded-4xl p-6 2xl:p-8 border border-gray-100 dark:border-dark-border shadow-xs">
            <div className="flex items-center space-x-2 mb-6">
              <User className="w-4 h-4 text-muted-fg" />
              <h2 className="text-[10px] font-black text-muted-fg dark:text-dark-muted uppercase tracking-widest">{t('patients.personal_info')}</h2>
            </div>

            <div className="grid grid-cols-2 gap-4 2xl:block 2xl:space-y-6">
              <div>
                <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest mb-2">{t('patients.mrn')}</p>
                <div className="flex items-baseline space-x-2">
                  <span className="text-[10px] font-mono font-black bg-white dark:bg-dark-surface px-3 py-1.5 rounded-lg border border-gray-200 dark:border-dark-border shadow-xs text-gray-700 dark:text-dark-text tracking-tight">{patient.mrn || '—'}</span>
                </div>
              </div>

              <div>
                <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest mb-2">{t('patients.dob')}</p>
                <div className="flex flex-col">
                  <span className="text-sm font-black text-gray-700 dark:text-dark-text leading-none">
                    {patient.birth_date || '—'}
                  </span>
                  {patient.birth_date && (
                    <span className="text-[10px] font-bold text-blue-600 dark:text-blue-400 uppercase mt-1 tracking-wider">
                      {formatAge(patient.birth_date)}
                    </span>
                  )}
                </div>
              </div>

              <div className="pt-0 2xl:pt-4 border-t-0 2xl:border-t border-gray-100 dark:border-white/5 col-span-2 2xl:col-span-1">
                <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-widest mb-1">{t('patients.gender')}</p>
                <p className="text-sm font-black text-gray-700 dark:text-dark-text capitalize leading-none">
                  {patient.gender || t('patients.unknown')}
                </p>
              </div>
            </div>
          </div>

          {/* Setup completion card — backend-derived checklist */}
          <div className="mt-4">
            <SetupChecklistCard patientId={patient.id} />
          </div>
        </div>
      </div>
        </>
      )}
      </div>

      <PatientFormWizard
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        patient={patient}
        onSaved={(updated) => { setPatient(updated); setIsModalOpen(false); }}
      />
    </div>
  );
}

export default PatientDetail;
