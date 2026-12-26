import React, { useState, useMemo, useRef, useEffect } from 'react';
import {
  format,
  startOfWeek,
  addDays,
  startOfMonth,
  endOfMonth,
  endOfWeek,
  isSameMonth,
  isSameDay,
  addMonths,
  subMonths,
  addWeeks,
  subWeeks,
  subDays,
  eachDayOfInterval,
  startOfDay
} from 'date-fns';
import { useTranslation } from 'react-i18next';
import {
  ChevronLeft,
  ChevronRight,
  Pill,
  Clock,
  Calendar as CalendarIcon,
  FileText,
  ShieldAlert,
  Info,
  ExternalLink,
  Search,
  Filter,
  Check,
  Grid,
  List,
  TrendingUp,
  X,
  ChevronDown,
  Layout,
  Activity,
  Infinity as InfinityIcon,
} from 'lucide-react';
import { CalendarEvent, CalendarConfig, CalendarEventType } from '../../types/calendar';
import { useCalendarData } from '../../hooks/useCalendarData';
import { getActiveConditions } from '../../utils/calendarUtils';
import { toPlainText } from '../../utils/textFormat';
import { Portal } from './Portal';
import { useNavigate } from 'react-router-dom';
import { formatDate, DATE_FULL, DATE_LONG, DATE_MEDIUM, DATE_MONTH_YEAR, DATE_SHORT, WEEKDAY_LONG } from '../../lib/dateFormats';

/**
 * Stable color from a category label — used by the active-conditions strip so
 * each category gets a consistent dot color across renders. Hash-based so the
 * mapping is deterministic without a registry.
 */
const STRIP_DOT_COLORS = [
  'bg-purple-500',
  'bg-amber-500',
  'bg-rose-500',
  'bg-emerald-500',
  'bg-sky-500',
  'bg-indigo-500',
  'bg-pink-500',
  'bg-teal-500',
];
function hashStripColor(label: string): string {
  let hash = 0;
  for (let i = 0; i < label.length; i++) {
    hash = (hash * 31 + label.charCodeAt(i)) | 0;
  }
  return STRIP_DOT_COLORS[Math.abs(hash) % STRIP_DOT_COLORS.length];
}

type ViewType = 'timeline' | 'classic' | 'list' | 'history';

const VIEW_LABEL_KEYS: Record<ViewType, string> = {
  timeline: 'calendar.views.timeline',
  classic: 'calendar.views.classic',
  list: 'calendar.views.list',
  history: 'calendar.views.history',
};

interface Props {
  /** Static events to display */
  events?: CalendarEvent[];
  /** Configuration for dynamic loading (takes precedence if patientId is provided) */
  config?: CalendarConfig;
  /** Custom click handler */
  onEventClick?: (event: CalendarEvent) => void;
  /** Title for the calendar */
  title?: string;
  /** Subtitle for the calendar */
  subtitle?: string;
  /** Compact mode for dashboard */
  compact?: boolean;
  /** Default view type */
  defaultView?: ViewType;
  /** Custom modal renderer */
  renderModal?: (event: CalendarEvent, onClose: () => void) => React.ReactNode;
  /** Hide the header section */
  hideHeader?: boolean;
  /** Remove background and borders (for use inside cards) */
  transparent?: boolean;
  /** In classic view, fit the entire month to the container height instead of scrolling */
  fitToContainer?: boolean;
  /** When provided, the calendar title becomes clickable and navigates to this in-app route */
  titleTo?: string;
  /** Days shown in the timeline view (default 7 on pages, 3 in cards). */
  timelineDays?: number;
  /** `card` opts into denser, container-responsive layouts for dashboard cards. */
  mode?: 'page' | 'card';
  /** Heading level for the calendar title (page mounts use h1). */
  titleAs?: 'h1' | 'h2';

  // --- Controlled/uncontrolled state (for URL-driven mounts like CalendarPage).
  //     When a controlled prop is provided, the parent owns the state. Internal
  //     state is kept as the uncontrolled fallback so the dashboard card mount
  //     (which doesn't pass these) keeps working unchanged.

  /** Controlled view type. */
  view?: ViewType;
  /** Called when the user picks a different view tab. */
  onViewChange?: (v: ViewType) => void;
  /** Controlled "current date" — the anchor month (classic) or week (timeline). */
  currentDate?: Date;
  /** Called when the user navigates to a different month/week. */
  onCurrentDateChange?: (d: Date) => void;
  /** Controlled visible-category filter. */
  selectedCategories?: CalendarEventType[];
  /** Called when the user toggles a category in the filter dropdown. */
  onSelectedCategoriesChange?: (c: CalendarEventType[]) => void;
}

