/**
 * Unified Catalogs workspace — one screen for every catalog.
 *
 * Two-pane master-detail rework (Phase 3.5):
 *   Toolbar band  — CatalogTypeSelect (searchable) + scope + class chips +
 *                   view toggle + New. Replaces the old left rail so the list
 *                   + preview get the full remaining width. Item search is the
 *                   global page-search (header SearchLauncher) — this page opts
 *                   in via setIsPageSearchSupported and filters `items`
 *                   in-memory against `pageSearchTerm` (no local search box).
 *   List pane     — scrollable browser of items (selecting sets ?item=).
 *   Preview pane  — tabs (Info | Relations | custom) for the selected item,
 *                   rendered beside the list on desktop and as a full-screen
 *                   popup on small displays.
 *
 * Registry-driven: the catalog types come from `GET /catalogs`. The "concept"
 * type links out to the dedicated Taxonomy Manager.
 */
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Database, ArrowLeft, Info as InfoIcon, Edit3, History as HistoryIcon, ExternalLink, Trash2, RotateCcw } from 'lucide-react';
import PageHeader from '../../components/ui/PageHeader';
import { PageContainer } from '../../components/ui/PageContainer';
import { LoadingState } from '../../components/ui/LoadingState';
import { Portal } from '../../components/ui/Portal';
import { ScrollRegion } from '@neuronection/assistant-ui';
import { CatalogToolbar } from '../../components/catalog/CatalogToolbar';
import { CatalogBrowser } from '../../components/catalog/CatalogBrowser';
import { CatalogItemInfo } from '../../components/catalog/info/CatalogItemInfo';
import { PromoteScopeButton } from '../../components/catalog/PromoteScopeButton';
import { CatalogRelationsGraph } from '../../components/catalog/CatalogRelationsGraph';
import { CatalogRelationsIndex } from '../../components/catalog/CatalogRelationsIndex';
import { CatalogRelationsEditor } from '../../components/catalog/CatalogRelationsEditor';
import {
  createLinksFor,
  selectionsToLinkInputs,
} from '../../services/conceptEdges';
import type { CatalogSelection } from '../../types/catalog';
import { CatalogAuditHistoryModal } from '../../components/catalog/CatalogAuditHistoryModal';
import { FormModal } from '../../components/ui/FormModal';
import { getCatalogForm } from '../../components/catalog/forms/catalogForms';
import { toWritePayload } from './catalogWritePayload';
import { apiErrorDetail } from '../../utils/apiErrors';
import { CatalogOntologyGraph } from '../../components/catalog/CatalogOntologyGraph';
import { getCustomTabs } from '../../components/catalog/tabs/catalogTabs';
import { getFacetsForType } from '../../components/catalog/catalogFacetRegistry';
import { FilterBar, useFilterState, serializeFilterState, parseFilterState } from '../../components/ui/filters';
import { BiomarkerMigrationWatcher } from '../../components/biomarkers/BiomarkerMigrationWatcher';
import { ScopeBadge } from '../../components/catalog/ScopeBadge';
import {
  listCatalogTypes,
  listCatalogItems,
  getCatalogItem,
  createCatalogItem,
  updateCatalogItem,
  deleteCatalogItem,
} from '../../services/catalogService';
import { restoreConcept } from '../../services/conceptService';
import biomarkerService from '../../services/biomarkerService';
import type { BiomarkerReferenceRange } from '../../types/biomarker';
import type { CatalogItem, CatalogTypeMeta } from '../../types/catalog';
import type { ConceptKind } from '../../types/concept';
import { useAuthStore } from '../../store/slices/authSlice';
import { useUIStore } from '../../store/slices/uiSlice';
import { useMasterDetail } from '../../hooks/useMasterDetail';
import { useTranslation } from 'react-i18next';
import { toast } from 'react-toastify';
import { domainRouteForType } from '../../utils/domainRoute';

const INFO = 'info';
const RELATIONS = 'relations';
const MOBILE_BREAKPOINT = 1024;

