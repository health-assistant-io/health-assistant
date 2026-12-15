import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useAuthStore } from '../../store/slices/authSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import { listPatients, deletePatient, updatePatient } from '../../services/patientService';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Search, Plus, User, Edit2, Trash2, Calendar, Fingerprint, ChevronRight, Users, Link2 } from 'lucide-react';
import { calculateAge, formatAge } from '../../utils/dateUtils';
import { PageHeader } from '../../components/ui/PageHeader';
import { StickyToolbar } from '../../components/ui/StickyToolbar';
import { useCreateIntent } from '../../hooks/useCreateIntent';
import { PatientFormWizard } from '../../components/patients/PatientFormWizard';

function Patients() {
  const { t } = useTranslation();
  const { patients, setPatients, setCurrentPatient } = usePatientStore();
  const { user } = useAuthStore();
  const showConfirmation = useUIStore(state => state.showConfirmation);
  const navigate = useNavigate();
  
  const [loading, setLoading] = useState(true);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [editingPatient, setEditingPatient] = useState<any>(null);
  const [linkMode, setLinkMode] = useState(false);
  const [linkingId, setLinkingId] = useState<string | null>(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const searchTerm = useUIStore(state => state.pageSearchTerm);
  const setSearchTerm = useUIStore(state => state.setPageSearchTerm);
  const setIsPageSearchSupported = useUIStore(state => state.setIsPageSearchSupported);

  const fetchPatients = async () => {
    setLoading(true);
    try {
      const response = await listPatients(undefined, 200);
      setPatients(response.items || []);
    } catch (error) {
      console.error('Failed to load patients:', error);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchPatients();
  }, []);

  useEffect(() => {
    setIsPageSearchSupported(true);
    return () => {
      setIsPageSearchSupported(false);
      setSearchTerm('');
    };
  }, [setIsPageSearchSupported, setSearchTerm]);

  const handleOpenModal = (patient: any = null) => {
    setEditingPatient(patient || null);
    setIsModalOpen(true);
  };

  // Open the create modal automatically when arrived via ?new=patient
  useCreateIntent(() => handleOpenModal(), 'patient');

  // ?link=patient opens the link flow (pick an existing record) — never the
  // create modal. An invited member must be able to attach an existing
  // household record instead of being nudged into a duplicate.
  useEffect(() => {
    if (searchParams.get('link') !== 'patient') return;
    setLinkMode(true);
    const next = new URLSearchParams(searchParams);
    next.delete('link');
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  const handleLink = async (patientId: string) => {
    if (!user) return;
    setLinkingId(patientId);
    try {
      await updatePatient(patientId, { user_id: user.id } as any);
      await fetchPatients();
      setLinkMode(false);
      navigate(`/patients/${patientId}`);
    } catch (err) {
      console.error('Failed to link patient:', err);
      alert(t('patients.failed_link'));
    } finally {
      setLinkingId(null);
    }
  };

  const handleWizardSaved = async () => {
    await fetchPatients();
    setIsModalOpen(false);
  };

  const handleDelete = (id: string, name: string) => {
    showConfirmation({
      title: t('patients.delete_patient'),
      message: t('patients.delete_confirm', { name }),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deletePatient(id);
          await fetchPatients();
        } catch (err) {
          console.error('Failed to delete patient:', err);
          alert(t('patients.failed_delete'));
        }
      }
    });
  };

  const filteredPatients = patients.filter(p => {
    const fullName = `${p.name?.given?.join(' ')} ${p.name?.family}`.toLowerCase();
    return fullName.includes(searchTerm.toLowerCase()) || p.mrn?.toLowerCase().includes(searchTerm.toLowerCase());
  });

  // In link mode only records not already linked to this account are offered.
  const linkablePatients = linkMode
    ? filteredPatients.filter((p: any) => !user || p.user_id !== user.id)
    : filteredPatients;

  const getGenderColor = (gender: string) => {
    switch(gender?.toLowerCase()) {
      case 'male': return 'bg-blue-100 dark:bg-blue-900/30 text-blue-700 dark:text-blue-400';
      case 'female': return 'bg-pink-100 dark:bg-pink-900/30 text-pink-700 dark:text-pink-400';
      default: return 'bg-gray-100 dark:bg-dark-bg text-gray-700 dark:text-dark-muted';
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title={t('patients.directory')}
        subtitle={t('patients.manage_profiles')}
        icon={<Users className="size-5" />}
        breadcrumbs={[]}
      />

      {linkMode && (
        <div className="rounded-2xl border border-blue-200 dark:border-blue-800 bg-blue-50/60 dark:bg-blue-900/20 p-5">
          <div className="flex items-start gap-3">
            <Link2 className="w-5 h-5 text-blue-600 dark:text-blue-400 mt-0.5 shrink-0" />
            <div className="flex-1">
              <h2 className="text-base font-bold text-brand-navy dark:text-dark-text">
                {t('patients.link_title')}
              </h2>
              <p className="text-sm text-gray-600 dark:text-dark-muted mt-1">
                {t('patients.link_hint')}
              </p>
            </div>
            <button
              onClick={() => setLinkMode(false)}
              className="text-xs font-bold text-gray-500 hover:text-gray-700 dark:text-dark-muted uppercase tracking-wide"
            >
              {t('common.cancel')}
            </button>
          </div>
        </div>
      )}

      <StickyToolbar
        actions={
          <>
            <button 
              onClick={() => handleOpenModal()}
              className="flex items-center space-x-2 px-6 py-2.5 bg-blue-600 text-white rounded-xl hover:bg-blue-700 transition-all shadow-lg shadow-blue-200/50 dark:shadow-none font-bold active:scale-95"
            >
              <Plus className="w-4 h-4" />
              <span>{t('patients.add_patient')}</span>
            </button>
          </>
        }
      />

      {loading ? (
        <div className="flex flex-col items-center justify-center py-20">
          <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600 mb-4"></div>
          <p className="text-gray-500 animate-pulse">{t('patients.loading_data')}</p>
        </div>
      ) : linkablePatients.length > 0 ? (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
          {linkablePatients.map((patient) => (
            <div 
              key={patient.id} 
              className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border overflow-hidden hover:shadow-md transition-all group"
            >
              <div className="p-6">
                <div className="flex justify-between items-start mb-4">
                  <div className="w-14 h-14 bg-gray-50 dark:bg-dark-bg rounded-xl flex items-center justify-center border border-gray-100 dark:border-dark-border">
                    <User className="w-7 h-7 text-gray-400" />
                  </div>
                  <div className="flex items-center space-x-1 opacity-0 group-hover:opacity-100 transition-opacity">
                    <button 
                      onClick={() => handleOpenModal(patient)}
                      className="p-2 text-gray-400 hover:text-blue-600 hover:bg-blue-50 dark:hover:bg-blue-900/20 rounded-xl transition-all active:scale-95"
                      title={t('patients.edit_patient')}
                    >
                      <Edit2 className="w-4 h-4" />
                    </button>
                    <button 
                      onClick={() => handleDelete(patient.id, `${patient.name?.given?.[0]} ${patient.name?.family}`)}
                      className="p-2 text-gray-400 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-900/20 rounded-xl transition-all active:scale-95"
                      title={t('patients.delete_patient')}
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                </div>

                <div className="cursor-pointer" onClick={() => navigate(`/patients/${patient.id}`)}>
                  <h3 className="text-xl font-bold text-brand-navy dark:text-dark-text group-hover:text-blue-600 transition-colors">
                    {patient.name?.given?.join(' ')} {patient.name?.family}
                  </h3>
                  
                  <div className="flex items-center space-x-2 mt-2">
                    <span className={`px-2 py-0.5 text-[10px] font-bold uppercase rounded-sm ${getGenderColor(patient.gender)}`}>
                      {patient.gender}
                    </span>
                    {patient.mrn && (
                      <span className="px-2 py-0.5 text-[10px] font-bold uppercase bg-gray-100 dark:bg-dark-bg text-gray-600 dark:text-dark-muted rounded-sm">
                        {t('patients.mrn')}: {patient.mrn}
                      </span>
                    )}
                  </div>

                  <div className="mt-6 space-y-3">
                    <div className="flex items-center text-sm text-gray-500 dark:text-dark-muted">
                      <Calendar className="w-4 h-4 mr-2 text-gray-400" />
                      <span>
                        {t('patients.born')}: {patient.birth_date || 'Unknown'} 
                        { patient.birth_date && (
                          <span className="ml-1 text-gray-400 font-medium">
                            ({formatAge(patient.birth_date)})
                          </span>
                        )}
                      </span>
                    </div>
                    <div className="flex items-center text-sm text-gray-500 dark:text-dark-muted">
                      <Fingerprint className="w-4 h-4 mr-2 text-gray-400" />
                      <span className="truncate">ID: {patient.id.substring(0, 8)}...</span>
                    </div>
                  </div>
                </div>
              </div>

              <div className="px-6 py-4 bg-gray-50/50 dark:bg-dark-border/20 border-t border-gray-50 dark:border-dark-border flex items-center justify-between">
                {linkMode ? (
                  <button
                    onClick={() => handleLink(patient.id)}
                    disabled={linkingId === patient.id}
                    className="text-xs font-bold text-blue-600 dark:text-blue-400 uppercase tracking-wider flex items-center hover:underline disabled:opacity-50"
                  >
                    <Link2 className="w-3.5 h-3.5 mr-1.5" />
                    {linkingId === patient.id ? t('common.saving') : t('patients.link_record')}
                  </button>
                ) : (
                  <button 
                    onClick={() => navigate(`/patients/${patient.id}`)}
                    className="text-xs font-bold text-blue-600 dark:text-blue-400 uppercase tracking-wider flex items-center hover:underline"
                  >
                    {t('patients.view_profile')}
                    <ChevronRight className="w-3 h-3 ml-1" />
                  </button>
                )}
                <div className="flex -space-x-2">
                  <div className="w-6 h-6 rounded-full bg-blue-500 border-2 border-white dark:border-dark-surface flex items-center justify-center text-[10px] text-white font-bold">DR</div>
                  <div className="w-6 h-6 rounded-full bg-green-500 border-2 border-white dark:border-dark-surface flex items-center justify-center text-[10px] text-white font-bold">NS</div>
                </div>
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="flex flex-col items-center justify-center py-20 bg-gray-50 dark:bg-dark-bg/30 rounded-3xl border-2 border-dashed border-gray-200 dark:border-dark-border">
          <div className="w-16 h-16 bg-white dark:bg-dark-surface rounded-full flex items-center justify-center shadow-xs mb-4">
            <Users className="w-8 h-8 text-gray-400" />
          </div>
          <h3 className="text-lg font-bold text-gray-900 dark:text-dark-text">
            {linkMode && !searchTerm ? t('patients.link_empty_title') : t('patients.no_patients')}
          </h3>
          <p className="text-gray-500 mt-1 mb-6 text-center max-w-xs">
            {searchTerm
              ? t('patients.no_results', { term: searchTerm })
              : linkMode
                ? t('patients.link_empty')
                : t('patients.start_adding')}
          </p>
          <button 
            onClick={() => searchTerm ? setSearchTerm('') : handleOpenModal()} 
            className="px-8 py-2.5 bg-blue-600 text-white rounded-xl font-bold hover:bg-blue-700 transition-all shadow-lg shadow-blue-200/50 dark:shadow-none active:scale-95"
          >
            {searchTerm ? t('common.reset') : t('patients.add_first')}
          </button>
        </div>
      )}

      {/* Patient multi-step create/edit wizard */}
      <PatientFormWizard
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        patient={editingPatient}
        onSaved={handleWizardSaved}
      />
    </div>
  );
}

export default Patients;