export const UniversalCalendar: React.FC<Props> = ({
  events: staticEvents,
  config,
  onEventClick,
  title,
  compact = false,
  defaultView = 'classic',
  renderModal,
  hideHeader = false,
  transparent = false,
  subtitle,
  fitToContainer = false,
  titleTo,
  timelineDays,
  mode = 'page',
  titleAs = 'h2',
  view: controlledView,
  onViewChange,
  currentDate: controlledCurrentDate,
  onCurrentDateChange,
  selectedCategories: controlledCategories,
  onSelectedCategoriesChange,
}) => {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const viewLabel = (v: ViewType) => t(VIEW_LABEL_KEYS[v]);
  const eventTypeLabel = (type: string) => t(`calendar.event_types.${type}`);
  
  // State — each can be controlled (URL-driven) or uncontrolled (internal).
  // Pattern: internal state as fallback; setter writes through to the parent
  // callback when the corresponding controlled prop is provided.
  const [viewState, setViewState] = useState<ViewType>(defaultView);
  const [currentDateState, setCurrentDateState] = useState(new Date());
  const [selectedDate, setSelectedDate] = useState(new Date());
  const [selectedCategoriesState, setSelectedCategoriesState] = useState<CalendarEventType[]>(['medication', 'examination', 'allergy', 'clinical-event']);
  const [searchTerm, setSearchTerm] = useState('');
  const [isViewDropdownOpen, setIsViewDropdownOpen] = useState(false);
  const [isFilterDropdownOpen, setIsFilterDropdownOpen] = useState(false);
  const [selectedEvent, setSelectedEvent] = useState<CalendarEvent | null>(null);
  const [examCategories, setExamCategories] = useState<any[]>([]);
  const [selectedExamCategories, setSelectedExamCategories] = useState<string[]>([]);
  const [expandedTimelineDay, setExpandedTimelineDay] = useState<string | null>(null);

  const viewType = controlledView ?? viewState;
  const setViewType = (next: ViewType) => {
    if (onViewChange) onViewChange(next);
    if (controlledView === undefined) setViewState(next);
  };
  const currentDate = controlledCurrentDate ?? currentDateState;
  const setCurrentDate = (next: Date) => {
    if (onCurrentDateChange) onCurrentDateChange(next);
    if (controlledCurrentDate === undefined) setCurrentDateState(next);
  };
  const cardMode = mode === 'card';
  const visibleTimelineDays = Math.max(
    1,
    Math.min(14, Math.round(timelineDays ?? (cardMode ? 3 : 7))),
  );
  const selectedCategories = controlledCategories ?? selectedCategoriesState;
  const setSelectedCategories = (next: CalendarEventType[]) => {
    if (onSelectedCategoriesChange) onSelectedCategoriesChange(next);
    if (controlledCategories === undefined) setSelectedCategoriesState(next);
  };
  
  // Sync defaultView → internal state (uncontrolled mode only) when the
  // defaultView prop itself changes. Do not depend on viewState: otherwise an
  // internal user selection would be immediately reset back to defaultView.
  const prevDefaultView = useRef<ViewType>(defaultView);
  useEffect(() => {
    if (controlledView !== undefined) return;
    if (prevDefaultView.current !== defaultView) {
      prevDefaultView.current = defaultView;
      setViewState(defaultView);
    }
  }, [defaultView, controlledView]);
  const viewDropdownRef = useRef<HTMLDivElement>(null);
  const filterDropdownRef = useRef<HTMLDivElement>(null);

  // Fetch categories
  useEffect(() => {
    import('../../services/examinationService').then(m => {
        m.getExaminationCategories().then(cats => setExamCategories(cats));
    });
  }, []);

  // Close dropdowns on outside click
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (viewDropdownRef.current && !viewDropdownRef.current.contains(event.target as Node)) {
        setIsViewDropdownOpen(false);
      }
      if (filterDropdownRef.current && !filterDropdownRef.current.contains(event.target as Node)) {
        setIsFilterDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Date range calculations
  const { startDate, endDate, monthStart } = useMemo(() => {
    const startM = startOfMonth(currentDate);
    const endM = endOfMonth(startM);
    
    if (viewType === 'timeline') {
        const start = startOfDay(currentDate);
        return {
            monthStart: startM,
            startDate: start,
            endDate: addDays(start, visibleTimelineDays - 1)
        };
    }
    if (viewType === 'list') {
      const start = startOfDay(currentDate);
      return {
        monthStart: startM,
        startDate: start,
        endDate: addDays(start, 30)
      };
    }
    if (viewType === 'history') {
      return {
        monthStart: startM,
        startDate: startM,
        endDate: endM
      };
    }
    
    return {
      monthStart: startM,
      startDate: startOfWeek(startM),
      endDate: endOfWeek(endM)
    };
  }, [currentDate, viewType, visibleTimelineDays]);

  useEffect(() => {
    setSelectedDate((prev) => (isSameMonth(prev, currentDate) ? prev : currentDate));
  }, [currentDate]);

  const internalConfig = useMemo(() => ({
    ...config,
    types: selectedCategories,
    examinationCategories: selectedExamCategories.length > 0 ? selectedExamCategories : undefined,
    startDate,
    endDate
  }), [config, selectedCategories, selectedExamCategories, startDate, endDate]);

  const { events: dynamicEvents, loading } = useCalendarData(internalConfig);

  const displayEvents = useMemo(() => {
    let source = config?.patientId ? dynamicEvents : (staticEvents || []);

    // Card/agenda/search text is always plain: strip any HTML or Markdown from
    // titles/subtitles so compact views never show raw markup. Rich descriptions
    // stay on `originalData` and render via FormattedText in detail surfaces.
    source = source.map(event => ({
      ...event,
      title: toPlainText(event.title),
      subtitle: event.subtitle ? (toPlainText(event.subtitle) || undefined) : undefined,
    }));
    
    return source.filter(event => {
        const matchesSearch = searchTerm === '' || 
            event.title.toLowerCase().includes(searchTerm.toLowerCase()) ||
            event.subtitle?.toLowerCase().includes(searchTerm.toLowerCase());
        
        const matchesCategory = selectedCategories.includes(event.type);
        
        if (event.type === 'examination' && selectedExamCategories.length > 0) {
            if (!selectedExamCategories.includes(event.category || '')) return false;
        }
        
        const matchesRange = (() => {
          if (viewType === 'classic') return true;
          // State/range events have date = onset_date, which is usually before
          // the visible window. They don't render as day cards (no day matches
          // their onset) but they MUST stay in displayEvents so `activeByDay`
          // can compute the per-day active-condition pills. Point events still
          // get range-filtered to avoid pulling in stale historical data.
          if (event.kind === 'state' || event.kind === 'range') return true;
          return event.date >= startDate && event.date <= endDate;
        })();
        
        return matchesSearch && matchesCategory && matchesRange;
    });
  }, [config?.patientId, dynamicEvents, staticEvents, searchTerm, selectedCategories, selectedExamCategories, viewType, startDate, endDate]);

  /**
   * Per-day active conditions for the classic-view day-cell pills and the
   * timeline day-card pills. Iterates each visible day once and asks
   * `getActiveConditions(events, day)` which conditions are active on that day
   * (state events whose onset <= day; range events whose [onset, endDate]
   * contains day). Keyed by ISO date string for O(1) lookup.
   */
  const activeByDay = useMemo(() => {
    const map = new Map<string, CalendarEvent[]>();
    const days = eachDayOfInterval({ start: startDate, end: endDate });
    for (const day of days) {
      map.set(day.toISOString(), getActiveConditions(displayEvents, day));
    }
    return map;
  }, [displayEvents, startDate, endDate]);

  const toggleCategory = (cat: CalendarEventType) => {
    const next = selectedCategories.includes(cat)
      ? selectedCategories.filter(c => c !== cat)
      : [...selectedCategories, cat];
    setSelectedCategories(next);
  };

  const toggleExamCategory = (cat: string) => {
    setSelectedExamCategories(prev => 
      prev.includes(cat) ? prev.filter(c => c !== cat) : [...prev, cat]
    );
  };

  const getEventIcon = (type: string) => {
    switch (type) {
      case 'medication': return <Pill className="w-3.5 h-3.5" />;
      case 'examination': return <FileText className="w-3.5 h-3.5" />;
      case 'allergy': return <ShieldAlert className="w-3.5 h-3.5" />;
      case 'clinical-event': return <Activity className="w-3.5 h-3.5" />;
      default: return <CalendarIcon className="w-3.5 h-3.5" />;
    }
  };

  const getEventColor = (type: string) => {
    switch (type) {
      case 'medication': return 'text-blue-600 bg-blue-50 dark:bg-blue-900/20 border-blue-100 dark:border-blue-800/30';
      case 'examination': return 'text-indigo-600 bg-indigo-50 dark:bg-indigo-900/20 border-indigo-100 dark:border-indigo-800/30';
      case 'allergy': return 'text-red-600 bg-red-50 dark:bg-red-900/20 border-red-100 dark:border-red-800/30';
      case 'clinical-event': return 'text-amber-600 bg-amber-50 dark:bg-amber-900/20 border-amber-100 dark:border-amber-800/30';
      default: return 'text-gray-600 bg-gray-50 dark:bg-dark-bg border-gray-100 dark:border-dark-border';
    }
  };

  const getEventBorderColor = (type: string) => {
    switch (type) {
      case 'medication': return 'border-blue-100 dark:border-blue-900/40 hover:border-blue-300 dark:hover:border-blue-700';
      case 'examination': return 'border-indigo-100 dark:border-indigo-900/40 hover:border-indigo-300 dark:hover:border-indigo-700';
      case 'allergy': return 'border-red-100 dark:border-red-900/40 hover:border-red-300 dark:hover:border-red-700';
      case 'clinical-event': return 'border-amber-100 dark:border-amber-900/40 hover:border-amber-300 dark:hover:border-amber-700';
      default: return 'border-gray-100 dark:border-dark-border hover:border-blue-300 dark:hover:border-blue-700';
    }
  };

  const getEventDotColor = (type: string) => {
    switch (type) {
      case 'medication': return 'bg-blue-500';
      case 'examination': return 'bg-indigo-500';
      case 'allergy': return 'bg-red-500';
      case 'clinical-event': return 'bg-amber-500';
      default: return 'bg-gray-400';
    }
  };

  const handleEventClick = (event: CalendarEvent) => {
    if (onEventClick) {
        onEventClick(event);
        return;
    }
    setSelectedEvent(event);
  };

  const navigateToDetail = (event: CalendarEvent) => {
    if (event.type === 'medication' && (event.originalData?.code?.catalog_id || event.originalData?.id)) {
        const id = event.originalData.code?.catalog_id || event.originalData.id;
        navigate(`/medications/details/${id}`);
    } else if (event.type === 'examination') {
        navigate(`/examinations/${event.id}`);
    } else if (event.type === 'clinical-event') {
        navigate(`/events/${event.originalData.id || event.id.split('-')[0]}`);
    }
    setSelectedEvent(null);
  };

  const renderDayDetails = () => {
    const selectedEvents = displayEvents.filter(e => isSameDay(e.date, selectedDate));
    const activeOnDay = activeByDay.get(selectedDate.toISOString()) ?? [];
    return (
        <div className={`${cardMode ? 'p-2.5 sm:p-3' : 'p-4'} bg-blue-50/10 dark:bg-blue-900/5 h-full flex flex-col min-h-0`}>
            <div className={`${cardMode ? 'mb-2' : 'mb-3'} flex shrink-0 items-center justify-between gap-2`}>
                <h3 className={`${cardMode ? 'text-[9px]' : 'text-[10px]'} flex items-center truncate font-black uppercase tracking-[0.18em] text-blue-700 dark:text-blue-300`}>
                    <Clock className="mr-1.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    {t('medications.calendar.schedule_for')} {selectedDate.toLocaleDateString(i18n.language, { month: 'short', day: 'numeric', year: 'numeric' })}
                </h3>
                <div className="shrink-0 rounded-lg bg-blue-100/60 px-2 py-0.5 text-[9px] font-black uppercase tracking-wider text-blue-700 dark:bg-blue-900/30 dark:text-blue-300">
                    {selectedEvents.length} {t('common.events')}
                </div>
            </div>
            <div className="flex-1 overflow-y-auto pr-2 custom-scrollbar min-h-0 space-y-2">
                {activeOnDay.length > 0 && (
                  <div>
                    <div className="flex items-center gap-1.5 mb-1.5 px-1">
                      <InfinityIcon className="w-3 h-3 text-purple-600" aria-hidden="true" />
                      <span className="text-[10px] font-black text-purple-700 dark:text-purple-300 uppercase tracking-widest">
                        {t('patients.active_on_day')} · {activeOnDay.length}
                      </span>
                    </div>
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
                      {activeOnDay.map(cond => {
                        const color = hashStripColor(cond.category || cond.title || '');
                        const isState = cond.kind === 'state';
                        const rangeLabel = isState
                          ? `→ ${t('patients.ongoing_indicator')}`
                          : cond.endDate ? `→ ${formatDate(cond.endDate, DATE_SHORT)}` : '';
                        return (
                          <button
                            key={cond.id}
                            type="button"
                            onClick={() => handleEventClick(cond)}
                            className="flex items-center gap-2.5 p-2 rounded-xl border border-purple-100 dark:border-purple-900/30 bg-purple-50/40 dark:bg-purple-900/10 hover:border-purple-300 dark:hover:border-purple-700 hover:shadow-xs transition-all text-left group/active"
                          >
                            <span className={`shrink-0 w-2.5 h-2.5 rounded-full ${color}`} />
                            <div className="flex-1 min-w-0">
                              <p className="text-xs font-bold text-gray-900 dark:text-dark-text truncate group-hover/active:text-purple-600 transition-colors">
                                {cond.title}
                              </p>
                              <p className="text-[10px] text-muted-fg truncate">
                                {formatDate(cond.date, DATE_SHORT)} {rangeLabel}
                                {cond.subtitle ? ` · ${cond.subtitle}` : ''}
                              </p>
                            </div>
                            {isState && <InfinityIcon className="w-3 h-3 text-purple-500 shrink-0" />}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
                {selectedEvents.length === 0 && activeOnDay.length === 0 ? (
                    <div className="flex flex-col items-center justify-center py-3 text-center">
                        <Check className="mb-1 h-6 w-6 text-muted-fg/50" aria-hidden="true" />
                        <p className="text-[11px] font-medium italic text-muted-fg">{t('medications.calendar.no_doses')}</p>
                    </div>
                ) : selectedEvents.length > 0 ? (
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
                        {selectedEvents.map((event, idx) => (
                            <div
                              key={idx}
                              onClick={() => handleEventClick(event)}
                              className="flex items-center gap-2.5 rounded-xl border border-gray-100 bg-white p-2.5 shadow-xs transition-all cursor-pointer hover:border-blue-300 dark:border-dark-border dark:bg-dark-surface dark:hover:border-blue-900 group active:scale-[0.98]"
                            >
                                <div className={`p-1.5 rounded-lg border ${getEventColor(event.type)} shrink-0`}>
                                    {getEventIcon(event.type)}
                                </div>
                                <div className="flex-1 min-w-0">
                                    <p className="text-xs font-bold text-gray-900 dark:text-dark-text truncate group-hover:text-blue-600 transition-colors">{event.title}</p>
                                    <p className="text-[10px] text-muted-fg font-medium truncate">{event.subtitle || t('medications.calendar.standard_dose')}</p>
                                </div>
                                <div className="text-right flex flex-col items-end shrink-0">
                                    {event.time && event.time !== 'Unspecified' && (
                                        <div className="px-2 py-0.5 bg-blue-50 dark:bg-blue-900/20 rounded-md border border-blue-100 dark:border-blue-800/30 mb-1">
                                            <p className="text-[10px] font-black text-blue-700 dark:text-blue-300">{event.time}</p>
                                        </div>
                                    )}
                                    <ExternalLink className="w-3 h-3 text-muted-fg group-hover:text-blue-500 transition-all" aria-hidden="true" />
                                </div>
                            </div>
                        ))}
                    </div>
                ) : null}
            </div>
        </div>
    );
  };


  const renderClassic = () => {
    const days = eachDayOfInterval({ start: startDate, end: endDate });
    const weeks = Math.max(1, Math.ceil(days.length / 7));
    const fit = fitToContainer || cardMode;
    const dateNames = [
        t('medications.calendar.days.sun'),
        t('medications.calendar.days.mon'),
        t('medications.calendar.days.tue'),
        t('medications.calendar.days.wed'),
        t('medications.calendar.days.thu'),
        t('medications.calendar.days.fri'),
        t('medications.calendar.days.sat')
    ];

    return (
      <div className="flex flex-col h-full min-h-0 animate-in fade-in duration-500 overflow-hidden">
        <div className="grid grid-cols-7 border-b border-gray-100 dark:border-dark-border bg-gray-50/40 dark:bg-dark-bg/20 shrink-0">
          {dateNames.map((d, i) => (
            <div key={i} className={`${cardMode ? 'py-1.5 text-[9px]' : 'py-2 text-[10px]'} text-center font-black text-muted-fg uppercase tracking-wider`}>
              {d}
            </div>
          ))}
        </div>
        <div
          className={`grid grid-cols-7 border-b border-gray-100 dark:border-dark-border ${
          fit ? "min-h-0 flex-1" : "overflow-y-auto custom-scrollbar max-h-[68%] shrink-0"
        }`}
          style={fit ? { gridTemplateRows: `repeat(${weeks}, minmax(0, 1fr))` } : undefined}
        >
          {days.map(day => {
            const isCurrentMonth = isSameMonth(day, monthStart);
            const dayEvents = displayEvents.filter(e => isSameDay(e.date, day));
            const isToday = isSameDay(day, new Date());
            const isSelected = isSameDay(day, selectedDate);
            const dotsOnly = cardMode || fit;
            const maxVisibleEvents = fit ? 2 : 3;

            return (
              <div
                key={day.toISOString()}
                data-testid="calendar-cell"
                className={`${
                    fit ? "flex h-full min-h-0 flex-col" : (cardMode ? "min-h-[84px]" : "min-h-[110px] sm:min-h-[140px] max-h-[180px]")
                } overflow-hidden ${cardMode ? 'p-0.5 sm:p-1.5' : 'p-1 sm:p-2'} border-r border-b border-gray-100 dark:border-dark-border transition-all cursor-pointer hover:bg-blue-50/30 dark:hover:bg-blue-900/5 ${
                  !isCurrentMonth ? "bg-gray-50/20 dark:bg-dark-bg/10 opacity-40" : ""
                } ${isSelected ? "ring-2 ring-inset ring-blue-500/30 bg-blue-50/10" : ""}`}
                onClick={() => setSelectedDate(day)}
              >
                <div className="flex justify-between items-start gap-1">
                    <span className={`flex ${cardMode ? 'h-4 min-w-4 text-[9px] sm:h-5 sm:min-w-5 sm:text-[10px]' : 'h-5 min-w-5 text-[10px] sm:h-6 sm:min-w-6 sm:text-xs'} items-center justify-center rounded-md font-black ${
                        isToday
                        ? "bg-blue-600 text-white shadow-sm"
                        : "text-gray-600 dark:text-dark-muted"
                    }`}>
                        {format(day, "d")}
                    </span>
                    <div className="flex items-center gap-0.5 shrink-0">
                      {(() => {
                        const dayActive = activeByDay.get(day.toISOString()) ?? [];
                        if (dayActive.length === 0) return null;
                        return (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setSelectedDate(day);
                            }}
                            title={`${dayActive.length} ${t('patients.currently_active').toLowerCase()} — ${t('patients.click_to_view', 'click to view')}`}
                            aria-label={`${dayActive.length} ${t('patients.currently_active')}`}
                            className="flex items-center gap-0.5 rounded-md border border-purple-100 bg-purple-50 px-1 py-0.5 text-[9px] font-black text-purple-700 transition-colors hover:bg-purple-100 dark:border-purple-800/30 dark:bg-purple-900/20 dark:text-purple-300 dark:hover:bg-purple-900/40"
                          >
                            <InfinityIcon className="w-2.5 h-2.5" />
                            {dayActive.length}
                          </button>
                        );
                      })()}
                    </div>
                </div>
                <div className="mt-0.5 min-h-0 flex-1 space-y-0.5 overflow-hidden sm:mt-1">
                  {dayEvents.length > 0 && (
                    <>
                      <div className={`flex flex-wrap gap-0.5 ${dotsOnly ? '' : 'sm:hidden'}`}>
                        {dayEvents.slice(0, dotsOnly ? (cardMode ? 6 : 8) : 4).map((event, idx) => (
                          <span key={idx} className={`h-1.5 w-1.5 rounded-full ${getEventDotColor(event.type)}`} />
                        ))}
                        {dayEvents.length > (dotsOnly ? (cardMode ? 6 : 8) : 4) && (
                          <span className="text-[7px] font-bold text-muted-fg">+{dayEvents.length - (dotsOnly ? (cardMode ? 6 : 8) : 4)}</span>
                        )}
                      </div>
                      {!dotsOnly && (
                        <div className="hidden space-y-0.5 sm:block">
                          {dayEvents.slice(0, maxVisibleEvents).map((event, idx) => (
                            <div
                              key={idx}
                              onClick={(e) => { e.stopPropagation(); handleEventClick(event); }}
                              className={`truncate rounded-md border px-1.5 py-0.5 text-[9px] font-semibold transition-all hover:brightness-95 ${getEventColor(event.type)}`}
                            >
                              <span className="truncate">
                                {event.time && event.time !== 'Unspecified' && <span className="mr-1">{event.time}</span>}
                                {event.title}
                              </span>
                            </div>
                          ))}
                          {dayEvents.length > maxVisibleEvents && (
                            <div className="text-center text-[8px] font-bold text-muted-fg uppercase tracking-tight">
                              + {dayEvents.length - maxVisibleEvents} {t('medications.calendar.more')}
                            </div>
                          )}
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
        <div className={`${fit ? (cardMode ? "h-28 shrink-0 sm:h-32" : "h-36 shrink-0 sm:h-44") : "shrink-0 flex-1"} min-h-0 overflow-y-auto`}>
            {renderDayDetails()}
        </div>
      </div>
    );
  };

  /**
   * Compact prev/next/Today nav for the timeline view. Shifts `currentDate`
   * by the visible timeline span; "Today" resets to today.
   */
  const renderTimelineRangeNav = () => {
    const rangeStart = startDate;
    const rangeEnd = endDate;
    const isOnToday = isSameDay(currentDate, new Date());
    const label = `${formatDate(rangeStart, DATE_SHORT)} – ${formatDate(rangeEnd, DATE_MEDIUM)}`;

    return (
      <div className={`${cardMode ? 'px-3 py-1.5' : 'px-4 py-2'} shrink-0 flex items-center justify-between gap-2 border-b border-gray-100 dark:border-dark-border bg-white/60 dark:bg-dark-surface/60`}>
        <div className="flex min-w-0 items-center gap-0.5">
          <button
            type="button"
            onClick={() => setCurrentDate(subDays(currentDate, visibleTimelineDays))}
            className="p-1.5 rounded-lg text-muted-fg hover:text-gray-900 dark:hover:text-dark-text hover:bg-gray-100 dark:hover:bg-dark-bg transition-colors"
            aria-label={t('patients.previous', 'Previous')}
          >
            <ChevronLeft className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => setCurrentDate(addDays(currentDate, visibleTimelineDays))}
            className="p-1.5 rounded-lg text-muted-fg hover:text-gray-900 dark:hover:text-dark-text hover:bg-gray-100 dark:hover:bg-dark-bg transition-colors"
            aria-label={t('patients.next', 'Next')}
          >
            <ChevronRight className="w-4 h-4" />
          </button>
          <span className={`${cardMode ? 'text-[10px] sm:text-[11px]' : 'text-xs'} ml-1 truncate font-black uppercase tracking-wider text-gray-700 dark:text-dark-text`}>
            {label}
          </span>
        </div>
        <button
          type="button"
          onClick={() => setCurrentDate(new Date())}
          disabled={isOnToday}
          className="shrink-0 rounded-lg border border-gray-200 px-2 py-1 text-[9px] font-black uppercase tracking-widest text-gray-600 transition-colors hover:border-blue-300 hover:text-blue-600 disabled:cursor-not-allowed disabled:opacity-40 dark:border-dark-border dark:text-dark-muted dark:hover:border-blue-700 dark:hover:text-blue-400"
        >
          {t('patients.today')}
        </button>
      </div>
    );
  };

  const renderTimeline = () => {
    const days = eachDayOfInterval({ start: startDate, end: endDate });
    const hasAnyEvents = days.some((day) => {
      if ((activeByDay.get(day.toISOString())?.length ?? 0) > 0) return true;
      return displayEvents.some((event) => isSameDay(event.date, day));
    });

    return (
      <div className="flex flex-col h-full min-h-0 animate-in slide-in-from-right-4 duration-500 overflow-hidden">
        {renderTimelineRangeNav()}
        {!hasAnyEvents ? (
          <div
            data-testid="timeline-empty"
            className="flex flex-1 min-h-0 flex-col items-center justify-center gap-2 px-6 py-8 text-center"
          >
            <CalendarIcon className="h-9 w-9 text-muted-fg/50" aria-hidden="true" />
            <p className="text-sm font-bold text-gray-900 dark:text-dark-text">
              {t('calendar.no_events_in_range')}
            </p>
            <p className="max-w-xs text-xs text-muted-fg">
              {t('calendar.no_events_in_range_hint')}
            </p>
          </div>
        ) : (
          <div
            tabIndex={0}
            role="region"
            aria-label={t('calendar.timeline_events')}
            className="flex-1 min-h-0 overflow-y-auto px-3 py-3 sm:px-4 sm:py-4 custom-scrollbar focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
          >
            <div
              className={`grid min-h-full grid-cols-1 items-stretch gap-3 ${
                cardMode
                  ? 'sm:grid-cols-[repeat(auto-fit,minmax(190px,1fr))]'
                  : 'sm:grid-cols-[repeat(auto-fit,minmax(125px,1fr))]'
              }`}
            >
              {days.map(day => {
                const dayEvents = displayEvents.filter(e => isSameDay(e.date, day));
                const dayActive = activeByDay.get(day.toISOString()) ?? [];
                const isToday = isSameDay(day, new Date());
                const isoKey = day.toISOString();
                const isExpanded = expandedTimelineDay === isoKey;
                return (
                  <div key={isoKey} data-testid="timeline-day" className={`flex min-w-0 flex-col rounded-xl border border-gray-100/70 bg-gray-50/40 dark:border-dark-border/60 dark:bg-dark-bg/20 ${cardMode ? 'gap-2 p-2' : 'gap-1.5 p-1.5'}`}>
                    <div
                      className={`flex shrink-0 items-center justify-between gap-2 rounded-lg px-3 ${cardMode ? 'py-2.5' : 'py-1.5'} transition-all ${
                        isToday
                          ? 'bg-blue-600 text-white shadow-md shadow-blue-100 dark:shadow-none'
                          : 'bg-white dark:bg-dark-surface text-gray-500 dark:text-dark-muted border border-gray-100 dark:border-dark-border'
                      }`}
                    >
                      <div className="min-w-0">
                        <p className={`text-[9px] font-black uppercase tracking-widest ${isToday ? 'text-blue-50' : 'text-muted-fg'}`}>
                          {formatDate(day, WEEKDAY_LONG)}
                        </p>
                        <p className={`text-base font-black leading-tight ${isToday ? 'text-white' : 'text-gray-900 dark:text-dark-text'}`}>
                          {formatDate(day, DATE_SHORT)}
                        </p>
                      </div>
                      {dayActive.length > 0 && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setExpandedTimelineDay(isExpanded ? null : isoKey);
                          }}
                          title={`${dayActive.length} ${t('patients.currently_active').toLowerCase()} — ${t('patients.click_to_view', 'click to view')}`}
                          aria-label={`${dayActive.length} ${t('patients.currently_active')}`}
                          aria-expanded={isExpanded}
                          className={`flex shrink-0 items-center gap-0.5 rounded-lg border px-1.5 py-0.5 text-[10px] font-black transition-colors ${
                            isToday
                              ? 'bg-white/20 text-white border-white/30 hover:bg-white/30'
                              : 'text-purple-700 dark:text-purple-300 bg-purple-50 dark:bg-purple-900/20 border-purple-100 dark:border-purple-800/30 hover:bg-purple-100 dark:hover:bg-purple-900/40'
                          }`}
                        >
                          <InfinityIcon className="w-2.5 h-2.5" />
                          {dayActive.length}
                          <ChevronDown className={`w-2.5 h-2.5 transition-transform ${isExpanded ? 'rotate-180' : ''}`} />
                        </button>
                      )}
                    </div>

                    <div className={`flex flex-1 flex-col ${cardMode ? 'gap-2' : 'gap-1.5'}`}>
                      {isExpanded && dayActive.length > 0 && (
                        <div className="rounded-xl border border-purple-100 dark:border-purple-900/30 bg-purple-50/40 dark:bg-purple-900/10 p-2 space-y-1">
                          <div className="flex items-center gap-1.5 px-1 pb-0.5">
                            <InfinityIcon className="w-3 h-3 text-purple-600" aria-hidden="true" />
                            <span className="text-[9px] font-black text-purple-700 dark:text-purple-300 uppercase tracking-widest">
                              {t('patients.active_on_day')}
                            </span>
                          </div>
                          {dayActive.map(cond => {
                            const color = hashStripColor(cond.category || cond.title || '');
                            const condIsState = cond.kind === 'state';
                            const rangeLabel = condIsState
                              ? `→ ${t('patients.ongoing_indicator')}`
                              : cond.endDate ? `→ ${formatDate(cond.endDate, DATE_SHORT)}` : '';
                            return (
                              <button
                                key={cond.id}
                                type="button"
                                onClick={() => handleEventClick(cond)}
                                className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg hover:bg-white dark:hover:bg-dark-surface transition-colors text-left group/active"
                              >
                                <span className={`shrink-0 w-2 h-2 rounded-full ${color}`} />
                                <div className="flex-1 min-w-0">
                                  <p className="text-[11px] font-bold text-gray-900 dark:text-dark-text truncate group-hover/active:text-purple-600 transition-colors">
                                    {cond.title}
                                  </p>
                                  <p className="text-[9px] text-muted-fg truncate">
                                    {formatDate(cond.date, DATE_SHORT)} {rangeLabel}
                                  </p>
                                </div>
                              </button>
                            );
                          })}
                        </div>
                      )}
                      {dayEvents.length > 0 ? dayEvents.map(event => (
                        <button
                          key={event.id}
                          type="button"
                          onClick={() => handleEventClick(event)}
                          className={`w-full text-left rounded-xl border bg-white dark:bg-dark-surface hover:shadow-md transition-all group/event active:scale-[0.99] ${
                            cardMode ? (compact ? 'p-2.5' : 'p-3 sm:p-3.5') : 'p-2'
                          } ${getEventBorderColor(event.type)}`}
                        >
                          <div className={`flex items-start ${cardMode ? 'gap-2.5' : 'gap-1.5'}`}>
                            <div className={`shrink-0 rounded-lg border ${cardMode ? 'p-1.5' : 'p-1'} ${getEventColor(event.type)}`}>
                              {getEventIcon(event.type)}
                            </div>
                            <div className="min-w-0 flex-1">
                              <p className={`${cardMode ? 'text-[13px] sm:text-sm' : 'text-[11px]'} font-bold leading-snug text-gray-900 dark:text-dark-text group-hover/event:text-blue-600 transition-colors line-clamp-2`}>
                                {event.title}
                              </p>
                              <div className={`mt-0.5 flex items-start justify-between gap-1 leading-snug text-muted-fg ${cardMode ? 'text-[10px]' : 'text-[9px]'}`}>
                                <span className={`min-w-0 ${cardMode ? 'truncate' : 'line-clamp-2'}`}>{event.subtitle}</span>
                                <span className="inline-flex shrink-0 items-center gap-0.5 whitespace-nowrap font-bold">
                                  <Clock className={`${cardMode ? 'h-3 w-3' : 'h-2.5 w-2.5'}`} aria-hidden="true" />
                                  {(event.time && event.time !== 'Unspecified') ? event.time : t('common.all_day')}
                                </span>
                              </div>
                            </div>
                          </div>
                        </button>
                      )) : (
                        <div className="flex items-center justify-center gap-1.5 rounded-xl border border-dashed border-gray-200 dark:border-dark-border bg-gray-50/40 dark:bg-dark-bg/20 px-2 py-3 text-[10px] font-medium text-muted-fg">
                          <Check className="w-3.5 h-3.5" aria-hidden="true" />
                          {t('common.no_events')}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    );
  };

  const renderAgendaDayHeader = (date: Date) => (
    <div className="sticky top-0 z-10 flex items-center justify-between gap-2 bg-white/90 py-1.5 backdrop-blur-xs dark:bg-dark-surface/90">
      <span className="text-[10px] font-black uppercase tracking-widest text-blue-700 dark:text-blue-300">
        {formatDate(date, DATE_FULL)}
      </span>
      {isSameDay(date, new Date()) && (
        <span className="shrink-0 rounded-full bg-blue-600 px-2 py-0.5 text-[9px] font-black uppercase tracking-wider text-white">
          {t('common.today')}
        </span>
      )}
    </div>
  );

  const renderAgendaEvent = (event: CalendarEvent) => (
    <button
      key={event.id}
      type="button"
      onClick={() => handleEventClick(event)}
      className="w-full flex items-center gap-3 p-2.5 sm:p-3 bg-gray-50/60 dark:bg-dark-bg/40 hover:bg-white dark:hover:bg-dark-surface border border-transparent hover:border-blue-200 dark:hover:border-blue-900 rounded-xl transition-all group/item"
    >
      <div className={`shrink-0 rounded-lg border p-2 ${getEventColor(event.type)}`}>
        {getEventIcon(event.type)}
      </div>
      <div className="min-w-0 flex-1 text-left">
        <div className="flex items-start justify-between gap-2">
          <p className="text-sm font-bold leading-snug text-gray-900 dark:text-dark-text group-hover/item:text-blue-600 transition-colors line-clamp-2">
            {event.title}
          </p>
          <span className="shrink-0 inline-flex items-center gap-1 text-[10px] font-bold text-muted-fg">
            <Clock className="w-3 h-3" aria-hidden="true" />
            {(event.time && event.time !== 'Unspecified') ? event.time : t('common.all_day')}
          </span>
        </div>
        <p className="mt-0.5 text-[11px] font-medium text-muted-fg line-clamp-1">
          {eventTypeLabel(event.type)}
          {event.subtitle ? ` · ${event.subtitle}` : ''}
        </p>
      </div>
      <ChevronRight className="w-4 h-4 shrink-0 text-muted-fg/60 transition-all group-hover/item:translate-x-0.5 group-hover/item:text-blue-500" aria-hidden="true" />
    </button>
  );

  const compareCalendarEvents = (a: CalendarEvent, b: CalendarEvent) =>
    a.date.getTime() - b.date.getTime() || (a.time || '').localeCompare(b.time || '');

  const renderList = () => {
    const listStart = startOfDay(currentDate);
    const listEnd = addDays(listStart, 30);
    const upcoming = [...displayEvents]
      .filter(e => e.date >= listStart && e.date <= listEnd)
      .sort(compareCalendarEvents);

    return (
      <div className="flex flex-col h-full min-h-0 p-3 sm:p-4 animate-in fade-in duration-500">
        {upcoming.length > 0 ? (
          <div
            tabIndex={0}
            role="region"
            aria-label={t('calendar.views.list')}
            className="flex-1 min-h-0 overflow-y-auto pr-1 custom-scrollbar space-y-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
          >
            {upcoming.map((event, idx) => {
              const isNewDay = idx === 0 || !isSameDay(event.date, upcoming[idx - 1].date);
              return (
                <div key={event.id} className="space-y-2">
                  {isNewDay && renderAgendaDayHeader(event.date)}
                  {renderAgendaEvent(event)}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 py-12 text-center">
            <CalendarIcon className="h-10 w-10 text-muted-fg/50" aria-hidden="true" />
            <p className="text-sm font-bold text-gray-900 dark:text-dark-text">
              {t('common.no_upcoming_events')}
            </p>
            <p className="max-w-xs text-xs text-muted-fg">
              {t('calendar.no_events_in_range_hint')}
            </p>
          </div>
        )}
      </div>
    );
  };

  const renderHistory = () => {
    const rangeStart = startOfMonth(currentDate);
    const rangeEnd = endOfMonth(currentDate);
    const monthEvents = [...displayEvents]
      .filter((event) => {
        if (event.kind === 'state' || event.kind === 'range') {
          const end = event.endDate ?? rangeEnd;
          return event.date <= rangeEnd && end >= rangeStart;
        }
        return isSameMonth(event.date, currentDate);
      })
      .sort(compareCalendarEvents);
    const ongoing = monthEvents.filter((event) => event.kind === 'state' || (event.kind === 'range' && event.date < rangeStart));
    const dated = monthEvents.filter((event) => !ongoing.includes(event));

    return (
      <div className="flex flex-col h-full min-h-0 p-3 sm:p-4 animate-in fade-in duration-500">
        <div
          tabIndex={0}
          role="region"
          aria-label={t('calendar.views.history')}
          className="flex-1 min-h-0 overflow-y-auto pr-1 custom-scrollbar space-y-3 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
        >
          {ongoing.length > 0 && (
            <div className="rounded-xl border border-purple-100 dark:border-purple-900/30 bg-purple-50/40 dark:bg-purple-900/10 p-2.5 space-y-1.5">
              <p className="flex items-center gap-1.5 text-[10px] font-black uppercase tracking-widest text-purple-700 dark:text-purple-300">
                <InfinityIcon className="h-3 w-3" aria-hidden="true" />
                {t('patients.currently_active')}
              </p>
              {ongoing.map((event) => {
                const color = hashStripColor(event.category || event.title || '');
                const isState = event.kind === 'state';
                const rangeLabel = isState
                  ? `→ ${t('patients.ongoing_indicator')}`
                  : event.endDate ? `→ ${formatDate(event.endDate, DATE_SHORT)}` : '';
                return (
                  <button
                    key={event.id}
                    type="button"
                    onClick={() => handleEventClick(event)}
                    className="w-full flex items-center gap-2 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-white dark:hover:bg-dark-surface group/active"
                  >
                    <span className={`h-2 w-2 shrink-0 rounded-full ${color}`} />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-xs font-bold text-gray-900 dark:text-dark-text group-hover/active:text-purple-600 transition-colors">
                        {event.title}
                      </p>
                      <p className="truncate text-[10px] text-muted-fg">
                        {formatDate(event.date, DATE_SHORT)} {rangeLabel}
                      </p>
                    </div>
                    {isState && <InfinityIcon className="h-3 w-3 shrink-0 text-purple-500" aria-hidden="true" />}
                  </button>
                );
              })}
            </div>
          )}
          {dated.length > 0 ? dated.map((event, idx) => {
            const isNewDay = idx === 0 || !isSameDay(event.date, dated[idx - 1].date);
            return (
              <div key={event.id} className="space-y-2">
                {isNewDay && renderAgendaDayHeader(event.date)}
                {renderAgendaEvent(event)}
              </div>
            );
          }) : ongoing.length === 0 && (
            <div className="flex h-full flex-col items-center justify-center gap-2 py-12 text-center">
              <CalendarIcon className="h-10 w-10 text-muted-fg/50" aria-hidden="true" />
              <p className="text-sm font-bold text-gray-900 dark:text-dark-text">
                {t('common.no_past_events')}
              </p>
              <p className="max-w-xs text-xs text-muted-fg">
                {t('calendar.no_events_in_range_hint')}
              </p>
            </div>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className={`flex flex-col w-full h-full ${transparent ? `min-h-0 ${mode === 'page' ? 'pb-3' : ''}` : `bg-white dark:bg-dark-surface rounded-[2.5rem] shadow-xs border border-gray-100 dark:border-dark-border overflow-hidden min-h-0 ${compact ? 'max-w-2xl' : 'w-full'}`}`}>
      {!hideHeader ? (
        <div className={`${cardMode ? 'px-4 py-3' : 'px-4 py-4 sm:px-6'} border-b border-gray-100 dark:border-dark-border flex flex-col sm:flex-row sm:items-center justify-between gap-3 ${transparent ? 'bg-transparent' : ''}`}>
          <div className={`flex min-w-0 flex-1 items-center gap-3 ${titleTo ? 'group/title relative cursor-pointer hover:opacity-80 transition-opacity' : ''}`}
               onClick={titleTo ? (e) => { e.stopPropagation(); navigate(titleTo); } : undefined}
               title={titleTo ? title : undefined}>
            <div className={`${cardMode ? 'p-2.5' : 'p-3'} bg-blue-50 dark:bg-blue-900/30 rounded-xl shrink-0`}>
              <CalendarIcon className={`${cardMode ? 'w-5 h-5' : 'w-6 h-6'} text-blue-600`} />
            </div>
            <div className="min-w-0">
              {(() => {
                const TitleTag = titleAs;
                return (
                  <TitleTag className={`${cardMode ? 'text-base sm:text-lg' : 'text-xl'} font-black text-brand-navy dark:text-dark-text tracking-tight uppercase leading-none flex items-center space-x-1.5`}>
                    <span>{title || (viewType === 'classic' ? formatDate(currentDate, DATE_MONTH_YEAR) : t('common.calendar'))}</span>
                    {titleTo && (
                      <ExternalLink
                        onClick={(e) => { e.stopPropagation(); e.preventDefault(); window.open(titleTo, '_blank', 'noopener,noreferrer'); }}
                        className="w-4 h-4 text-muted-fg opacity-0 group-hover/title:opacity-100 hover:text-blue-500! transition-opacity shrink-0"
                      />
                    )}
                  </TitleTag>
                );
              })()}
              {subtitle ? (
                <p className={`${cardMode ? 'text-[9px]' : 'text-[10px]'} text-muted-fg font-bold uppercase tracking-widest mt-1 truncate`}>{subtitle}</p>
              ) : (
                <div className="flex items-center space-x-2 mt-1">
                    <span className={`${cardMode ? 'text-[10px]' : 'text-xs'} font-bold text-muted-fg uppercase tracking-widest`}>
                        {displayEvents.length} {t('common.events')}
                    </span>
                    {loading && <div className="w-2.5 h-2.5 border-2 border-blue-500/30 border-t-blue-500 rounded-full animate-spin"></div>}
                </div>
              )}
            </div>
          </div>

          <div className={`flex shrink-0 flex-wrap items-center gap-1.5 ${cardMode ? '' : 'sm:gap-2'}`}>
            {viewType === 'classic' && (
              <div className="flex items-center bg-gray-50 dark:bg-dark-bg p-1 rounded-xl border border-gray-100 dark:border-dark-border">
                  <button onClick={() => setCurrentDate(subMonths(currentDate, 1))} aria-label={t('patients.previous', 'Previous')} className="p-1.5 hover:bg-white dark:hover:bg-dark-surface rounded-lg transition-all shadow-xs">
                      <ChevronLeft className="w-3.5 h-3.5 text-muted-fg" />
                  </button>
                  <button onClick={() => setCurrentDate(new Date())} className="px-2.5 text-[10px] font-black text-gray-700 dark:text-dark-text uppercase hover:text-blue-600 transition-colors">
                      {t('common.today')}
                  </button>
                  <button onClick={() => setCurrentDate(addMonths(currentDate, 1))} aria-label={t('patients.next', 'Next')} className="p-1.5 hover:bg-white dark:hover:bg-dark-surface rounded-lg transition-all shadow-xs">
                      <ChevronRight className="w-3.5 h-3.5 text-muted-fg" />
                  </button>
              </div>
            )}

            <div className="relative group/search">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-fg transition-colors group-focus-within/search:text-blue-500" aria-hidden="true" />
              <input 
                type="text" 
                placeholder={t('common.search')}
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                className={`${cardMode ? 'w-24 pl-8 pr-2 focus:w-32 py-1.5' : 'w-36 pl-9 pr-3 py-2 focus:w-48'} bg-gray-50 dark:bg-dark-bg border border-gray-200 dark:border-dark-border focus:border-blue-500/40 focus:bg-white dark:focus:bg-dark-surface rounded-xl text-xs font-bold outline-hidden transition-all`}
              />
            </div>

            <div className="relative" ref={filterDropdownRef}>
              <button 
                type="button"
                aria-label={t('common.filters')}
                aria-expanded={isFilterDropdownOpen}
                onClick={() => setIsFilterDropdownOpen(!isFilterDropdownOpen)}
                className={`flex items-center gap-1.5 ${cardMode ? 'px-2.5 py-1.5 text-[9px] sm:text-[10px]' : 'px-3 py-2 text-[10px]'} bg-gray-50 dark:bg-dark-bg text-gray-700 dark:text-dark-text rounded-xl font-black uppercase tracking-wider hover:bg-white dark:hover:bg-dark-surface transition-all border border-gray-200 dark:border-dark-border ${isFilterDropdownOpen ? 'bg-white dark:bg-dark-surface border-blue-500/30 shadow-lg' : ''}`}
              >
                <Filter className={`w-3.5 h-3.5 ${selectedCategories.length < 4 ? 'text-blue-600' : 'text-muted-fg'}`} aria-hidden="true" />
                <span className={cardMode ? 'hidden lg:inline' : ''}>{t('common.filters')}</span>
                <ChevronDown className={`w-3 h-3 transition-transform duration-300 ${isFilterDropdownOpen ? 'rotate-180' : ''}`} aria-hidden="true" />
              </button>
              
              {isFilterDropdownOpen && (
                <div className="absolute right-0 mt-2 w-56 bg-white dark:bg-dark-surface rounded-2xl shadow-2xl border border-gray-200 dark:border-dark-border z-dropdown p-1.5 animate-in fade-in zoom-in-95 duration-200">
                  <div className="px-4 py-2 border-b border-gray-50 dark:border-dark-border mb-1">
                    <p className="text-[9px] font-black text-gray-400 uppercase tracking-[0.2em]">{t('calendar.include_categories')}</p>
                  </div>
                  {[
                    { id: 'medication' as CalendarEventType, icon: Pill, color: 'blue', label: t('common.medications') },
                    { id: 'allergy' as CalendarEventType, icon: ShieldAlert, color: 'red', label: t('common.allergies') },
                    { id: 'examination' as CalendarEventType, icon: FileText, color: 'indigo', label: t('common.examinations') },
                    { id: 'clinical-event' as CalendarEventType, icon: Activity, color: 'amber', label: t('events.title') }
                  ].map(cat => (
                    <button
                      key={cat.id}
                      onClick={() => toggleCategory(cat.id as CalendarEventType)}
                      className={`w-full flex items-center justify-between px-3 py-2.5 rounded-xl text-xs font-bold transition-all ${
                        selectedCategories.includes(cat.id as CalendarEventType) 
                          ? `bg-blue-50 dark:bg-blue-900/20 text-blue-600` 
                          : 'text-gray-500 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-white/5'
                      }`}
                    >
                      <div className="flex items-center space-x-3">
                        <cat.icon className="w-4 h-4" />
                        <span>{cat.label}</span>
                      </div>
                      {selectedCategories.includes(cat.id as CalendarEventType) && <Check className="w-3.5 h-3.5" />}
                    </button>
                  ))}

                  {selectedCategories.includes('examination') && examCategories.length > 0 && (
                    <div className="mt-2 pt-2 border-t border-gray-100 dark:border-dark-border">
                      <p className="text-[9px] font-black text-gray-400 uppercase tracking-[0.2em] px-4 mb-1 flex justify-between items-center">
                        <span>{t('calendar.examination_types')}</span>
                        {selectedExamCategories.length > 0 && (
                          <button onClick={() => setSelectedExamCategories([])} className="text-blue-500 hover:text-blue-700 capitalize">{t('common.clear')}</button>
                        )}
                      </p>
                      <div className="max-h-48 overflow-y-auto custom-scrollbar px-1 space-y-0.5">
                          {examCategories.map(cat => (
                             <button
                               key={cat.id}
                               onClick={() => toggleExamCategory(cat.name)}
                               className={`w-full flex items-center justify-between px-3 py-1.5 rounded-lg text-[10px] font-bold transition-all ${
                                 selectedExamCategories.includes(cat.name) 
                                   ? `bg-indigo-50 dark:bg-indigo-900/20 text-indigo-600` 
                                   : 'text-gray-500 dark:text-gray-400 hover:bg-gray-50'
                               }`}
                             >
                               <span className="truncate">{cat.name}</span>
                               {selectedExamCategories.includes(cat.name) && <Check className="w-3 h-3" />}
                             </button>
                          ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="relative" ref={viewDropdownRef}>
              <button 
                type="button"
                aria-expanded={isViewDropdownOpen}
                onClick={() => setIsViewDropdownOpen(!isViewDropdownOpen)}
                className={`flex items-center gap-1.5 ${cardMode ? 'px-2.5 py-1.5 text-[9px] sm:text-[10px]' : 'px-3 py-2 text-[10px]'} bg-brand-navy text-white rounded-xl font-black uppercase tracking-wider hover:bg-black transition-all shadow-lg active:scale-95`}
              >
                {viewType === 'timeline' && <Layout className="w-3.5 h-3.5" />}
                {viewType === 'classic' && <Grid className="w-3.5 h-3.5" />}
                {viewType === 'list' && <List className="w-3.5 h-3.5" />}
                {viewType === 'history' && <TrendingUp className="w-3.5 h-3.5" />}
                <span>{viewLabel(viewType)}</span>
                <ChevronDown className={`w-2.5 h-2.5 transition-transform duration-200 ${isViewDropdownOpen ? 'rotate-180' : ''}`} />
              </button>
              
              {isViewDropdownOpen && (
                <div className="absolute right-0 mt-2 w-48 bg-white dark:bg-dark-surface rounded-2xl shadow-2xl border border-gray-200 dark:border-dark-border z-dropdown p-1.5 animate-in fade-in zoom-in-95 duration-200">
                   {[
                     { id: 'timeline', icon: Layout, label: t('calendar.views.timeline') },
                     { id: 'classic', icon: Grid, label: t('calendar.views.classic') },
                     { id: 'list', icon: List, label: t('calendar.views.list') },
                     { id: 'history', icon: TrendingUp, label: t('calendar.views.history') }
                   ].map(mode => (
                     <button 
                       key={mode.id}
                       onClick={() => {
                         setViewType(mode.id as ViewType);
                         setIsViewDropdownOpen(false);
                       }}
                       className={`w-full flex items-center space-x-3 px-3 py-2.5 rounded-xl text-xs transition-all ${viewType === mode.id ? 'bg-blue-600 text-white shadow-lg' : 'text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-white/5'}`}
                     >
                       <mode.icon className="w-3.5 h-3.5" />
                       <span className="font-bold">{mode.label}</span>
                     </button>
                   ))}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : null}

      <div className={`flex-1 min-h-0 flex flex-col overflow-hidden ${transparent ? 'bg-transparent' : 'bg-white dark:bg-dark-surface'}`}>
        {viewType === 'classic' && renderClassic()}
        {viewType === 'timeline' && renderTimeline()}
        {viewType === 'list' && renderList()}
        {viewType === 'history' && renderHistory()}
      </div>

      {selectedEvent && (
        renderModal ? (
          renderModal(selectedEvent, () => setSelectedEvent(null))
        ) : (
          <Portal>
            <div data-layer="modal" className="fixed inset-0 bg-black/60 backdrop-blur-md z-modal flex items-center justify-center p-3 sm:p-4 animate-in fade-in duration-300">
              <div role="dialog" aria-modal="true" data-layer="modal" className="bg-white dark:bg-dark-surface rounded-3xl sm:rounded-[2.5rem] w-full max-w-lg max-h-[92dvh] flex flex-col shadow-2xl overflow-hidden animate-in zoom-in-95 duration-300 border border-white/20">
                <div className={`p-8 text-white relative ${
                  selectedEvent.type === 'medication' ? 'bg-blue-600' : 
                  selectedEvent.type === 'allergy' ? 'bg-red-600' : 'bg-indigo-600'
                }`}>
                  <button onClick={() => setSelectedEvent(null)} className="absolute top-6 right-6 p-2 hover:bg-white/20 rounded-full transition-colors">
                    <X className="w-5 h-5" />
                  </button>
                  <div className="flex items-center space-x-4 mb-2">
                    <div className="p-4 bg-white/20 rounded-2xl backdrop-blur-md border border-white/20">
                      {getEventIcon(selectedEvent.type)}
                    </div>
                    <div>
                      <h2 className="text-3xl font-black tracking-tight">{selectedEvent.title}</h2>
                      <p className="text-white/70 text-sm font-bold uppercase tracking-widest">{eventTypeLabel(selectedEvent.type)} {t('common.details')}</p>
                    </div>
                  </div>
                </div>
                
                <div className="p-6 sm:p-10 space-y-6 sm:space-y-8 overflow-y-auto overscroll-contain no-scrollbar flex-1 text-gray-900 dark:text-dark-text">
                  <div className="flex items-center space-x-6">
                    <div className="flex flex-col">
                      <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-1">{t('common.date')}</span>
                      <span className="text-lg font-black">{formatDate(selectedEvent.date, DATE_LONG)}</span>
                    </div>
                    <div className="w-px h-10 bg-gray-100 dark:bg-dark-border" />
                    <div className="flex flex-col">
                      <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-1">{t('common.time')}</span>
                      <span className="text-lg font-black">{selectedEvent.time && selectedEvent.time !== 'Unspecified' ? selectedEvent.time : t('common.all_day')}</span>
                    </div>
                  </div>
                  <div>
                    <h4 className="flex items-center space-x-2 text-[10px] font-black text-gray-400 uppercase tracking-widest mb-3">
                      <Info className="w-4 h-4" />
                      <span>{t('calendar.clinical_details')}</span>
                    </h4>
                    <div className="p-6 bg-gray-50 dark:bg-dark-bg rounded-4xl border border-gray-100 dark:border-dark-border">
                      <p className="leading-relaxed font-medium">
                        {selectedEvent.subtitle || t('calendar.no_clinical_details')}
                      </p>
                    </div>
                  </div>
                  {selectedEvent.type === 'medication' && selectedEvent.originalData?.reason && (
                    <div>
                      <h4 className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-3">{t('calendar.indication_reason')}</h4>
                      <p className="text-gray-600 dark:text-dark-muted italic leading-relaxed">"{selectedEvent.originalData.reason}"</p>
                    </div>
                  )}
                </div>
                <div className="p-8 bg-gray-50 dark:bg-dark-bg border-t border-gray-100 dark:border-dark-border flex justify-end space-x-4">
                  <button onClick={() => setSelectedEvent(null)} className="px-10 py-4 bg-white dark:bg-dark-surface border border-gray-200 dark:border-dark-border text-gray-900 dark:text-dark-text font-black text-xs uppercase tracking-widest rounded-2xl hover:bg-gray-100 dark:hover:bg-dark-border transition-all shadow-xs active:scale-95">
                    {t('common.dismiss')}
                  </button>
                  <button onClick={() => navigateToDetail(selectedEvent)} className="px-10 py-4 bg-brand-navy text-white font-black text-xs uppercase tracking-widest rounded-2xl hover:bg-black transition-all shadow-xl active:scale-95 flex items-center">
                    {t('calendar.go_to_record')}
                    <ChevronRight className="w-4 h-4 ml-2" />
                  </button>
                </div>
              </div>
            </div>
          </Portal>
        )
      )}
    </div>
  );
};