export const CatalogWorkspace: React.FC = () => {
  const { t } = useTranslation();
  const [searchParams, setSearchParams] = useSearchParams();
  const { isLargeScreen } = useMasterDetail({ breakpoint: MOBILE_BREAKPOINT });
  const desktopTabBase = useId();
  const mobileTabBase = useId();

  const [types, setTypes] = useState<CatalogTypeMeta[]>([]);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState<string>(INFO);
  const [viewMode, setViewMode] = useState<'list' | 'card'>('list');
  // Graph mode is URL-driven (?view=graph) so it's routable, deep-linkable,
  // and survives refresh/back navigation.
  const graphMode: 'list' | 'graph' = searchParams.get('view') === 'graph' ? 'graph' : 'list';
  const setGraphMode = (mode: 'list' | 'graph') => {
    setSearchParams(
      (prev) => {
        if (mode === 'graph') prev.set('view', 'graph');
        else prev.delete('view');
        return prev;
      },
      { replace: true },
    );
  };

  // Unified exploration mode backing the toolbar's 3-way segmented control
  // (List | Cards | Graph). Graph is URL-driven (?view=graph); list/card are
  // the in-list rendering style. Selecting 'graph' switches to the ontology
  // graph view; selecting list/cards exits graph mode and sets the item style.
  const explorationMode: 'list' | 'card' | 'graph' = graphMode === 'graph' ? 'graph' : viewMode;
  const setExplorationMode = (mode: 'list' | 'card' | 'graph') => {
    if (mode === 'graph') {
      setGraphMode('graph');
    } else {
      setGraphMode('list');
      setViewMode(mode);
    }
  };

  // Graph-filter state — owned here so the toolbar's Filters button (mobile)
  // and badge can drive the same state the graph canvas + bottom sheet read.
  // Passed down to <CatalogOntologyGraph> as controlled props.
  const [graphActiveTypes, setGraphActiveTypes] = useState<Set<string>>(new Set());
  const [graphActiveKinds, setGraphActiveKinds] = useState<Set<ConceptKind>>(new Set());
  const [graphHiddenRelations, setGraphHiddenRelations] = useState<Set<string>>(new Set());
  const [graphHiddenKinds, setGraphHiddenKinds] = useState<string[]>([]);
  const [graphIncludeIsolated, setGraphIncludeIsolated] = useState(false);
  const [graphDepth, setGraphDepth] = useState(0);
  const [graphSelectedNode, setGraphSelectedNode] = useState<string | undefined>(undefined);
  const [graphFiltersOpen, setGraphFiltersOpen] = useState(false);

  // Active graph-filter dimension count — drives the toolbar Filters badge
  // (graph mode) and the sheet header badge. Counts sections, not chips.
  const graphActiveFilterCount =
    (graphActiveTypes.size > 0 ? 1 : 0) +
    (graphActiveKinds.size > 0 ? 1 : 0) +
    (graphHiddenRelations.size > 0 ? 1 : 0) +
    (graphHiddenKinds.length > 0 ? 1 : 0) +
    (graphIncludeIsolated ? 1 : 0) +
    (graphDepth > 0 && graphSelectedNode ? 1 : 0);

  // Items (owned here so the browser, preview Info + Relations tabs share).
  const [items, setItems] = useState<CatalogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [itemsLoading, setItemsLoading] = useState(false);

  // Anatomy-only: taxonomy-class options for the (server-side) class facet.
  // Fetched on type-switch; the kind facet for concepts uses static enum
  // options (no fetch needed).
  const [anatomyClasses, setAnatomyClasses] = useState<
    { slug: string; name: string }[]
  >([]);

  // Edit + audit modal state (owned here so the browser + preview can open it).
  const [editing, setEditing] = useState<CatalogItem | null>(null);
  const [isNew, setIsNew] = useState(false);
  const [saving, setSaving] = useState(false);
  // Bumped after a save so the Relations graph refetches (it fetches once per
  // item selection and would otherwise stay stale until re-selected).
  const [relationsRevision, setRelationsRevision] = useState(0);
  const [historyItem, setHistoryItem] = useState<{ id: string; name: string } | null>(null);

  const showConfirmation = useUIStore((s) => s.showConfirmation);
  const pageSearchTerm = useUIStore((s) => s.pageSearchTerm);
  const setPageSearchTerm = useUIStore((s) => s.setPageSearchTerm);
  const setIsPageSearchSupported = useUIStore((s) => s.setIsPageSearchSupported);
  const currentUserId = useAuthStore((s) => s.user?.id ?? null);
  const currentUserRole = useAuthStore((s) => s.user?.role ?? null);

  /** Left-rail scope filter: '' (all) | 'system' | 'tenant' | 'mine'. */
  const [scopeFilter, setScopeFilter] = useState<string>('');

  const activeType = searchParams.get('type') || '';
  // Concepts are a curated taxonomy — USER role cannot create/edit (AD-9).
  // Other catalog types allow USER to create user-scope items.
  const canCreate = activeType === 'concept'
    ? currentUserRole !== 'USER' && currentUserRole !== null
    : true;
  const itemId = searchParams.get('item') || '';

  // Facet filters (registry-driven). Concept gets kind (server) + status;
  // anatomy gets class (server, options fetched below); biomarker/allergy/
  // vaccine/medication get their client-side facets. Client-mode predicates
  // run over the loaded items; server-mode params are merged into the API
  // call. Filter state is synced to the ?f= URL param so filters survive
  // refresh/back.
  const facets = useMemo(
    () => getFacetsForType(activeType, { classOptions: anatomyClasses }),
    [activeType, anatomyClasses],
  );
  const catalogFilter = useFilterState<CatalogItem>(facets, {
    initialState: parseFilterState(facets, searchParams.get('f') || ''),
  });
  // Destructure the memoized methods so effect/useMemo deps reference stable
  // bare identifiers (satisfies react-hooks/exhaustive-deps without behavior
  // change — these are useCallback-stable in useFilterState).
  const { applyFilters, clearAll } = catalogFilter;

  // Persist filter state to the ?f= URL param (replace, not push).
  useEffect(() => {
    const str = serializeFilterState(facets, catalogFilter.state);
    setSearchParams(
      (prev) => {
        if (str) prev.set('f', str);
        else prev.delete('f');
        return prev;
      },
      { replace: true },
    );
  }, [catalogFilter.state, facets, setSearchParams]);

  // Register this page as a page-search provider (the header SearchLauncher
  // then filters the loaded items in-memory via `pageSearchTerm`). Cleared on
  // unmount so other pages aren't affected.
  useEffect(() => {
    setIsPageSearchSupported(true);
    return () => {
      setIsPageSearchSupported(false);
      setPageSearchTerm('');
    };
  }, [setIsPageSearchSupported, setPageSearchTerm]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        const resp = await listCatalogTypes();
        if (cancelled) return;
        setTypes(resp.types);
        if (!activeType && resp.types.length > 0) {
          setSearchParams({ type: resp.types[0].type }, { replace: true });
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const active = types.find((tg) => tg.type === activeType) || null;
  const customTabs = useMemo(() => (active ? getCustomTabs(active.type) : []), [active]);

  const PAGE_SIZE = 50;
  const isMineScope = scopeFilter === 'mine';

  // Backend pagination cursor (how many items the server has handed us),
  // tracked separately from `items.length` because deep-link injection (see
  // the effect below) prepends an out-of-page item. Using items.length as the
  // next offset in that case would skip a real item, so load/loadMore advance
  // this ref from the server response sizes instead.
  const offsetRef = useRef(0);
  // Item ids that 404/403'd on the single-item fetch — don't keep retrying the
  // injection on every list mutation. Cleared on catalog-type change.
  const knownMissingRef = useRef<Set<string>>(new Set());

  // Server-side facet params (kind for concepts, class for anatomy/…).
  // Stringified for a stable dependency so client-side facet toggles don't
  // trigger a refetch — only server-facet changes do.
  const serverFilterKey = JSON.stringify(catalogFilter.serverParams);

  const load = useCallback(async () => {
    if (!activeType) return;
    setItemsLoading(true);
    try {
      const resp = await listCatalogItems(activeType, {
        // 'mine' is a client-side ownership filter over the user-scope set, so
        // fetch it all in one shot (no pagination — offset would be wrong).
        scope: isMineScope ? 'user' : scopeFilter || undefined,
        ...catalogFilter.serverParams,
        include: 'relations',
        limit: isMineScope ? 500 : PAGE_SIZE,
        offset: 0,
      });
      setItems(resp.items);
      setTotal(resp.total);
      offsetRef.current = resp.items.length;
    } catch {
      setItems([]);
      setTotal(0);
      offsetRef.current = 0;
    } finally {
      setItemsLoading(false);
    }
    // serverFilterKey (not serverParams) is the dep so toggling a client-side
    // facet doesn't refetch — only server-facet changes do.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeType, scopeFilter, serverFilterKey, isMineScope]);

  const [loadingMore, setLoadingMore] = useState(false);
  const loadMore = useCallback(async () => {
    if (!activeType || loadingMore || isMineScope) return;
    setLoadingMore(true);
    try {
      const resp = await listCatalogItems(activeType, {
        scope: scopeFilter || undefined,
        ...catalogFilter.serverParams,
        include: 'relations',
        limit: PAGE_SIZE,
        offset: offsetRef.current,
      });
      offsetRef.current += resp.items.length;
      // Dedup against what we already show: a deep-linked item is injected at
      // the top of the list, so its natural copy would reappear on its real
      // page — drop it there to avoid showing the card twice.
      setItems((prev) => {
        const seen = new Set(prev.map((it) => String(it.id)));
        const fresh = resp.items.filter((it) => !seen.has(String(it.id)));
        return fresh.length ? [...prev, ...fresh] : prev;
      });
    } catch {
      /* ignore — keep what we have */
    } finally {
      setLoadingMore(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeType, scopeFilter, serverFilterKey, loadingMore, isMineScope]);

  useEffect(() => {
    load();
  }, [load]);

  // Deep-link support: when arriving with ?item=Y and Y isn't in the loaded
  // page (it lives on a later page), fetch it directly and prepend it so the
  // preview + list can render it without the user paging through "Load more".
  // Runs after `load` settles and re-checks after every items mutation; the
  // presence guard + knownMissingRef keep it from looping or refetching.
  useEffect(() => {
    if (!activeType || !itemId || itemsLoading) return;
    if (knownMissingRef.current.has(itemId)) return;
    if (items.some((it) => String(it.id) === itemId)) return;
    let cancelled = false;
    (async () => {
      try {
        const single = await getCatalogItem(activeType, itemId);
        if (cancelled || !single || single.id == null) return;
        const asItem = single as unknown as CatalogItem;
        setItems((prev) =>
          prev.some((it) => String(it.id) === String(asItem.id))
            ? prev
            : [asItem, ...prev],
        );
      } catch (e: any) {
        // 404/403 — the item is gone or not visible to this user. Record it so
        // we don't refetch on every subsequent list mutation.
        const status = e?.response?.status;
        if (status === 404 || status === 403) knownMissingRef.current.add(itemId);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeType, itemId, items, itemsLoading]);

  /** In-memory filters: 'mine' ownership + page-search + facet filters, over the loaded items. */
  const filteredItems = useMemo(() => {
    let result = items;
    if (isMineScope) {
      result = result.filter((it) =>
        it.created_by && currentUserId ? it.created_by === currentUserId : false,
      );
    }
    const q = pageSearchTerm.trim().toLowerCase();
    if (q) {
      result = result.filter((it) => {
        const name = (it.name || it.slug || it.id || '').toString().toLowerCase();
        const desc = it.description ? String(it.description).toLowerCase() : '';
        return name.includes(q) || desc.includes(q);
      });
    }
    result = applyFilters(result);
    return result;
  }, [items, isMineScope, pageSearchTerm, currentUserId, applyFilters]);

  /** More pages available on the backend (only meaningful for non-'mine'). */
  const hasMore = !isMineScope && items.length < total;

  // Reset selection + tab + filters when the catalog type changes.
  useEffect(() => {
    setTab(INFO);
    clearAll();
    knownMissingRef.current.clear();
  }, [activeType, clearAll]);

  // Anatomy-only: fetch the anatomy_class concepts that back the (server-side)
  // class facet options. Concept kind options are static (enum), so no fetch.
  useEffect(() => {
    if (activeType !== 'anatomy') {
      setAnatomyClasses([]);
      return;
    }
    let cancelled = false;
    listCatalogItems('concept', { kind: 'anatomy_class', limit: 50 })
      .then((resp) => {
        if (cancelled) return;
        setAnatomyClasses(
          resp.items.map((it) => ({
            slug: String(it.slug),
            name: String(it.name ?? it.slug),
          })),
        );
      })
      .catch(() => {
        if (!cancelled) setAnatomyClasses([]);
      });
    return () => {
      cancelled = true;
    };
  }, [activeType]);

  const selectType = (type: string) => {
    setSearchParams({ type }, { replace: true });
  };

  const selectItem = useCallback(
    (id: string, type?: string | null) => {
      setSearchParams(
        (prev) => {
          // When a cross-catalog node carries its own type (e.g. clicking a
          // biomarker node from the concept graph), switch the catalog type so
          // the item resolves under the correct browser.
          if (type && type !== activeType) prev.set('type', type);
          if (id) prev.set('item', id);
          else prev.delete('item');
          return prev;
        },
        { replace: true },
      );
    },
    [activeType, setSearchParams],
  );

  const domainRoute = (item: CatalogItem): string | null =>
    domainRouteForType(
      activeType,
      String(item.id),
      item.slug ? String(item.slug) : undefined,
    );

  const performSave = async () => {
    if (!editing || saving) return;
    setSaving(true);
    try {
      // One write path for every catalog type (plan A Phase 2 — ADR 0055 D5):
      // the generic /catalogs/{type} routes, with the payload filtered to the
      // type's declared create/update fields (the backend schemas are
      // extra="forbid"). Updates send only the changed keys — the backend
      // patches via exclude_unset and several update schemas reject
      // server-echoed values (e.g. biomarker value_type).
      const mode = isNew ? 'create' : 'update';
      // Update diffs against the original row. When the row is not in the
      // loaded page (deep-link edit, list filtered since), fetch the current
      // row — toWritePayload refuses to build a full-field body without a
      // baseline (server-echoed values like biomarker value_type would 422).
      const original = isNew
        ? null
        : ((items.find((it) => String(it.id) === String(editing.id)) ??
          (await getCatalogItem(activeType, String(editing.id)).catch(() => null))) as
          | CatalogItem
          | null);
      const payload = toWritePayload(activeType, editing, mode, active?.write, original);
      let savedId: string | undefined;
      if (isNew) {
        const created = await createCatalogItem(activeType, payload);
        savedId = created?.id ? String(created.id) : undefined;
      } else {
        savedId = String(editing.id);
        const saved = await updateCatalogItem(activeType, savedId, payload);
        // Patch the returned row into the local list so the Info preview
        // reflects the edit immediately (the response is the updated item).
        setItems((prev) =>
          prev.map((it) =>
            String(it.id) === String(saved.id) ? { ...it, ...saved } : it,
          ),
        );
      }
      // Biomarker stratified reference ranges (audit B9/F3): the editor works
      // in draft mode (so ranges can be set on first create too). Reconcile
      // them against the server now that the biomarker has an id.
      if (activeType === 'biomarker' && savedId) {
        const desiredRanges = (editing.reference_ranges as any[]) ?? [];
        // Skip the sync entirely when there's nothing to create and the
        // biomarker is brand new (avoids a pointless list call).
        if (!isNew || desiredRanges.length > 0) {
          await biomarkerService.syncReferenceRanges(
            savedId,
            desiredRanges as BiomarkerReferenceRange[],
          );
        }
      }
      // Persist deferred graph links (create-mode only — edit mode uses
      // CatalogRelationsEditor which persists immediately). Best-effort; per-
      // link failures don't abort the save. The srcType comes from the active
      // catalog descriptor's edge_endpoint_type.
      const pendingLinks = (editing as any).links as CatalogSelection[] | undefined;
      if (isNew && savedId && active?.edge_endpoint_type && pendingLinks && pendingLinks.length > 0) {
        await createLinksFor(
          active.edge_endpoint_type,
          savedId,
          selectionsToLinkInputs(pendingLinks),
        );
      }
      toast.success(t('common.save_success', 'Saved'));
      setEditing(null);
      setIsNew(false);
      // Nudge the Relations graph to refetch (edges may have changed via the
      // inline editor, and the graph wouldn't reload otherwise).
      setRelationsRevision((n) => n + 1);
      // Full refresh reconciles relation_count/breakdown + pagination.
      load();
    } catch (e: any) {
      // Previously this was `catch { /* toast */ }` — a silent swallow that
      // hid backend errors (e.g. a 409/400 from the write service), so edits appeared to do
      // nothing. Surface the backend detail instead (or the payload-builder's
      // own fail-loud message when no request was ever sent). A 422 array
      // `detail` renders as its first readable `field: msg` (see
      // `apiErrorDetail`).
      toast.error(
        apiErrorDetail(e) ??
          ((e?.message as string | undefined) ||
            t('common.save_failed', 'Could not save')),
      );
    } finally {
      setSaving(false);
    }
  };

  const handleSave = () => {
    if (!editing || saving) return;

    // Flip of is_telemetry on an existing biomarker triggers a FHIR↔
    // TimescaleDB data migration on the backend — warn before committing.
    if (!isNew && activeType === 'biomarker' && editing.id) {
      const original = items.find(
        (it) => String(it.id) === String(editing.id),
      );
      const originalTelemetry = Boolean(original?.is_telemetry);
      const draftTelemetry = Boolean(editing.is_telemetry);
      if (originalTelemetry !== draftTelemetry) {
        showConfirmation({
          title: t('biomarkers.migration_confirm_title', 'Migrate Telemetry Data?'),
          message: t(
            'biomarkers.migration_confirm_message',
            "Warning: Changing this biomarker's telemetry type will migrate all existing historical data between databases. This could take a while for large datasets. Are you sure you want to continue?",
          ),
          confirmLabel: t('biomarkers.migration_confirm_button', 'Yes, Migrate Data'),
          cancelLabel: t('common.cancel', 'Cancel'),
          confirmVariant: 'danger',
          onConfirm: performSave,
        });
        return;
      }
    }

    performSave();
  };

  const handleDelete = (item: CatalogItem) => {
    showConfirmation({
      title: t('common.delete'),
      message: t('catalogs.delete_confirm', { name: String(item.name ?? item.id) }),
      confirmLabel: t('common.delete'),
      confirmVariant: 'danger',
      onConfirm: async () => {
        try {
          await deleteCatalogItem(activeType, String(item.id));
          toast.success(t('common.delete_success', 'Deleted'));
          load();
        } catch (e: any) {
          const detail = e?.response?.data?.detail;
          toast.error(
            typeof detail === 'string'
              ? detail
              : t('common.delete_failed', 'Could not delete'),
          );
        }
      },
    });
  };

  /**
   * Undo a concept's soft retire. Concepts are the only restorable catalog
   * type — the generic `/catalogs` layer has no restore route (deletes are
   * hard for the five scope-tiered catalogs), so this calls the concept
   * domain endpoint explicitly.
   */
  const handleRestore = async (item: CatalogItem) => {
    try {
      await restoreConcept(String(item.id));
      toast.success(t('catalogs.restore_success', 'Restored'));
      load();
    } catch (e: any) {
      const detail = e?.response?.data?.detail;
      toast.error(
        typeof detail === 'string'
          ? detail
          : t('catalogs.restore_failed', 'Could not restore'),
      );
    }
  };

  const labelField = useCallback(
    (item: CatalogItem): string =>
      String(item.name || item.slug || item.id || 'Unnamed'),
    [],
  );

  const selectedItem = useMemo(
    () => (itemId ? items.find((it) => String(it.id) === itemId) ?? null : null),
    [items, itemId],
  );

  // Keyboard shortcuts when an item is selected: e=edit, r=relations,
  // h=history, Esc=clear selection. Ignored while typing in a field/editable
  // so the keys pass through to the input.
  useEffect(() => {
    if (!selectedItem) return;
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      const tag = el?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el?.isContentEditable) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      switch (e.key.toLowerCase()) {
        case 'e':
          setEditing({ ...selectedItem });
          setIsNew(false);
          break;
        case 'r':
          setTab(RELATIONS);
          break;
        case 'h':
          setHistoryItem({ id: String(selectedItem.id), name: labelField(selectedItem) });
          break;
        case 'escape':
          selectItem('');
          break;
        default:
          return;
      }
      e.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selectedItem, selectItem, labelField]);

  const allTabs = [{ id: INFO, label: t('catalogs.tab_info', 'Info') }, { id: RELATIONS, label: t('catalogs.tab_relations', 'Relations') }, ...customTabs.map((ct) => ({ id: ct.id, label: t(ct.labelKey, ct.labelFallback) }))];

  /** The preview body (shared by desktop detail pane + mobile popup). */
  const renderPreviewBody = () => {
    if (tab === INFO) {
      return (
        <CatalogItemInfo
          item={selectedItem}
          total={total}
          catalogType={active?.type}
          onJumpRelations={() => setTab(RELATIONS)}
          hideHeader
        />
      );
    }
    if (tab === RELATIONS) {
      return itemId && selectedItem ? (
        <CatalogRelationsGraph
          key={itemId}
          catalogType={active!.type}
          itemId={itemId}
          itemLabel={labelField(selectedItem)}
          refreshKey={relationsRevision}
        />
      ) : (
        <CatalogRelationsIndex items={items} onSelectItem={selectItem} />
      );
    }
    const ct = customTabs.find((c) => c.id === tab);
    if (!ct || !active) return null;
    const TabComponent = ct.Component;
    return <TabComponent typeMeta={active} />;
  };

  /** Tab strip for the preview pane (desktop and mobile instances get unique ids). */
  const renderTabs = (instance: 'desktop' | 'mobile') => {
    const baseId = instance === 'desktop' ? desktopTabBase : mobileTabBase;
    const handleTabKeyDown = (
      event: React.KeyboardEvent<HTMLButtonElement>,
      index: number,
    ) => {
      let nextIndex: number;
      if (event.key === 'ArrowLeft') {
        nextIndex = (index - 1 + allTabs.length) % allTabs.length;
      } else if (event.key === 'ArrowRight') {
        nextIndex = (index + 1) % allTabs.length;
      } else if (event.key === 'Home') {
        nextIndex = 0;
      } else if (event.key === 'End') {
        nextIndex = allTabs.length - 1;
      } else {
        return;
      }
      event.preventDefault();
      setTab(allTabs[nextIndex].id);
      document.getElementById(`${baseId}-tab-${nextIndex}`)?.focus();
    };
    return (
      <div
        role="tablist"
        aria-label={t('a11y.catalog_tabs')}
        className="flex flex-wrap gap-1 border-b border-gray-200 dark:border-gray-700"
      >
        {allTabs.map((tb, index) => (
          <button
            key={tb.id}
            type="button"
            id={`${baseId}-tab-${index}`}
            role="tab"
            aria-selected={tab === tb.id}
            aria-controls={`${baseId}-tabpanel`}
            tabIndex={tab === tb.id ? 0 : -1}
            onClick={() => setTab(tb.id)}
            onKeyDown={(event) => handleTabKeyDown(event, index)}
            className={`px-4 py-2 text-sm font-medium border-b-2 -mb-px ${
              tab === tb.id
                ? 'border-blue-500 text-blue-600 dark:text-blue-400'
                : 'border-transparent text-gray-500 hover:text-gray-700'
            }`}
          >
            {tb.label}
          </button>
        ))}
      </div>
    );
  };

  /** The preview pane (desktop detail column). */
  const renderPreviewPane = (extraClass = '') => (
    <div
      className={`flex flex-col w-full h-full min-h-0 bg-white dark:bg-gray-800 rounded-xl border border-gray-200 dark:border-gray-700 overflow-hidden ${extraClass}`}
    >
      <div className="shrink-0 px-4 pt-3">
        {/* Selected-item context line + actions */}
        <div className="flex items-center gap-2 mb-2 min-w-0">
          <div className="flex items-center gap-2 min-w-0 flex-1">
            {selectedItem ? (
              <>
                <span className="text-sm font-semibold truncate">
                  {labelField(selectedItem)}
                </span>
                <ScopeBadge
                  scope={selectedItem.scope}
                  created_by={selectedItem.created_by}
                  currentUserId={currentUserId}
                />
              </>
            ) : (
              <span className="text-xs text-gray-400 flex items-center gap-1.5">
                <InfoIcon className="w-3.5 h-3.5" />
                {t('catalogs.preview_none', 'Select an item to preview')}
              </span>
            )}
          </div>
          {selectedItem && (
            <div className="flex items-center gap-0.5 shrink-0">
              <button
                onClick={() => {
                  setEditing({ ...selectedItem });
                  setIsNew(false);
                }}
                title={t('catalogs.edit', 'Edit')}
                className="p-1.5 text-gray-500 dark:text-gray-400 hover:text-blue-600 dark:hover:text-blue-400 hover:bg-gray-100 dark:hover:bg-gray-700 rounded-md"
              >
                <Edit3 className="w-4 h-4" />
              </button>
              <PromoteScopeButton
                catalogType={activeType}
                itemId={String(selectedItem.id)}
                currentScope={selectedItem.scope}
                onPromoted={() => load()}
              />
              <button
                onClick={() =>
                  setHistoryItem({ id: String(selectedItem.id), name: labelField(selectedItem) })
                }
                title={t('catalogs.audit_history_title', 'History')}
                className="p-1.5 text-gray-500 dark:text-gray-400 hover:text-indigo-600 dark:hover:text-indigo-400 hover:bg-gray-100 dark:hover:bg-gray-700 rounded-md"
              >
                <HistoryIcon className="w-4 h-4" />
              </button>
              <button
                onClick={() => handleDelete(selectedItem)}
                title={t('common.delete', 'Delete')}
                className="p-1.5 text-gray-500 dark:text-gray-400 hover:text-red-600 dark:hover:text-red-400 hover:bg-gray-100 dark:hover:bg-gray-700 rounded-md"
              >
                <Trash2 className="w-4 h-4" />
              </button>
              {activeType === 'concept' && selectedItem.status === 'retired' && (
                <button
                  onClick={() => handleRestore(selectedItem)}
                  title={t('catalogs.restore', 'Restore')}
                  className="p-1.5 text-gray-500 dark:text-gray-400 hover:text-green-600 dark:hover:text-green-400 hover:bg-gray-100 dark:hover:bg-gray-700 rounded-md"
                >
                  <RotateCcw className="w-4 h-4" />
                </button>
              )}
              {domainRoute(selectedItem) && (
                <a
                  href={domainRoute(selectedItem)!}
                  title={t('catalogs.open_in_domain', 'Open in domain view')}
                  className="p-1.5 text-gray-500 dark:text-gray-400 hover:text-blue-600 dark:hover:text-blue-400 hover:bg-gray-100 dark:hover:bg-gray-700 rounded-md"
                >
                  <ExternalLink className="w-4 h-4" />
                </a>
              )}
            </div>
          )}
        </div>
        {renderTabs('desktop')}
      </div>
      <div
        id={`${desktopTabBase}-tabpanel`}
        role="tabpanel"
        aria-labelledby={`${desktopTabBase}-tab-${Math.max(0, allTabs.findIndex((tb) => tb.id === tab))}`}
        className="flex-1 min-h-0 flex flex-col"
      >
      <ScrollRegion
        label={t('a11y.catalog_preview')}
        className="flex-1 min-h-0 p-4 custom-scrollbar"
      >
        {activeType === 'biomarker' && selectedItem && (
          <BiomarkerMigrationWatcher
            biomarkerId={String(selectedItem.id)}
            refreshKey={relationsRevision}
            seed={
              (selectedItem as Record<string, any>).meta_data as
                | {
                    migration_status?: string;
                    migration_progress?: number;
                    migration_error?: string;
                  }
                | undefined
            }
            onBiomarkerUpdated={(updated) =>
              setItems((prev) =>
                prev.map((it) =>
                  String(it.id) === String(updated.id)
                    ? { ...it, ...updated }
                    : it,
                ),
              )
            }
          />
        )}
        {renderPreviewBody()}
      </ScrollRegion>
      </div>
    </div>
  );

  /** Mobile full-screen preview popup (Portal overlay). */
  const renderMobilePopup = () => (
    <Portal>
      <div
        role="region"
        aria-label={t('a11y.catalog_preview_region')}
        className="fixed inset-0 z-modal flex flex-col bg-white dark:bg-gray-900 animate-in fade-in slide-in-from-bottom-4 duration-200"
      >
        <div className="shrink-0 flex items-center gap-2 px-3 py-3 border-b border-gray-200 dark:border-gray-700">
          <button
            onClick={() => selectItem('')}
            className="flex items-center gap-1.5 px-2 py-1.5 text-sm font-medium rounded-lg hover:bg-gray-100 dark:hover:bg-gray-800"
          >
            <ArrowLeft className="w-4 h-4" />
            {t('catalogs.back_to_list', 'Back to list')}
          </button>
          <span className="text-sm font-semibold truncate flex-1">
            {selectedItem ? labelField(selectedItem) : ''}
          </span>
          {selectedItem && (
            <div className="flex items-center gap-1 shrink-0">
              <button
                onClick={() => {
                  setEditing({ ...selectedItem });
                  setIsNew(false);
                }}
                className="p-1.5 text-gray-500 hover:text-blue-500"
                title={t('catalogs.edit', 'Edit')}
              >
                <Edit3 className="w-4 h-4" />
              </button>
              <button
                onClick={() =>
                  setHistoryItem({ id: String(selectedItem.id), name: labelField(selectedItem) })
                }
                className="p-1.5 text-gray-500 hover:text-indigo-500"
                title={t('catalogs.audit_history_title', 'History')}
              >
                <HistoryIcon className="w-4 h-4" />
              </button>
              <button
                onClick={() => handleDelete(selectedItem)}
                className="p-1.5 text-gray-500 hover:text-red-500"
                title={t('common.delete', 'Delete')}
              >
                <Trash2 className="w-4 h-4" />
              </button>
            </div>
          )}
        </div>
        <div className="shrink-0 px-3 pt-2">{renderTabs('mobile')}</div>
        <div
          id={`${mobileTabBase}-tabpanel`}
          role="tabpanel"
          aria-labelledby={`${mobileTabBase}-tab-${Math.max(0, allTabs.findIndex((tb) => tb.id === tab))}`}
          className="flex-1 min-h-0 flex flex-col"
        >
          <ScrollRegion
            label={t('a11y.catalog_preview')}
            className="flex-1 min-h-0 p-3"
          >
          {activeType === 'biomarker' && selectedItem && (
            <BiomarkerMigrationWatcher
              biomarkerId={String(selectedItem.id)}
              refreshKey={relationsRevision}
              seed={
                (selectedItem as Record<string, any>).meta_data as
                  | {
                      migration_status?: string;
                      migration_progress?: number;
                      migration_error?: string;
                    }
                  | undefined
              }
              onBiomarkerUpdated={(updated) =>
                setItems((prev) =>
                  prev.map((it) =>
                    String(it.id) === String(updated.id)
                      ? { ...it, ...updated }
                      : it,
                  ),
                )
              }
            />
          )}
          {renderPreviewBody()}
          </ScrollRegion>
        </div>
      </div>
    </Portal>
  );

  return (
    <PageContainer>
      <PageHeader
        title={t('catalogs.title', 'Catalogs')}
        subtitle={t('catalogs.subtitle', 'Browse and manage every clinical reference catalog')}
        icon={<Database className="w-8 h-8" />}
        breadcrumbs={[{ label: t('catalogs.title', 'Catalogs') }]}
      />

      {loading ? (
        <LoadingState variant="section" message={t('catalogs.loading', 'Loading catalogs…')} />
      ) : (
        <>
          {/* Consolidated toolbar band */}
          <div className="shrink-0">
            <CatalogToolbar
              types={types}
              activeType={activeType}
              onSelectType={selectType}
              scopeFilter={scopeFilter}
              onScopeChange={setScopeFilter}
              explorationMode={explorationMode}
              onExplorationModeChange={setExplorationMode}
              onNew={canCreate ? () => {
                setEditing({ name: '' });
                setIsNew(true);
              } : undefined}
              canExportSeeds={currentUserRole === 'SYSTEM_ADMIN'}
              filterBar={explorationMode !== 'graph' && facets.length > 0 ? (
                <FilterBar<CatalogItem>
                  facets={facets}
                  filter={catalogFilter}
                  items={items}
                  showActivePills
                />
              ) : undefined}
              hasActiveFilters={explorationMode === 'graph' ? graphActiveFilterCount > 0 : catalogFilter.isActive}
              onFiltersClick={explorationMode === 'graph' ? () => setGraphFiltersOpen((v) => !v) : undefined}
            />
          </div>

          {active ? (
            graphMode === 'graph' ? (
              /* Whole cross-catalog ontology graph view */
              <div className="flex-1 min-h-0">
                <CatalogOntologyGraph
                  refreshKey={relationsRevision}
                  onFocusNode={(node) => {
                    selectItem(node.id, node.type ?? undefined);
                  }}
                  activeTypes={graphActiveTypes}
                  setActiveTypes={setGraphActiveTypes}
                  activeKinds={graphActiveKinds}
                  setActiveKinds={setGraphActiveKinds}
                  hiddenRelations={graphHiddenRelations}
                  setHiddenRelations={setGraphHiddenRelations}
                  hiddenKinds={graphHiddenKinds}
                  setHiddenKinds={setGraphHiddenKinds}
                  includeIsolated={graphIncludeIsolated}
                  setIncludeIsolated={setGraphIncludeIsolated}
                  depth={graphDepth}
                  setDepth={setGraphDepth}
                  selectedNode={graphSelectedNode}
                  setSelectedNode={setGraphSelectedNode}
                  filtersOpen={graphFiltersOpen}
                  onFiltersOpenChange={setGraphFiltersOpen}
                  activeFilterCount={graphActiveFilterCount}
                />
              </div>
            ) : (
            <div className="flex gap-4 flex-1 min-h-0">
              {/* List pane */}
              <div className="w-full lg:w-[42%] xl:w-[38%] shrink-0 flex flex-col min-h-0">
                  <CatalogBrowser
                    key={active.type}
                    items={filteredItems}
                    loading={itemsLoading}
                    total={isMineScope ? filteredItems.length : total}
                    viewMode={viewMode}
                    searchTerm={pageSearchTerm}
                    selectedItemId={itemId || undefined}
                    onSelectItem={selectItem}
                    domainRoute={domainRoute}
                    hasMore={hasMore}
                    onLoadMore={loadMore}
                    loadingMore={loadingMore}
                    onScopeClick={(s) => setScopeFilter((prev) => (prev === s ? '' : s))}
                    onClassClick={(value) => {
                      // Concepts filter by kind; other catalogs by class. Both
                      // are server-side facets now, so toggling refetches.
                      const facetId = activeType === 'concept' ? 'kind' : 'class';
                      catalogFilter.toggle(facetId, value);
                    }}
                    activeScope={scopeFilter}
                    activeClasses={(() => {
                      const facetId = activeType === 'concept' ? 'kind' : 'class';
                      const v = catalogFilter.state[facetId];
                      return v && v.kind === 'multi' ? v.values : [];
                    })()}
                    hasActiveFilters={!!pageSearchTerm || !!scopeFilter || catalogFilter.isActive}
                    onClearFilters={() => {
                      setPageSearchTerm('');
                      setScopeFilter('');
                      clearAll();
                    }}
                  />
                </div>

                {/* Preview pane (desktop only) */}
                {isLargeScreen && (
                  <div className="hidden lg:flex flex-1 min-h-0">
                    {renderPreviewPane()}
                  </div>
                )}
            </div>
            )
          ) : (
            <p className="text-sm text-gray-500">{t('catalogs.select_type', 'Select a catalog type.')}</p>
          )}
        </>
      )}

      {/* Mobile full-screen preview popup */}
      {!isLargeScreen && selectedItem && active && renderMobilePopup()}

      {/* Audit history modal */}
      <CatalogAuditHistoryModal
        type={activeType}
        itemId={historyItem?.id ?? null}
        itemName={historyItem?.name}
        onClose={() => setHistoryItem(null)}
      />

      {/* Edit modal */}
      {editing && active && (() => {
        const ItemForm = getCatalogForm(active.type);
        const editingId = editing.id ? String(editing.id) : null;
        return (
          <FormModal
            open
            onOpenChange={(o) => {
              if (!o) {
                setEditing(null);
                setIsNew(false);
              }
            }}
            title={`${isNew ? t('catalogs.create', 'Create') : t('catalogs.edit', 'Edit')} ${active.type}`}
            onSubmit={handleSave}
            submitting={saving}
            submitLabel={saving ? t('common.saving', 'Saving…') : t('common.save', 'Save')}
            cancelLabel={t('common.cancel', 'Cancel')}
            bodyClassName="px-6 py-4 space-y-4"
          >
            <ItemForm
              typeMeta={active}
              values={editing}
              mode={isNew ? 'create' : 'edit'}
              onChange={(patch) => setEditing({ ...editing, ...patch })}
            />

            {!isNew && editingId && (
              <div className="border-t border-gray-100 dark:border-gray-700 pt-4">
                <CatalogRelationsEditor typeMeta={active} itemId={editingId} />
              </div>
            )}
            {/* Create-mode LinksSection is rendered INSIDE each catalog form
                (catalog/forms/*.tsx) so the workspace and the HITL handler
                share one source of truth. The form reads `values.links` and
                emits `onChange({links: next})`; performSave persists them via
                createLinksFor after the primary create returns savedId. */}
          </FormModal>
        );
      })()}
    </PageContainer>
  );
};

export default CatalogWorkspace;
