import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ShieldAlert, Plus, ListTree, LayoutGrid, List } from 'lucide-react';
import {
  getPatientAllergies,
  deletePatientAllergy,
  AllergyIntolerance,
} from '../../services/allergyService';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import AllergyCard from '../../components/allergies/AllergyCard';
import { AllergyModal } from '../../components/patients/AllergyModal';
import { LoadingState } from '../../components/ui/LoadingState';
import { ListSurface } from '../../components/shared/ListSurface';
import { ListRow } from '../../components/shared/ListRow';
import { NoPatientState } from '../../components/ui/NoPatientState';
import { PageHeader } from '../../components/ui/PageHeader';
import { StickyToolbar } from '../../components/ui/StickyToolbar';
import { useCreateIntent } from '../../hooks/useCreateIntent';
import { toast } from 'react-toastify';
import { apiDetail } from '../../api/axios';

/**
 * Patient-scoped allergy list page. Mirrors `MedicationList`: status filter,
 * grid/list view toggle, catalog shortcut, add button, active/resolved
 * sectioning. Replaces the cross-patient `/alerts` page.
 */
function AllergyList() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { currentPatient } = usePatientStore();
  const showConfirmation = useUIStore(state => state.showConfirmation);

  const [allergies, setAllergies] = useState<AllergyIntolerance[]>([]);
  const [loading, setLoading] = useState(true);
  const searchTerm = useUIStore(state => state.pageSearchTerm);
  const setSearchTerm = useUIStore(state => state.setPageSearchTerm);
  const setIsPageSearchSupported = useUIStore(state => state.setIsPageSearchSupported);
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [viewMode, setViewMode] = useState<'grid' | 'list'>('grid');

  const [isModalOpen, setIsModalOpen] = useState(false);
  const [selectedAllergy, setSelectedAllergy] = useState<AllergyIntolerance | undefined>(undefined);

  // Open the create modal automatically when arrived via ?new=allergy
  useCreateIntent(() => {
    setSelectedAllergy(undefined);
    setIsModalOpen(true);
  }, 'allergy');

  const fetchAllergies = async () => {
    if (!currentPatient?.id) return;
    setLoading(true);
    try {
      const data = await getPatientAllergies(currentPatient.id);
      setAllergies(data);
    } catch (error) {
      console.error('Failed to fetch patient allergies:', error);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchAllergies();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentPatient?.id]);

  useEffect(() => {
    setIsPageSearchSupported(true);
    return () => {
      setIsPageSearchSupported(false);
      setSearchTerm('');
    };
  }, [setIsPageSearchSupported, setSearchTerm]);

  const handleDelete = (a: AllergyIntolerance) => {
    showConfirmation({
      title: t('allergies.remove_title'),
      message: t('allergies.remove_confirm', { name: a.code.text }),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deletePatientAllergy(a.id);
          fetchAllergies();
        } catch (err) {
          toast.error(apiDetail(err) || t('allergies.remove_failed'));
        }
      },
    });
  };

  const filteredAllergies = allergies.filter(a => {
    const matchesSearch =
      a.code.text.toLowerCase().includes(searchTerm.toLowerCase()) ||
      (a.note ?? '').toLowerCase().includes(searchTerm.toLowerCase()) ||
      (a.category ?? '').toLowerCase().includes(searchTerm.toLowerCase());
    const matchesStatus =
      statusFilter === 'all' || (a.clinical_status ?? '').toLowerCase() === statusFilter.toLowerCase();
    return matchesSearch && matchesStatus;
  });

  const activeAllergies = filteredAllergies.filter(
    a => (a.clinical_status ?? '').toUpperCase() === 'ACTIVE',
  );
  const otherAllergies = filteredAllergies.filter(
    a => (a.clinical_status ?? '').toUpperCase() !== 'ACTIVE',
  );

  if (!currentPatient) {
    return <NoPatientState icon={ShieldAlert} contextKey="allergies" />;
  }

  return (
    <div className="w-full min-w-0 max-w-7xl mx-auto space-y-8 pb-20">
      <PageHeader
        title={t('common.allergies')}
        subtitle={t('allergies.patient_allergies_for', {
          defaultValue: 'Allergies for {{name}}',
          name: `${currentPatient.name?.given?.join(' ') ?? ''} ${currentPatient.name?.family ?? ''}`.trim(),
        })}
        icon={<ShieldAlert className="size-5" />}
        breadcrumbs={[]}
      />

      <StickyToolbar
        center={
          <div className="flex min-w-0 max-w-full flex-wrap items-center gap-2 sm:gap-3">
            <div className="flex min-w-0 max-w-full flex-wrap items-center bg-gray-100 dark:bg-dark-bg/50 p-1 rounded-2xl border border-gray-100 dark:border-dark-border">
              {['all', 'active', 'inactive', 'resolved'].map(s => (
                <button
                  key={s}
                  type="button"
                  aria-pressed={statusFilter === s}
                  onClick={() => setStatusFilter(s)}
                  className={`px-2.5 sm:px-4 py-1.5 rounded-xl text-[10px] font-black uppercase tracking-widest transition-all ${statusFilter === s ? 'bg-white dark:bg-dark-surface text-blue-600 shadow-md' : 'text-gray-400 hover:text-gray-600'}`}
                >
                  {s}
                </button>
              ))}
            </div>

            <div className="flex shrink-0 items-center bg-gray-100 dark:bg-dark-bg/50 p-1 rounded-2xl border border-gray-100 dark:border-dark-border">
              <button
                type="button"
                onClick={() => setViewMode('grid')}
                className={`p-1.5 rounded-xl transition-all ${viewMode === 'grid' ? 'bg-white dark:bg-dark-surface text-blue-600 shadow-md' : 'text-gray-400'}`}
                aria-label={t('common.grid_view')}
                aria-pressed={viewMode === 'grid'}
              >
                <LayoutGrid className="w-4 h-4" aria-hidden="true" />
              </button>
              <button
                type="button"
                onClick={() => setViewMode('list')}
                className={`p-1.5 rounded-xl transition-all ${viewMode === 'list' ? 'bg-white dark:bg-dark-surface text-blue-600 shadow-md' : 'text-gray-400'}`}
                aria-label={t('common.list_view')}
                aria-pressed={viewMode === 'list'}
              >
                <List className="w-4 h-4" aria-hidden="true" />
              </button>
            </div>
          </div>
        }
        actions={
          <>
            <button
              type="button"
              onClick={() => navigate('/catalogs?type=allergy')}
              className="flex max-w-full shrink-0 items-center space-x-2 whitespace-nowrap px-4 py-2.5 sm:px-6 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border text-brand-navy dark:text-dark-text rounded-xl font-bold text-sm hover:bg-gray-50 transition-all shadow-xs active:scale-95"
            >
              <ListTree className="w-5 h-5 text-blue-500" aria-hidden="true" />
              <span className="sr-only sm:not-sr-only">{t('allergies.open_catalog', 'Open Catalog')}</span>
            </button>
            <button
              type="button"
              onClick={() => {
                setSelectedAllergy(undefined);
                setIsModalOpen(true);
              }}
              className="flex max-w-full shrink-0 items-center space-x-2 whitespace-nowrap px-4 py-2.5 sm:px-8 bg-rose-600 text-white rounded-xl font-bold text-sm hover:bg-rose-700 transition-all shadow-lg shadow-rose-200/50 dark:shadow-none active:scale-95"
            >
              <Plus className="w-5 h-5" aria-hidden="true" />
              <span className="sr-only sm:not-sr-only">{t('allergies.add_allergy', 'Add Allergy')}</span>
            </button>
          </>
        }
      />

      {loading ? (
        <LoadingState variant="section" />
      ) : filteredAllergies.length > 0 ? (
        <div className="space-y-12">
          {activeAllergies.length > 0 && (
            <div className="space-y-6">
              <div className="flex items-center space-x-4">
                <div className="h-px flex-1 bg-gray-100 dark:bg-dark-border"></div>
                <h2 className="min-w-0 break-words text-center text-[10px] font-black text-gray-400 dark:text-dark-muted uppercase tracking-[0.3em]">
                  {t('allergies.active_allergies', 'Active allergies')}
                </h2>
                <div className="h-px flex-1 bg-gray-100 dark:bg-dark-border"></div>
              </div>
              {viewMode === 'grid' ? (
                <div className="grid grid-cols-1 gap-6 md:grid-cols-2 xl:grid-cols-3">
                  {activeAllergies.map(a => (
                    <AllergyCard key={a.id} allergy={a} onEdit={() => { setSelectedAllergy(a); setIsModalOpen(true); }} onDelete={() => handleDelete(a)} compact={false} />
                  ))}
                </div>
              ) : (
                <ListSurface>
                  {activeAllergies.map(a => (
                    <ListRow key={a.id} bare>
                      <AllergyCard allergy={a} onEdit={() => { setSelectedAllergy(a); setIsModalOpen(true); }} onDelete={() => handleDelete(a)} compact={true} />
                    </ListRow>
                  ))}
                </ListSurface>
              )}
            </div>
          )}

          {otherAllergies.length > 0 && (
            <div className="space-y-6">
              <div className="flex items-center space-x-4">
                <div className="h-px flex-1 bg-gray-100 dark:bg-dark-border"></div>
                <h2 className="min-w-0 break-words text-center text-[10px] font-black text-gray-400 dark:text-dark-muted uppercase tracking-[0.3em]">
                  {t('allergies.resolved_history', 'Resolved / inactive')}
                </h2>
                <div className="h-px flex-1 bg-gray-100 dark:bg-dark-border"></div>
              </div>
              {viewMode === 'grid' ? (
                <div className="grid grid-cols-1 gap-6 md:grid-cols-2 xl:grid-cols-3">
                  {otherAllergies.map(a => (
                    <AllergyCard key={a.id} allergy={a} onEdit={() => { setSelectedAllergy(a); setIsModalOpen(true); }} onDelete={() => handleDelete(a)} compact={false} />
                  ))}
                </div>
              ) : (
                <ListSurface>
                  {otherAllergies.map(a => (
                    <ListRow key={a.id} bare>
                      <AllergyCard allergy={a} onEdit={() => { setSelectedAllergy(a); setIsModalOpen(true); }} onDelete={() => handleDelete(a)} compact={true} />
                    </ListRow>
                  ))}
                </ListSurface>
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="py-32 text-center bg-gray-50/30 dark:bg-dark-bg/20 rounded-[3rem] border-4 border-dashed border-gray-100 dark:border-dark-border">
          <ShieldAlert className="w-16 h-16 text-gray-200 mx-auto mb-6" />
          <h2 className="text-lg font-bold text-gray-500">
            {t('allergies.no_allergies_found', 'No allergies found')}
          </h2>
          <p className="text-gray-400 text-sm mt-2">
            {t('allergies.try_adjusting_filters', 'Try adjusting filters or add a new allergy.')}
          </p>
        </div>
      )}

      <AllergyModal
        isOpen={isModalOpen}
        onClose={() => {
          setIsModalOpen(false);
          setSelectedAllergy(undefined);
        }}
        patientId={currentPatient.id}
        allergy={selectedAllergy}
        onSuccess={fetchAllergies}
      />
    </div>
  );
}

export default AllergyList;
