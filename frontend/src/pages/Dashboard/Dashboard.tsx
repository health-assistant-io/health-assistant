import { useEffect, useState, useCallback, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Responsive, WidthProvider } from 'react-grid-layout/legacy';  // # gate-allow: *, package subpath
import { useDashboardStore } from '../../store/slices/dashboardSlice';
import { usePatientStore } from '../../store/slices/patientSlice';
import { useChartStore } from '../../store/slices/chartSlice';
import { getDashboardData, getBiomarkerTrends, getDashboardBiomarkerTrends, getCachedDashboardData, getCachedBiomarkerTrends } from '../../services/analyticsService';
import { getPatientMedications } from '../../services/medicationService';
import { getPatientAllergies } from '../../services/allergyService';
import { getExaminations } from '../../services/examinationService';
import { getPatientEvents } from '../../services/clinicalEventService';
import { getPatient } from '../../services/patientService';
import { 
  createPatientLayout, 
  updatePatientLayout,
  getPatientLayouts,
  deletePatientLayout
} from '../../services/dashboardLayoutService';
import { LoadingState } from '../../components/ui/LoadingState';
import { NoPatientState } from '../../components/ui/NoPatientState';
import { Settings, Plus, Save, ChevronDown, Trash2, Copy, LayoutTemplate, Edit2, Star, Zap } from 'lucide-react';
import {
  getCardDefinition,
  resolveCardComponent,
  resolveDefaultConfig,
  resolveDefaultLayout,
  ADDABLE_CARDS,
} from '../../components/dashboard/cardRegistry';
import { getBestIcon } from '../../components/dashboard';
import { PageHeader } from '../../components/ui/PageHeader';
import { StickyToolbar } from '../../components/ui/StickyToolbar';
import { Modal } from '../../components/ui/Modal';
import { useUIStore } from '../../store/slices/uiSlice';
import { toast } from 'react-toastify';
import { apiDetail } from '../../api/axios';

const ResponsiveGridLayout = WidthProvider(Responsive);

const DEFAULT_BIOMARKERS = ['Blood Pressure', 'Heart Rate', 'Body Temp', 'Blood Sugar'];

const DEFAULT_LAYOUT_CONFIG = {
  lg: [
    { i: 'bp', x: 0, y: 0, w: 3, h: 2 },
    { i: 'hr', x: 3, y: 0, w: 3, h: 2 },
    { i: 'temp', x: 6, y: 0, w: 3, h: 2 },
    { i: 'sugar', x: 9, y: 0, w: 3, h: 2 },
    { i: 'calendar', x: 0, y: 2, w: 8, h: 5 },
    { i: 'alerts', x: 8, y: 2, w: 4, h: 5 },
    { i: 'trends', x: 0, y: 7, w: 8, h: 4 },
    { i: 'docs', x: 8, y: 7, w: 4, h: 4 },
    { i: 'labs', x: 0, y: 11, w: 12, h: 5 }
  ],
  md: [
    { i: 'bp', x: 0, y: 0, w: 5, h: 2 },
    { i: 'hr', x: 5, y: 0, w: 5, h: 2 },
    { i: 'temp', x: 0, y: 2, w: 5, h: 2 },
    { i: 'sugar', x: 5, y: 2, w: 5, h: 2 },
    { i: 'calendar', x: 0, y: 4, w: 10, h: 5 },
    { i: 'alerts', x: 0, y: 9, w: 10, h: 4 },
    { i: 'trends', x: 0, y: 13, w: 10, h: 4 },
    { i: 'docs', x: 0, y: 17, w: 10, h: 4 },
    { i: 'labs', x: 0, y: 21, w: 10, h: 5 }
  ],
  sm: [
    { i: 'bp', x: 0, y: 0, w: 3, h: 2 },
    { i: 'hr', x: 3, y: 0, w: 3, h: 2 },
    { i: 'temp', x: 0, y: 2, w: 3, h: 2 },
    { i: 'sugar', x: 3, y: 2, w: 3, h: 2 },
    { i: 'calendar', x: 0, y: 4, w: 6, h: 5 },
    { i: 'alerts', x: 0, y: 9, w: 6, h: 4 },
    { i: 'trends', x: 0, y: 13, w: 6, h: 4 },
    { i: 'docs', x: 0, y: 17, w: 6, h: 4 },
    { i: 'labs', x: 0, y: 21, w: 6, h: 5 }
  ],
  xs: [
    { i: 'bp', x: 0, y: 0, w: 4, h: 2 },
    { i: 'hr', x: 0, y: 2, w: 4, h: 2 },
    { i: 'temp', x: 0, y: 4, w: 4, h: 2 },
    { i: 'sugar', x: 0, y: 6, w: 4, h: 2 },
    { i: 'calendar', x: 0, y: 8, w: 4, h: 5 },
    { i: 'alerts', x: 0, y: 13, w: 4, h: 4 },
    { i: 'trends', x: 0, y: 17, w: 4, h: 4 },
    { i: 'docs', x: 0, y: 21, w: 4, h: 4 },
    { i: 'labs', x: 0, y: 25, w: 4, h: 5 }
  ],
  xxs: [
    { i: 'bp', x: 0, y: 0, w: 2, h: 2 },
    { i: 'hr', x: 0, y: 2, w: 2, h: 2 },
    { i: 'temp', x: 0, y: 4, w: 2, h: 2 },
    { i: 'sugar', x: 0, y: 6, w: 2, h: 2 },
    { i: 'calendar', x: 0, y: 8, w: 2, h: 5 },
    { i: 'alerts', x: 0, y: 13, w: 2, h: 4 },
    { i: 'trends', x: 0, y: 17, w: 2, h: 4 },
    { i: 'docs', x: 0, y: 21, w: 2, h: 4 },
    { i: 'labs', x: 0, y: 25, w: 2, h: 5 }
  ]
};

const DEFAULT_CARDS = [
  { id: 'bp', type: 'biomarker', config: { biomarker: 'Systolic blood pressure', icon: 'Activity' } },
  { id: 'hr', type: 'biomarker', config: { biomarker: 'Heart rate', icon: 'Heart' } },
  { id: 'temp', type: 'biomarker', config: { biomarker: 'Body temperature', icon: 'Thermometer' } },
  { id: 'sugar', type: 'biomarker', config: { biomarker: 'Glucose', icon: 'Droplets' } },
  { id: 'calendar', type: 'health_calendar', config: { viewType: 'timeline', timelineDays: 3, categories: ['medications', 'allergies', 'examinations'] } },
  { id: 'alerts', type: 'allergy_alerts', config: {} },
  { id: 'trends', type: 'trends', config: { biomarker: 'Total Cholesterol' } },
  { id: 'docs', type: 'latest_documents', config: { viewMode: 'list' } },
  { id: 'labs', type: 'labs', config: {} },
];

interface BiomarkerOption {
  id: string | null;
  slug: string;
  name: string;
}


const generateSmartLayout = (
  type: string,
  data: {
    availableBiomarkers: BiomarkerOption[],
    medications: any[],
    allergies: any[],
    examinations: any[],
    clinicalEvents: any[],
    latestImaging: any[],
    latestLabs: any[],
    recentDocuments: any[]
  }
) => {
  const cards: any[] = [];
  const addCard = (cardType: string, config: any) => {
    // Generate simple ID like string
    cards.push({ id: `smart-${cards.length}-${Math.random().toString(36).substr(2, 5)}`, type: cardType, config });
  };

  const hasMeds = data.medications?.length > 0;
  const hasAllergies = data.allergies?.length > 0;
  const hasExams = data.examinations?.length > 0;
  const hasEvents = data.clinicalEvents?.length > 0;
  const hasImaging = data.latestImaging?.length > 0;
  const hasLabs = data.latestLabs?.length > 0;
  const hasDocs = data.recentDocuments?.length > 0;

  const getTopBiomarkers = (count: number) => {
    // try to get BP, HR, Temp, Sugar first, fallback to others
    const preferred = ['systolic-blood-pressure', 'heart-rate', 'body-temperature', 'glucose'];
    const selected: BiomarkerOption[] = [];
    for (const pref of preferred) {
      if (selected.length >= count) break;
      const found = data.availableBiomarkers.find(b => b.slug === pref);
      if (found && !selected.find(s => s.slug === found.slug)) selected.push(found);
    }
    for (const b of data.availableBiomarkers) {
      if (selected.length >= count) break;
      if (!selected.find(s => s.slug === b.slug)) selected.push(b);
    }
    return selected;
  };

  if (type === 'vitals') {
    const bioCards = getTopBiomarkers(4);
    bioCards.forEach(b => addCard('biomarker', { biomarker: b.slug, icon: 'Activity' }));
    if (bioCards.length > 0) addCard('trends', { biomarker: bioCards[0].slug });
  } else if (type === 'clinical') {
    if (hasLabs) addCard('labs', {});
    if (hasImaging) addCard('imaging', {});
    if (hasExams) addCard('examination', {});
    if (hasDocs) addCard('latest_documents', { viewMode: 'list' });
    if (hasMeds || hasAllergies) addCard('allergy_alerts', {});
  } else if (type === 'compact') {
    // compact overview
    const bioCards = getTopBiomarkers(2);
    bioCards.forEach(b => addCard('biomarker', { biomarker: b.slug, icon: 'Activity' }));
    if (hasMeds || hasExams || hasEvents) addCard('health_calendar', { viewType: 'classic', fitToContainer: true, compactMode: true, hideHeader: true, timelineDays: 3, categories: ['medications', 'allergies', 'examinations'] });
    if (bioCards.length > 0) addCard('trends', { biomarker: bioCards[0].slug });
    if (hasAllergies) addCard('allergy_alerts', {});
    if (hasLabs) addCard('labs', {});
  } else {
    // overview
    const bioCards = getTopBiomarkers(4);
    bioCards.forEach(b => addCard('biomarker', { biomarker: b.slug, icon: 'Activity' }));
    if (hasMeds || hasExams || hasEvents) addCard('health_calendar', { viewType: 'timeline', timelineDays: 3, categories: ['medications', 'allergies', 'examinations'] });
    if (hasAllergies) addCard('allergy_alerts', {});
    if (bioCards.length > 0) addCard('trends', { biomarker: bioCards[0].slug });
    if (hasDocs) addCard('latest_documents', { viewMode: 'list' });
    if (hasLabs) addCard('labs', {});
  }

  // Fallback if no data
  if (cards.length === 0) {
    addCard('biomarker', { biomarker: 'heart-rate', icon: 'Heart' });
  }

  const newLayout: any = { lg: [], md: [], sm: [], xs: [], xxs: [] };
  const colsFor: Record<string, number> = { lg: 12, md: 10, sm: 6, xs: 4, xxs: 2 };
  
  // Smart Grid Packing Algorithm (Left-to-Right, Top-to-Bottom)
  Object.keys(newLayout).forEach(bp => {
    const cols = colsFor[bp];
    let currentX = 0;
    let currentY = 0;
    let rowMaxH = 0;

    cards.forEach((c) => {
      let { w, h } = resolveDefaultLayout(c.type);
      
      if (type === 'compact') {
         if (c.type === 'trends') { w = 4; h = 3; }
         if (c.type === 'health_calendar') { w = 6; h = 4; }
         if (c.type === 'labs') { h = 3; }
         if (c.type === 'latest_documents') { h = 2; }
      }
      
      const actualW = Math.min(w, cols);

      // If the card doesn't fit on the current row, wrap to the next row
      if (currentX + actualW > cols) {
        currentX = 0;
        currentY += rowMaxH;
        rowMaxH = 0;
      }

      newLayout[bp].push({ i: c.id, x: currentX, y: currentY, w: actualW, h });

      currentX += actualW;
      rowMaxH = Math.max(rowMaxH, h);
    });
  });

  return { cards, layout: newLayout };
};

function Dashboard() {
  const { t } = useTranslation();
  const { 
    setDashboardData, 
    activeLayout, 
    setActiveLayout, 
    layoutsList, 
    setLayoutsList, 
    latestExamination, 
    latestImaging, 
    latestLabs,
    recentDocuments 
  } = useDashboardStore();
  const { currentPatient, clearPatientContext } = usePatientStore();
  const { selectedBiomarker, setSelectedBiomarker } = useChartStore();
  
  const [availableBiomarkers, setAvailableBiomarkers] = useState<BiomarkerOption[]>([]);
  const [layouts, setLayouts] = useState<any>(DEFAULT_LAYOUT_CONFIG);
  const [cards, setCards] = useState<any[]>(DEFAULT_CARDS);
  const [cardsData, setCardsData] = useState<Record<string, any>>({});
  const [medications, setMedications] = useState<any[]>([]);
  const [allergies, setAllergies] = useState<any[]>([]);
  const [examinations, setExaminations] = useState<any[]>([]);
  const [clinicalEvents, setClinicalEvents] = useState<any[]>([]);
  const [isEditMode, setIsEditMode] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [isLayoutMenuOpen, setIsLayoutMenuOpen] = useState(false);
  const [isAddCardMenuOpen, setIsAddCardMenuOpen] = useState(false);
  const [layoutNameDialog, setLayoutNameDialog] = useState<{ mode: 'create' | 'duplicate' | 'rename'; value: string } | null>(null);
  const [layoutDialogBusy, setLayoutDialogBusy] = useState(false);
  const showConfirmation = useUIStore((state) => state.showConfirmation);
  const layoutMenuRef = useRef<HTMLDivElement>(null);
  const addCardMenuRef = useRef<HTMLDivElement>(null);

  // Close the layout + add-card dropdowns when clicking outside them.
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (layoutMenuRef.current && !layoutMenuRef.current.contains(event.target as Node)) {
        setIsLayoutMenuOpen(false);
      }
      if (addCardMenuRef.current && !addCardMenuRef.current.contains(event.target as Node)) {
        setIsAddCardMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const [patientValidated, setPatientValidated] = useState(false);

  useEffect(() => {
    if (!currentPatient?.id) {
      setPatientValidated(true);
      return;
    }

    let cancelled = false;
    setPatientValidated(false);
    getPatient(currentPatient.id)
      .then(() => {
        if (!cancelled) setPatientValidated(true);
      })
      .catch((err: unknown) => {
        const status = (err as { response?: { status?: number } })?.response?.status;
        if (!cancelled && (status === 404 || status === 403 || status === 400)) {
          // The persisted selection outlived the record (DB reset, deletion,
          // or a different tenant). Drop it instead of firing 404s at every
          // dashboard endpoint.
          clearPatientContext();
        }
        if (!cancelled) setPatientValidated(true);
      });

    return () => {
      cancelled = true;
    };
  }, [currentPatient?.id, clearPatientContext]);

  const loadAllCardData = useCallback(async () => {
    if (!currentPatient?.id || !patientValidated) return;
    try {
      const biomarkerCards = cards.filter(c =>
        c.type === 'biomarker' || c.type === 'trends' || c.type === 'labs' ||
        c.type === 'range_gauge' || c.type === 'multi_biomarker_comparison' || c.type === 'health_summary'
      );

      const specificSlugs = new Set<string>();
      let fetchAll = false;

      biomarkerCards.forEach(c => {
        if (c.type === 'labs' || c.type === 'health_summary') {
          if (c.config.biomarkers && c.config.biomarkers.length > 0) {
            c.config.biomarkers.forEach((s: string) => specificSlugs.add(s));
          } else {
            fetchAll = true;
          }
        } else if (c.type === 'multi_biomarker_comparison') {
          if (c.config.biomarkers && c.config.biomarkers.length > 0) {
            c.config.biomarkers.forEach((s: string) => specificSlugs.add(s));
          } else {
            fetchAll = true;
          }
        } else if (c.type === 'biomarker' || c.type === 'trends' || c.type === 'range_gauge') {
          const slug = c.config.biomarker || (c.type === 'trends' ? selectedBiomarker : null);
          if (slug) specificSlugs.add(slug);
        }
      });
      
      const biomarkerCodes = fetchAll ? '' : Array.from(specificSlugs).join(',');
      
      if (!fetchAll && specificSlugs.size === 0) return;

      // Try cache first for the full trends data
      if (!biomarkerCodes) {
         const cached = await getCachedBiomarkerTrends(currentPatient.id, 'all-time');
         if (cached && cached.biomarkers) {
            setCardsData(cached.biomarkers);
         }
      }

      const data = await getDashboardBiomarkerTrends('', biomarkerCodes, currentPatient.id);
      
      if (data && data.biomarkers) {
        setCardsData(data.biomarkers);
      }
    } catch (err) {
      console.error('Failed to load card data:', err);
    }
  }, [currentPatient?.id, patientValidated, cards, selectedBiomarker]);

  const loadAvailableBiomarkers = useCallback(async () => {
    if (!currentPatient?.id || !patientValidated) return;
    try {
      if (currentPatient?.id) {
         const cached = await getCachedBiomarkerTrends(currentPatient.id, 'all-time');
         if (cached && cached.biomarkers) {
            const uniqueBiomarkers = Object.keys(cached.biomarkers).map(k => {
              const records = cached.biomarkers[k];
              return {
                id: records.length > 0 ? (records[0] as any).biomarker_id : null,
                slug: k,
                name: records.length > 0 && records[0].name ? records[0].name : k
              };
            });
            setAvailableBiomarkers(uniqueBiomarkers as any);
         }
      }

      const data = await getBiomarkerTrends('', '', 'all-time', currentPatient?.id, '1 month');
      if (data && data.biomarkers) {
        const uniqueBiomarkers = Object.keys(data.biomarkers).map(k => {
          const records = data.biomarkers[k];
          return {
            id: records.length > 0 ? (records[0] as any).biomarker_id : null,
            slug: k,
            name: records.length > 0 && records[0].name ? records[0].name : k
          };
        });
        
        const combined = [
          ...DEFAULT_BIOMARKERS.map(name => ({ id: null, slug: name.toLowerCase().replace(/\s+/g, '-'), name })),
          ...uniqueBiomarkers
        ];

        const unique = Array.from(new Map(combined.map(item => [item.slug, item])).values())
          .sort((a, b) => a.name.localeCompare(b.name));
          
        setAvailableBiomarkers(unique as any);
        
        if (!selectedBiomarker && unique.length > 0) {
           const defaultChoice = unique.find(b => b.slug.includes('cholesterol')) || unique[0];
           setSelectedBiomarker(defaultChoice.slug);
           
           setCards(prev => prev.map(c => 
             c.type === 'trends' && !c.config.biomarker 
               ? { ...c, config: { ...c.config, biomarker: defaultChoice.slug } } 
               : c
           ));
        }
      }
    } catch (err) {
      console.error(err);
    }
  }, [currentPatient?.id, patientValidated, selectedBiomarker, setSelectedBiomarker, setCards]);

  const loadDashboardData = useCallback(async () => {
    if (!currentPatient?.id || !patientValidated) return;
    
    // Attempt cache load first for instant feedback
    try {
      const cached = await getCachedDashboardData(currentPatient.id, 'last-30-days');
      if (cached) {
         setDashboardData({
           summary: {
             totalDocuments: cached.summary.total_documents,
             totalObservations: cached.summary.total_observations,
             lastUpload: cached.summary.last_upload
           },
           recentDocuments: cached.recent_documents || [],
           alerts: cached.alerts,
           latestExamination: cached.latest_examination,
           latestImaging: cached.latest_imaging || [],
           latestLabs: cached.latest_labs || []
         });
      }
    } catch (e) {
      console.warn("Dashboard cache load failed", e);
    }

    try {
      const [data, meds, allergyData, exams, events] = await Promise.all([
        getDashboardData('', currentPatient.id, 'last-30-days'),
        getPatientMedications(currentPatient.id),
        getPatientAllergies(currentPatient.id),
        getExaminations(currentPatient.id),
        getPatientEvents(currentPatient.id)
      ]);
      
      setMedications(meds);
      setAllergies(allergyData);
      setExaminations(exams);
      setClinicalEvents(events);
      const dashboardData = data as any;
      setDashboardData({
        summary: {
          totalDocuments: dashboardData.summary.total_documents,
          totalObservations: dashboardData.summary.total_observations,
          lastUpload: dashboardData.summary.last_upload
        },
        recentDocuments: dashboardData.recent_documents || [],
        alerts: dashboardData.alerts,
        latestExamination: dashboardData.latest_examination,
        latestImaging: dashboardData.latest_imaging || [],
        latestLabs: dashboardData.latest_labs || []
      });
    } catch (error) {
      console.error(error);
    }
  }, [currentPatient?.id, patientValidated, setDashboardData]);

  const loadLayout = useCallback(async () => {
    if (!currentPatient?.id || !patientValidated) {
      setIsLoading(false);
      return;
    }
    setIsLoading(true);
    try {
      const allLayouts = await getPatientLayouts(currentPatient.id);
      setLayoutsList(allLayouts);
      
      const active = allLayouts.find(l => l.is_default) || allLayouts[0];
      if (active) {
        setActiveLayout(active);
        setLayouts(active.layout_config);
        setCards(active.cards_config);
      } else {
        const newLayout = await createPatientLayout(currentPatient.id, {
          name: t('dashboard.default_layout_name'),
          is_default: true,
          layout_config: DEFAULT_LAYOUT_CONFIG,
          cards_config: DEFAULT_CARDS
        });
        setActiveLayout(newLayout);
        setLayouts(DEFAULT_LAYOUT_CONFIG);
        setCards(DEFAULT_CARDS);
        setLayoutsList([newLayout]);
      }
    } catch (err: any) {
      if (err?.response?.status === 404) {
        console.warn('Patient not found - using default layout');
        setLayouts(DEFAULT_LAYOUT_CONFIG);
        setCards(DEFAULT_CARDS);
      } else {
        console.error('Failed to load layout:', err);
        setLayouts(DEFAULT_LAYOUT_CONFIG);
        setCards(DEFAULT_CARDS);
      }
    } finally {
      setIsLoading(false);
    }
  }, [currentPatient?.id, patientValidated, setActiveLayout, setLayoutsList, t]);

  useEffect(() => {
    loadLayout();
    loadDashboardData();
    loadAvailableBiomarkers();
  }, [currentPatient?.id, loadLayout, loadDashboardData, loadAvailableBiomarkers]);

  useEffect(() => {
    loadAllCardData();
  }, [cards, currentPatient?.id, loadAllCardData]);

  const switchLayout = (layout: any) => {
    setActiveLayout(layout);
    setLayouts(layout.layout_config);
    setCards(layout.cards_config);
    setIsLayoutMenuOpen(false);
  };

  const openLayoutNameDialog = (mode: 'create' | 'duplicate' | 'rename') => {
    const value =
      mode === 'create'
        ? `${t('dashboard.create_from_template')} ${layoutsList.length + 1}`
        : mode === 'duplicate'
          ? `${activeLayout?.name || t('dashboard.your_layouts')} (Copy)`
          : activeLayout?.name || '';
    setLayoutNameDialog({ mode, value });
    setIsLayoutMenuOpen(false);
  };

  const submitLayoutNameDialog = async () => {
    if (!layoutNameDialog || !currentPatient?.id) return;
    const name = layoutNameDialog.value.trim();
    if (!name) return;
    setLayoutDialogBusy(true);
    try {
      if (layoutNameDialog.mode === 'create') {
        const newLayout = await createPatientLayout(currentPatient.id, {
          name,
          is_default: false,
          layout_config: DEFAULT_LAYOUT_CONFIG,
          cards_config: DEFAULT_CARDS,
        });
        const updatedList = await getPatientLayouts(currentPatient.id);
        setLayoutsList(updatedList);
        switchLayout(newLayout);
      } else if (layoutNameDialog.mode === 'duplicate') {
        const newLayout = await createPatientLayout(currentPatient.id, {
          name,
          is_default: false,
          layout_config: layouts,
          cards_config: cards,
        });
        const updatedList = await getPatientLayouts(currentPatient.id);
        setLayoutsList(updatedList);
        switchLayout(newLayout);
      } else if (activeLayout) {
        const updatedLayout = await updatePatientLayout(currentPatient.id, activeLayout.id, {
          name,
          layout_config: layouts,
          cards_config: cards,
        });
        const updatedList = await getPatientLayouts(currentPatient.id);
        setLayoutsList(updatedList);
        setActiveLayout(updatedLayout);
      }
      setLayoutNameDialog(null);
    } catch (err: any) {
      if (err?.response?.status === 404) {
        toast.error(t('dashboard.patient_not_found'));
      } else {
        toast.error(apiDetail(err) || t('dashboard.layout_save_failed'));
      }
    } finally {
      setLayoutDialogBusy(false);
    }
  };

  const deleteCurrentLayout = () => {
    if (!currentPatient?.id || !activeLayout || layoutsList.length <= 1) return;
    showConfirmation({
      title: t('dashboard.delete_current'),
      message: t('dashboard.delete_layout_confirm'),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deletePatientLayout(currentPatient.id, activeLayout.id);
          loadLayout();
        } catch (err: any) {
          if (err?.response?.status === 404) {
            toast.error(t('dashboard.layout_not_found'));
          } else {
            toast.error(apiDetail(err) || t('dashboard.layout_save_failed'));
          }
        }
      },
    });
  };

  const onLayoutChange = (_layout: any, allLayouts: any) => {
    setLayouts(allLayouts);
  };


  const setDefaultLayout = async (layoutId: string) => {
    if (!currentPatient?.id) return;
    try {
      await updatePatientLayout(currentPatient.id, layoutId, { is_default: true });
      const updatedList = await getPatientLayouts(currentPatient.id);
      setLayoutsList(updatedList);
      const newActive = updatedList.find(l => l.id === activeLayout?.id);
      if (newActive) setActiveLayout(newActive);
    } catch (err) {
      console.error('Failed to set default layout', err);
    }
  };

  const generateAndSaveSmartLayout = async (type: string) => {
    if (!currentPatient?.id) return;
    try {

      // Calculate layout based on current data
      const { cards: newCards, layout: newLayout } = generateSmartLayout(type, {
        availableBiomarkers,
        medications,
        allergies,
        examinations,
        clinicalEvents,
        latestImaging,
        latestLabs,
        recentDocuments
      });

      // Save to backend as a NORMAL editable layout
      const savedLayout = await createPatientLayout(currentPatient.id, {
        name: `${t('dashboard.smart_overview_name', { defaultValue: 'Smart Overview' })} (${type})`,
        is_default: false,
        layout_config: newLayout,
        cards_config: newCards
      });
      
      const updatedList = await getPatientLayouts(currentPatient.id);
      setLayoutsList(updatedList);
      switchLayout(savedLayout);
    } catch (err: any) {
      toast.error(apiDetail(err) || t('dashboard.layout_save_failed'));
    }
  };

  const saveCurrentLayout = async () => {
    if (!currentPatient?.id || !activeLayout) return;
    try {
      await updatePatientLayout(currentPatient.id, activeLayout.id, {
        layout_config: layouts,
        cards_config: cards
      });
      setIsEditMode(false);
    } catch (err: any) {
      if (err?.response?.status === 404) {
        toast.error(t('dashboard.patient_not_found'));
      } else {
        toast.error(apiDetail(err) || t('dashboard.layout_save_failed'));
      }
    }
  };

  const addCard = (type: string) => {
    const def = getCardDefinition(type);
    if (!def) return;

    const id = `card-${Date.now()}`;
    const firstBiomarker = availableBiomarkers[0];
    const defaultBiomarker = typeof firstBiomarker === 'object'
      ? (firstBiomarker as any).slug
      : (firstBiomarker || 'glucose');
    const biomarkerLabel = typeof firstBiomarker === 'object'
      ? (firstBiomarker as any).name
      : (firstBiomarker || 'Glucose');

    const config = resolveDefaultConfig(type, { defaultBiomarker, biomarkerLabel });
    const resolvedType = def.aliases?.includes(type) ? def.type : type;
    const newCard = { id, type: resolvedType, config };
    setCards([...cards, newCard]);

    const { w, h } = resolveDefaultLayout(type);
    const newLayout = { ...layouts };
    const colsFor: Record<string, number> = { lg: 12, md: 10, sm: 6, xs: 4, xxs: 2 };
    Object.keys(newLayout).forEach(breakpoint => {
      const cols = colsFor[breakpoint] ?? 6;
      newLayout[breakpoint] = [
        ...newLayout[breakpoint],
        { i: id, x: 0, y: Infinity, w: Math.min(w, cols), h }
      ];
    });
    setLayouts(newLayout);
    setIsAddCardMenuOpen(false);
  };

  const removeCard = (id: string) => {
    setCards(cards.filter(c => c.id !== id));
    const newLayout = { ...layouts };
    Object.keys(newLayout).forEach(breakpoint => {
      newLayout[breakpoint] = newLayout[breakpoint].filter((l: any) => l.i !== id);
    });
    setLayouts(newLayout);
  };

  const updateCardConfig = (id: string, newConfig: any) => {
    const oldCard = cards.find(c => c.id === id);
    if (oldCard && oldCard.config.biomarker !== newConfig.biomarker && oldCard.config.icon === newConfig.icon) {
      newConfig.icon = getBestIcon(newConfig.biomarker);
    }
    setCards(cards.map(c => c.id === id ? { ...c, config: newConfig } : c));
  };

  const resolveExtraProps = (type: string, card: any, cardData: any): Record<string, any> => {
    switch (type) {
      case 'biomarker':
      case 'range_gauge':
        return { availableBiomarkers };
      case 'trends':
        return {
          selectedBiomarker: card.config.biomarker || selectedBiomarker,
          setSelectedBiomarker: (val: string) => updateCardConfig(card.id, { ...card.config, biomarker: val }),
          trendsData: cardData,
          mockTrends: [],
          availableBiomarkers,
        };
      case 'multi_biomarker_comparison':
        return { trendsData: cardsData, availableBiomarkers };
      case 'health_summary':
        return { trendsData: cardsData, data: latestExamination };
      case 'labs':
        return { data: latestLabs, trendsData: cardsData, documents: recentDocuments, availableBiomarkers };
      case 'imaging':
        return { data: latestImaging };
      case 'latest_documents':
        return { data: recentDocuments };
      case 'examination':
        return { data: latestExamination, documents: recentDocuments };
      case 'health_calendar':
      case 'medication_calendar':
        return { medications, allergies, examinations, clinicalEvents };
      case 'allergy_alerts':
        return { data: allergies };
      default:
        return {};
    }
  };

  const renderCard = (card: any) => {
    const cardBiomarker = card.config.biomarker || (card.type === 'trends' ? selectedBiomarker : '');

    let cardData = undefined;
    if (cardBiomarker) {
      const keys = Object.keys(cardsData);
      const exactKey = keys.find(k => k === cardBiomarker);
      const lowerKey = keys.find(k => k.toLowerCase() === cardBiomarker.toLowerCase());
      const slugKey = keys.find(k => k === cardBiomarker.toLowerCase().replace(/\s+/g, '-'));
      const keyToUse = exactKey || lowerKey || slugKey;
      if (keyToUse) cardData = cardsData[keyToUse];
    }

    const Component = resolveCardComponent(card.type);
    if (!Component) return <div key={card.id}>Unknown Card Type</div>;

    const baseProps = {
      id: card.id,
      config: card.config,
      isEditMode,
      onRemove: removeCard,
      onUpdateConfig: updateCardConfig,
      data: cardData,
    };

    return <Component key={card.id} {...baseProps} {...resolveExtraProps(card.type, card, cardData)} />;
  };

  if (!currentPatient) {
    return <NoPatientState contextKey="dashboard" />;
  }

  if (isLoading) {
    return <LoadingState variant="section" showText={true} message={t('dashboard.assembling_metrics')} />;
  }

  return (
    <div className="w-full max-w-7xl mx-auto pb-20">
      <PageHeader
        title={t('dashboard.title')}
        subtitle={currentPatient ? `${currentPatient.name?.given?.join(' ')} ${currentPatient.name?.family}` : t('dashboard.all_patients')}
        icon={<img src="/icon.png" className="w-6 h-6" alt="Dashboard" />}
      />

      <StickyToolbar
        details={
          <div ref={layoutMenuRef} className="relative w-full sm:w-auto">
            <button 
              onClick={() => setIsLayoutMenuOpen(!isLayoutMenuOpen)}
              className="w-full sm:w-auto flex items-center justify-between sm:justify-start space-x-2 px-4 py-2.5 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-xl shadow-xs hover:bg-gray-50 dark:hover:bg-dark-bg transition-all active:scale-95"
            >
              <span className="text-sm font-bold text-gray-700 dark:text-dark-text truncate">{activeLayout?.name || t('dashboard.loading_layout')} </span>
              <ChevronDown className={`w-4 h-4 text-muted-fg transition-transform ${isLayoutMenuOpen ? 'rotate-180' : ''}`} />
            </button>
            
            {isLayoutMenuOpen && (
              <div className="absolute left-0 mt-2 w-56 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border rounded-xl shadow-xl z-50 py-2">
                <div className="px-4 py-2 border-b border-gray-50 dark:border-dark-border">
                  <p className="text-[10px] font-bold text-muted-fg dark:text-dark-muted uppercase tracking-wider">{t('dashboard.your_layouts')}</p>
                </div>
                {layoutsList.map((l) => (
                  <div key={l.id} className={`flex items-center justify-between w-full px-4 py-2 text-sm transition-colors ${activeLayout?.id === l.id ? 'bg-blue-50 dark:bg-blue-900/20 text-blue-600 dark:text-blue-400 font-semibold' : 'text-gray-700 dark:text-dark-text hover:bg-gray-50 dark:hover:bg-dark-border'}`}>
                    <button
                      onClick={() => switchLayout(l)}
                      className="flex-1 text-left truncate"
                    >
                      {l.name} 
                    </button>
                    <button 
                      onClick={(e) => { e.stopPropagation(); setDefaultLayout(l.id); }}
                      className={`ml-2 p-1 rounded-md transition-colors ${l.is_default ? 'text-yellow-700 dark:text-yellow-400 hover:text-yellow-500' : 'text-muted-fg hover:text-fg dark:text-dark-muted dark:hover:text-gray-300'}`}
                      title={l.is_default ? t('dashboard.default_label') : t('dashboard.set_as_default')}
                    >
                      <Star className={`w-4 h-4 ${l.is_default ? 'fill-current' : ''}`} />
                    </button>
                  </div>
                ))}
                <div className="border-t border-gray-50 dark:border-dark-border mt-2 pt-2">
                  <button 
                    onClick={() => generateAndSaveSmartLayout('overview')}
                    className="w-full text-left px-4 py-2 text-sm text-amber-700 dark:text-amber-400 hover:bg-amber-50 dark:hover:bg-amber-900/20 transition-colors flex items-center space-x-2"
                  >
                    <Zap className="w-4 h-4" />
                    <span>{t('dashboard.generate_smart_overview')}</span>
                  </button>
                  <button 
                    onClick={() => generateAndSaveSmartLayout('vitals')}
                    className="w-full text-left px-4 py-2 text-sm text-amber-700 dark:text-amber-400 hover:bg-amber-50 dark:hover:bg-amber-900/20 transition-colors flex items-center space-x-2"
                  >
                    <Zap className="w-4 h-4" />
                    <span>{t('dashboard.generate_smart_vitals')}</span>
                  </button>
                  <button 
                    onClick={() => generateAndSaveSmartLayout('clinical')}
                    className="w-full text-left px-4 py-2 text-sm text-amber-700 dark:text-amber-400 hover:bg-amber-50 dark:hover:bg-amber-900/20 transition-colors flex items-center space-x-2"
                  >
                    <Zap className="w-4 h-4" />
                    <span>{t('dashboard.generate_smart_clinical')}</span>
                  </button>
                  <button 
                    onClick={() => generateAndSaveSmartLayout('compact')}
                    className="w-full text-left px-4 py-2 text-sm text-amber-700 dark:text-amber-400 hover:bg-amber-50 dark:hover:bg-amber-900/20 transition-colors flex items-center space-x-2"
                  >
                    <Zap className="w-4 h-4" />
                    <span>{t('dashboard.generate_smart_compact')}</span>
                  </button>
                  <button 
                    onClick={() => openLayoutNameDialog('create')}
                    className="w-full text-left px-4 py-2 text-sm text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20 transition-colors flex items-center space-x-2"
                  >
                    <LayoutTemplate className="w-4 h-4" />
                    <span>{t('dashboard.create_from_template')}</span>
                  </button>
                  <button 
                    onClick={() => openLayoutNameDialog('duplicate')}
                    className="w-full text-left px-4 py-2 text-sm text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-900/20 transition-colors flex items-center space-x-2"
                  >
                    <Copy className="w-4 h-4" />
                    <span>{t('dashboard.duplicate_layout')}</span>
                  </button>
                  <button 
                    onClick={() => openLayoutNameDialog('rename')}
                    className="w-full text-left px-4 py-2 text-sm text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-900/20 transition-colors flex items-center space-x-2"
                  >
                    <Edit2 className="w-4 h-4" />
                    <span>{t('dashboard.rename_layout')}</span>
                  </button>
                  {layoutsList.length > 1 && (
                    <button 
                      onClick={deleteCurrentLayout}
                      className="w-full text-left px-4 py-2 text-sm text-red-700 dark:text-red-400 hover:bg-red-50 transition-colors flex items-center space-x-2"
                    >
                      <Trash2 className="w-4 h-4" />
                      <span>{t('dashboard.delete_current')}</span>
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        }
        actions={
          <div className="flex items-center space-x-2 sm:space-x-3 w-full sm:w-auto overflow-x-auto sm:overflow-visible no-scrollbar pb-1 sm:pb-0">
            {isEditMode && (
              <>
                <div ref={addCardMenuRef} className="relative shrink-0">
                  <button 
                    onClick={() => setIsAddCardMenuOpen(!isAddCardMenuOpen)}
                    className="flex items-center space-x-2 px-4 py-2.5 bg-blue-50 dark:bg-blue-900/20 text-blue-600 dark:text-blue-400 rounded-xl font-bold text-sm hover:bg-blue-100 dark:hover:bg-blue-900/30 transition-all active:scale-95 shadow-xs border border-blue-100 dark:border-blue-900/30"
                  >
                    <Plus className="w-4 h-4" />
                    <span className="hidden xs:inline">{t('dashboard.add_card')}</span>
                  </button>
                  {isAddCardMenuOpen && (
                    <div className="absolute right-0 mt-2 w-56 bg-white dark:bg-dark-surface border border-gray-100 dark:border-dark-border rounded-xl shadow-xl z-60 py-2 animate-in fade-in slide-in-from-top-2 duration-200 max-h-[70vh] overflow-y-auto custom-scrollbar">
                      {ADDABLE_CARDS.map((def) => {
                        const Icon = def.icon;
                        return (
                          <button key={def.type} onClick={() => addCard(def.type)} className="w-full text-left px-4 py-2 text-sm hover:bg-gray-50 dark:hover:bg-dark-border dark:text-dark-text flex items-center space-x-2 transition-colors">
                            <Icon className={`w-4 h-4 shrink-0 ${def.iconClassName || ''}`} />
                            <span>{t(def.labelKey)}</span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
                <button 
                  onClick={saveCurrentLayout}
                  className="shrink-0 flex items-center space-x-2 px-6 py-2.5 bg-emerald-700 text-white rounded-xl font-bold text-sm hover:bg-emerald-700 transition-all shadow-lg shadow-emerald-200/50 dark:shadow-none active:scale-95"
                >
                  <Save className="w-4 h-4" />
                  <span className="hidden xs:inline">{t('dashboard.save_layout')}</span>
                </button>
              </>
            )}
            <button 
              onClick={() => setIsEditMode(!isEditMode)}
              className={`shrink-0 p-2.5 rounded-xl transition-all shadow-xs border ${isEditMode ? 'bg-orange-700 text-white border-orange-700' : 'bg-white dark:bg-dark-surface hover:bg-gray-50 dark:hover:bg-dark-border text-muted-fg dark:text-dark-muted border-gray-200 dark:border-dark-border'}`}
              title={t('dashboard.edit_layout')}
            >
              <Settings className="w-5 h-5" />
            </button>
          </div>
        }
      />

      <ResponsiveGridLayout
        className="layout"
        layouts={layouts}
        breakpoints={{ lg: 1200, md: 996, sm: 768, xs: 480, xxs: 0 }}
        cols={{ lg: 12, md: 10, sm: 6, xs: 4, xxs: 2 }}
        rowHeight={80}
        onLayoutChange={onLayoutChange}
        isDraggable={isEditMode}
        isResizable={isEditMode}
        draggableCancel=".nodrag"
        useCSSTransforms={isEditMode}
        margin={{ lg: [24, 24], md: [20, 20], sm: [12, 12], xs: [8, 8], xxs: [4, 4] }}
      >
        {cards.map(renderCard)}
      </ResponsiveGridLayout>
      {layoutNameDialog && (
        <Modal
          open={!!layoutNameDialog}
          onOpenChange={(open) => !open && !layoutDialogBusy && setLayoutNameDialog(null)}
          title={
            layoutNameDialog.mode === 'rename'
              ? t('dashboard.rename_layout')
              : layoutNameDialog.mode === 'duplicate'
                ? t('dashboard.duplicate_layout')
                : t('dashboard.enter_new_layout_name')
          }
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submitLayoutNameDialog();
            }}
            className="space-y-4"
          >
            <label className="block space-y-1 text-sm font-semibold text-gray-700 dark:text-dark-text">
              <span>{t('dashboard.layout_name_label')}</span>
              <input
                autoFocus
                value={layoutNameDialog.value}
                onChange={(e) => setLayoutNameDialog({ ...layoutNameDialog, value: e.target.value })}
                className="w-full rounded-xl border border-gray-200 bg-white px-3 py-2 text-sm text-gray-900 dark:border-dark-border dark:bg-dark-bg dark:text-dark-text"
              />
            </label>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                disabled={layoutDialogBusy}
                onClick={() => setLayoutNameDialog(null)}
                className="rounded-xl border border-gray-200 px-4 py-2 text-sm font-bold text-gray-600 dark:border-dark-border dark:text-dark-muted"
              >
                {t('common.cancel')}
              </button>
              <button
                type="submit"
                disabled={layoutDialogBusy || !layoutNameDialog.value.trim()}
                className="rounded-xl bg-blue-600 px-4 py-2 text-sm font-bold text-white disabled:opacity-60"
              >
                {t('common.save')}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

export default Dashboard;
