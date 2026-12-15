import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  Archive,
  ArrowLeft,
  Copy,
  Sparkles,
  Star,
  Trash2,
  Upload,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  archivePersona,
  createPersonaForScope,
  deletePersonaForScope,
  diffPersona,
  discardPersonaDraft,
  duplicatePersona,
  duplicatePersonaForScope,
  getAdminDefault,
  getPersonaBootstrap,
  getPersonaForScope,
  getPersonaLocales,
  getPersonaLocalesForScope,
  getPersonaTools,
  listPersonaTools,
  listPersonaVersions,
  personaErrorDetail,
  previewPersona,
  publishPersona,
  restorePersonaVersion,
  reviewPersonaLocale,
  setAdminDefault,
  setAdminDefaultLock,
  setPersonaDefault,
  updatePersonaForScope,
  type Persona,
  type PersonaDefault,
  type PersonaDiff,
  type PersonaPreview,
  type PersonaTool,
  type PersonaVersion,
} from '../../../api/personas';
import {
  personaEditorPath,
  personaListPath,
} from '../../../config/settingsRoutes';
import { SHIPPED_LOCALES } from '../../../lib/locales';
import { uiLocaleOptions } from '../../../lib/uiLanguages';
import { useAccessStore } from '../../../store/slices/accessSlice';
import {
  AdminResourceEditor,
  Button,
  ConfirmationModal,
  Input,
  PersonaAccentPicker,
  PersonaAvatarPicker,
  PersonaIconPicker,
  PersonaLocalesEditor,
  PersonaPublishDialog,
  PersonaResponseLanguageField,
  PersonaTagEditor,
  PersonaVersionHistory,
  SettingsPageHeader,
  Skeleton,
  TemplatePromptField,
  TextDiffView,
  Textarea,
  ToolAccessMatrix,
  type PersonaLocaleRow,
  type ToolAccessMatrixLabels,
} from './personaUi';
import {
  PERSONA_DESCRIPTION_MAX,
  PERSONA_ICON_OPTIONS,
  PERSONA_LOCALE_DESCRIPTION_MAX,
  PERSONA_LOCALE_NAME_MAX,
  PERSONA_LOCALE_NOTES_MAX,
  PERSONA_MAX_TAGS,
  PERSONA_NAME_MAX,
  PERSONA_NOTES_MAX,
  PROMPT_HARD_MAX,
  PROMPT_SOFT_MAX,
  draftFingerprint,
  draftFromPersona,
  draftToPayload,
  emptyDraft,
  fromLibraryTag,
  hasUnsupportedSyntax,
  iconByName,
  personaCanDelete,
  personaCanDuplicate,
  personaEditable,
  personaVariableOptions,
  renderSample,
  rulesFromSelection,
  scopeLabelKey,
  selectedFromRules,
  statusLabelKey,
  toLibraryTag,
  toolAccessItems,
  unknownTemplateTokens,
  type LocaleDraft,
  type PersonaDraft,
} from './personaEditorModel';

interface PersonaEditorPageProps {
  scope: 'user' | 'tenant' | 'system';
}

function fieldLabelKey(field: string): string {
  switch (field) {
    case 'name':
      return 'persona_editor.field_name';
    case 'description':
      return 'persona_editor.field_description';
    case 'prompt_template':
    case 'prompt':
      return 'persona_editor.field_prompt';
    case 'language_notes':
      return 'persona_editor.field_notes';
    case 'locale_variants':
    case 'locales':
      return 'persona_editor.field_locales';
    default:
      return 'persona_editor.field_other';
  }
}

function normalizeLocaleSource(
  source: string | undefined,
): 'authored' | 'machine' | 'source' | undefined {
  if (source === 'authored' || source === 'machine' || source === 'source') return source;
  return undefined;
}

/**
 * Full-page persona editor (plan 87c §4.9/§4.10, plan 247 §2–§4). One
 * component serves the user surface and both admin surfaces; the scope
 * decides the API base, the lifecycle controls, the default copy and whether
 * drafts/version history/locale review are available.
 *
 * Health rules baked in here: PHI is a blocking field error at tenant/system
 * and an attestation prompt for a user; the tool matrix can only narrow; a
 * publish requires a diff and a change note; the preview uses synthetic
 * values only.
 */
export function PersonaEditorPage({ scope }: PersonaEditorPageProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const params = useParams<{ personaId?: string }>();
  const personaId = params.personaId && params.personaId !== 'new' ? params.personaId : null;
  const can = useAccessStore((state) => state.can);
  const writable = can('persona:write');

  const [persona, setPersona] = useState<Persona | null>(null);
  const [draft, setDraft] = useState<PersonaDraft>(() => emptyDraft());
  const [baseline, setBaseline] = useState(() => draftFingerprint(emptyDraft()));
  const [tools, setTools] = useState<PersonaTool[]>([]);
  const [staleTools, setStaleTools] = useState<string[]>([]);
  const [defaultRow, setDefaultRow] = useState<PersonaDefault | null>(null);
  const [inheritedSystemDefault, setInheritedSystemDefault] =
    useState<PersonaDefault | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [toolRulesTouched, setToolRulesTouched] = useState(false);
  const [localeTouched, setLocaleTouched] = useState(false);
  const [localesReadable, setLocalesReadable] = useState(true);
  const [activeLocale, setActiveLocale] = useState('en');
  const [localeReviewError, setLocaleReviewError] = useState<string | null>(null);
  const [localeReviewBusy, setLocaleReviewBusy] = useState(false);
  const [preview, setPreview] = useState<PersonaPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [phiFields, setPhiFields] = useState<string[] | null>(null);
  const [discardOpen, setDiscardOpen] = useState(false);
  const [discardDraftOpen, setDiscardDraftOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishDiff, setPublishDiff] = useState<PersonaDiff | null>(null);
  const [publishNote, setPublishNote] = useState('');
  const [publishError, setPublishError] = useState<string | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [lifecycleError, setLifecycleError] = useState<string | null>(null);
  const [versions, setVersions] = useState<PersonaVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [versionsError, setVersionsError] = useState<string | null>(null);
  const [compareVersionId, setCompareVersionId] = useState<string | null>(null);
  const [compareDiff, setCompareDiff] = useState<PersonaDiff | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [restoringVersion, setRestoringVersion] = useState<string | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<PersonaVersion | null>(null);
  const openPublishHandled = useRef(false);
  const openHistoryHandled = useRef(false);
  const historySectionRef = useRef<HTMLDivElement>(null);

  const dirty = draftFingerprint(draft) !== baseline;
  const editable = writable && personaEditable(persona, scope);
  const isNew = personaId === null;
  const adminScope = scope === 'user' ? null : scope;

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      if (personaId) {
        const loaded = await getPersonaForScope(scope, personaId);
        let localeRows: Array<{
          locale: string;
          name: string;
          description: string;
          language_notes: string;
          source?: string;
          status?: string;
          reviewed_by?: string | null;
          reviewed_at?: string | null;
          revision?: number;
          content_hash?: string;
        }> = [];
        let currentTools: PersonaTool[] = [];
        let rules: Record<string, 'inherit' | 'allow' | 'deny'> = {};
        if (scope === 'user' && loaded.scope === 'user') {
          const [localesResponse, toolsResponse] = await Promise.all([
            getPersonaLocales(personaId).catch(() => []),
            getPersonaTools(personaId).catch(() => null),
          ]);
          localeRows = localesResponse;
          currentTools = toolsResponse?.tools ?? [];
          rules = Object.fromEntries(
            (toolsResponse?.rules ?? []).map((rule) => [rule.tool_key, rule.mode]),
          ) as typeof rules;
          if (toolsResponse?.rules.length) {
            setStaleTools(toolsResponse.unavailable_tools ?? []);
          } else {
            rules = Object.fromEntries(
              (loaded.current_version?.tool_rules ?? []).map((rule) => [rule.tool_key, rule.mode]),
            ) as typeof rules;
            setStaleTools([]);
          }
          setLocalesReadable(true);
        } else {
          currentTools = (await listPersonaTools().catch(() => ({ tools: [] }))).tools;
          rules = Object.fromEntries(
            (loaded.current_version?.tool_rules ?? []).map((rule) => [rule.tool_key, rule.mode]),
          ) as typeof rules;
          const selectable = new Set(
            currentTools.filter((tool) => tool.persona_selectable).map((tool) => tool.tool_key),
          );
          setStaleTools(Object.keys(rules).filter((key) => !selectable.has(key)));
          // Read the *draft/current* version's locales, not the latest
          // published one (the admin editor edits drafts).
          const adminLocales = await getPersonaLocalesForScope(
            scope,
            personaId,
            loaded.current_version?.id ?? null,
          ).catch(() => null);
          if (adminLocales) {
            localeRows = adminLocales;
            setLocalesReadable(true);
          } else {
            setLocalesReadable(false);
          }
        }
        const nextDraft = draftFromPersona(loaded, localeRows);
        nextDraft.tool_rules = { ...nextDraft.tool_rules, ...rules };
        setPersona(loaded);
        setDraft(nextDraft);
        setBaseline(draftFingerprint(nextDraft));
        setActiveLocale(nextDraft.default_locale || 'en');
        setTools(currentTools);
        setToolRulesTouched(Object.keys(rules).length > 0);
        setPreview({
          rendered: renderSample(
            nextDraft.prompt_template,
            nextDraft.response_language === 'auto' ? 'en' : nextDraft.response_language,
          ),
          language_notes: nextDraft.language_notes,
          token_estimate: Math.max(1, Math.round(nextDraft.prompt_template.length / 4)),
          unknown_variables: unknownTemplateTokens(nextDraft.prompt_template),
        });
        if (scope !== 'user') {
          setVersionsLoading(true);
          setVersionsError(null);
          try {
            const versionRows = await listPersonaVersions(scope, personaId);
            setVersions(versionRows);
          } catch {
            setVersions([]);
            setVersionsError(t('persona_editor.versions_error'));
          } finally {
            setVersionsLoading(false);
          }
        }
      } else {
        const catalog = await listPersonaTools().catch(() => ({ tools: [] }));
        setPersona(null);
        setDraft(emptyDraft());
        setBaseline(draftFingerprint(emptyDraft()));
        setActiveLocale('en');
        setTools(catalog.tools);
        setToolRulesTouched(false);
        setStaleTools([]);
        setLocalesReadable(true);
        setLocaleTouched(false);
        setVersions([]);
      }

      if (scope === 'user') {
        const bootstrap = await getPersonaBootstrap().catch(() => null);
        setDefaultRow(bootstrap?.default ?? null);
        setInheritedSystemDefault(null);
      } else {
        const [current, system] = await Promise.all([
          getAdminDefault(scope).catch(() => null),
          scope === 'tenant'
            ? getAdminDefault('system').catch(() => null)
            : Promise.resolve(null),
        ]);
        setDefaultRow(current);
        setInheritedSystemDefault(system);
      }
    } catch {
      setLoadError(t('persona_editor.load_error'));
    } finally {
      setLoading(false);
    }
  }, [personaId, scope, t]);

  useEffect(() => {
    void load();
  }, [load]);

  const saveRef = useRef<(phiAttestation?: boolean) => Promise<void>>(async () => {});

  const save = useCallback(
    async (phiAttestation = false) => {
      if (!editable) return;
      setSaved(false);
      setFormError(null);
      setFieldErrors({});
      const errors: Record<string, string> = {};
      const name = draft.name.trim();
      if (!name) errors.name = t('persona_editor.name_required');
      else if (name.length > PERSONA_NAME_MAX) errors.name = t('persona_editor.name_too_long');
      if (draft.description.trim().length > PERSONA_DESCRIPTION_MAX) {
        errors.description = t('persona_editor.description_too_long');
      }
      if (draft.language_notes.length > PERSONA_NOTES_MAX) {
        errors.language_notes = t('persona_editor.notes_too_long');
      }
      if (draft.tags.length > PERSONA_MAX_TAGS) {
        errors.tags = t('persona_editor.tags_max');
      }
      for (const [locale, value] of Object.entries(draft.locale_variants)) {
        if (
          value.name.trim().length > PERSONA_LOCALE_NAME_MAX ||
          value.description.trim().length > PERSONA_LOCALE_DESCRIPTION_MAX ||
          value.language_notes.trim().length > PERSONA_LOCALE_NOTES_MAX
        ) {
          errors.locales = t('persona_editor.locale_too_long', { locale });
          break;
        }
      }
      if (draft.prompt_template.length > PROMPT_HARD_MAX) {
        errors.prompt_template = t('persona_editor.prompt_hard');
      }
      const unknown = unknownTemplateTokens(draft.prompt_template);
      if (unknown.length > 0) {
        errors.prompt_template = t('persona_editor.prompt_unknown', {
          tokens: unknown.join(', '),
        });
      }
      if (hasUnsupportedSyntax(draft.prompt_template)) {
        errors.prompt_template = t('persona_editor.prompt_unsupported');
      }
      if (staleTools.length > 0) {
        errors.tools = t('persona_editor.tools_stale');
      }
      if (Object.keys(errors).length > 0) {
        setFieldErrors(errors);
        return;
      }

      setSaving(true);
      try {
        const payload = draftToPayload(draft, {
          toolRulesTouched,
          localeVariantsTouched: scope === 'user' || localeTouched,
          phiAttestation,
          expectedDraftRevision:
            scope !== 'user' && persona ? (persona.draft_revision ?? 0) : null,
        });
        let savedPersona: Persona;
        if (isNew) {
          const { expected_draft_revision: _ignored, ...createPayload } = payload;
          savedPersona = await createPersonaForScope(scope, {
            ...createPayload,
            template_engine: 'restricted',
          });
        } else {
          savedPersona = await updatePersonaForScope(scope, personaId!, payload);
        }

        if (isNew) {
          navigate(personaEditorPath(scope, savedPersona.id), { replace: true });
          return;
        }
        // Build the next baseline from the server response so trimming and
        // normalization never leave the form permanently dirty.
        let nextLocales: Array<{
          locale: string;
          name: string;
          description: string;
          language_notes: string;
          source?: string;
          status?: string;
          reviewed_by?: string | null;
          reviewed_at?: string | null;
          revision?: number;
          content_hash?: string;
        }>;
        const fallbackLocales = Object.entries(draft.locale_variants).map(
          ([locale, value]) => ({
            locale,
            name: value.name.trim(),
            description: value.description.trim(),
            language_notes: value.language_notes.trim(),
            ...(value.source ? { source: value.source } : {}),
            ...(value.status ? { status: value.status } : {}),
            reviewed_by: value.reviewed_by ?? null,
            reviewed_at: value.reviewed_at ?? null,
          }),
        );
        const fetched = await (scope === 'user'
          ? getPersonaLocales(personaId!).catch(() => null)
          : getPersonaLocalesForScope(scope, personaId!).catch(() => null));
        nextLocales = fetched && fetched.length > 0 ? fetched : fallbackLocales;
        const nextDraft = draftFromPersona(savedPersona, nextLocales);
        if (toolRulesTouched && !savedPersona.current_version?.tool_rules?.length) {
          nextDraft.tool_rules = draft.tool_rules;
        }
        setPersona(savedPersona);
        setDraft(nextDraft);
        setBaseline(draftFingerprint(nextDraft));
        setActiveLocale(nextDraft.default_locale || 'en');
        setSaved(true);
        setLocaleTouched(false);
        setToolRulesTouched(false);
      } catch (err) {
        const detail = personaErrorDetail(err);
        const code = detail?.code ?? null;
        if (code === 'phi_attestation_required') {
          setPhiFields(
            (detail?.fields ?? []).map((field) => String(field.field ?? '')).filter(Boolean),
          );
        } else if (code === 'phi_detected') {
          const fields = (detail?.fields ?? [])
            .map((field) => String(field.field ?? ''))
            .filter(Boolean);
          const next: Record<string, string> = {};
          for (const field of fields) next[field === 'prompt' ? 'prompt_template' : field] =
            t('persona_editor.phi_blocked');
          setFieldErrors(next);
          setFormError(t('persona_editor.phi_blocked'));
        } else if (code === 'duplicate_name' || code === 'name_invalid') {
          setFieldErrors({ name: t('persona_editor.name_duplicate') });
        } else if (code === 'tool_unavailable') {
          setFormError(t('persona_editor.tools_stale'));
        } else if (code === 'step_up_required') {
          setFormError(t('persona_editor.step_up_required'));
        } else if (code === 'draft_conflict') {
          setFormError(t('persona_editor.draft_conflict'));
        } else if (code === 'switched_admin_read_only') {
          setFormError(t('persona_editor.switched_admin_read_only'));
        } else {
          setFormError(detail?.message || t('persona_editor.save_error'));
        }
      } finally {
        setSaving(false);
      }
    },
    [
      draft,
      editable,
      isNew,
      localeTouched,
      navigate,
      persona,
      personaId,
      scope,
      staleTools,
      t,
      toolRulesTouched,
    ],
  );

  saveRef.current = save;

  // Unsaved guard: tab close + Ctrl/Cmd+S.
  useEffect(() => {
    if (!dirty) return undefined;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', handler);
    return () => window.removeEventListener('beforeunload', handler);
  }, [dirty]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        if (dirty || isNew) void saveRef.current();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [dirty, isNew]);

  const updateDraft = (patch: Partial<PersonaDraft>) => {
    setSaved(false);
    const touchesSourceFields =
      patch.name !== undefined ||
      patch.description !== undefined ||
      patch.language_notes !== undefined ||
      patch.default_locale !== undefined;
    if (touchesSourceFields) {
      const nextSource = patch.default_locale ?? (draft.default_locale || 'en');
      if (draft.locale_variants[nextSource]) setLocaleTouched(true);
    }
    setDraft((current) => {
      const next: PersonaDraft = { ...current, ...patch };
      const source = next.default_locale || 'en';
      const sourceVariant = next.locale_variants[source];
      if (sourceVariant) {
        if (patch.default_locale !== undefined) {
          next.name = sourceVariant.name;
          next.description = sourceVariant.description;
          next.language_notes = sourceVariant.language_notes;
        } else {
          next.locale_variants = {
            ...next.locale_variants,
            [source]: {
              ...sourceVariant,
              ...(patch.name !== undefined ? { name: patch.name } : {}),
              ...(patch.description !== undefined
                ? { description: patch.description }
                : {}),
              ...(patch.language_notes !== undefined
                ? { language_notes: patch.language_notes }
                : {}),
            },
          };
        }
      }
      return next;
    });
  };

  const selectedTools = useMemo(
    () => [...selectedFromRules(tools, draft.tool_rules, toolRulesTouched), ...staleTools],
    [draft.tool_rules, staleTools, toolRulesTouched, tools],
  );

  const onToolsChange = (selected: string[]) => {
    setToolRulesTouched(true);
    setStaleTools([]);
    setFieldErrors((current) => {
      if (!current.tools) return current;
      const { tools: _tools, ...rest } = current;
      return rest;
    });
    updateDraft({ tool_rules: rulesFromSelection(tools, selected) });
  };

  const toolItems = useMemo(() => toolAccessItems(tools, t), [t, tools]);

  const matrixLabels = useMemo<Partial<ToolAccessMatrixLabels>>(
    () => ({
      selectGroup: (group) => t('persona_editor.tools_select_group', { group }),
      groupCount: (selected, available) =>
        t('persona_editor.tools_group_count', { selected, available }),
      alwaysAvailable: t('persona_editor.tools_always'),
      alwaysAvailableReason: t('persona_editor.tools_always_reason'),
      unavailable: t('persona_editor.tools_unavailable'),
      requiresApproval: t('persona_editor.tools_risk_always'),
      riskRead: t('persona_editor.tools_risk_read'),
      riskExternal: t('persona_editor.tools_risk_external'),
      riskNeedsApproval: t('persona_editor.tools_risk_state'),
      riskAlwaysApproval: t('persona_editor.tools_risk_always'),
      riskPhi: t('persona_editor.tools_risk_phi'),
      empty: t('persona_editor.tools_empty'),
      staleGroup: t('persona_editor.tools_stale_group'),
      staleTool: (key) => t('persona_editor.tools_stale_tool', { key }),
      staleReason: t('persona_editor.tools_stale_reason'),
      remove: t('common.delete'),
      removeTool: (label) => t('persona_editor.tools_remove', { label }),
    }),
    [t],
  );

  const refreshPreview = useCallback(async () => {
    setPreviewError(null);
    if (scope === 'user' && personaId) {
      setPreviewLoading(true);
      try {
        const next = await previewPersona(
          personaId,
          draft.response_language === 'auto' ? undefined : draft.response_language,
        );
        setPreview(next);
      } catch {
        setPreviewError(t('persona_editor.preview_error'));
      } finally {
        setPreviewLoading(false);
      }
      return;
    }
    setPreview({
      rendered: renderSample(
        draft.prompt_template,
        draft.response_language === 'auto' ? 'en' : draft.response_language,
      ),
      language_notes: draft.language_notes,
      token_estimate: Math.max(1, Math.round(draft.prompt_template.length / 4)),
      unknown_variables: unknownTemplateTokens(draft.prompt_template),
    });
  }, [draft.language_notes, draft.prompt_template, draft.response_language, personaId, scope, t]);

  useEffect(() => {
    void refreshPreview();
    // Preview follows the saved draft once when the editor opens; the explicit
    // refresh button is the user's path after an edit.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [personaId, scope]);

  const goBack = () => {
    if (dirty) {
      setDiscardOpen(true);
      return;
    }
    navigate(personaListPath(scope));
  };

  const applyDefault = async () => {
    if (!personaId || !writable) return;
    setLifecycleError(null);
    try {
      const next =
        scope === 'user'
          ? await setPersonaDefault(personaId)
          : await setAdminDefault(scope, personaId);
      setDefaultRow(next);
    } catch {
      setLifecycleError(t('persona_editor.default_failed'));
    }
  };

  const toggleDefaultLock = async () => {
    if (!personaId || scope === 'user') return;
    setLifecycleError(null);
    try {
      const next = await setAdminDefaultLock(
        scope,
        !defaultRow?.locked,
        defaultRow?.persona_id ?? undefined,
      );
      setDefaultRow(next);
    } catch {
      setLifecycleError(t('persona_editor.lock_failed'));
    }
  };

  const duplicate = async () => {
    if (!personaId) return;
    setLifecycleError(null);
    try {
      if (scope === 'user') {
        const created = await duplicatePersona(personaId);
        navigate(personaEditorPath('user', created.id));
        return;
      }
      const created = await duplicatePersonaForScope(scope, personaId);
      navigate(personaEditorPath(scope, created.id));
    } catch {
      setLifecycleError(t('persona_editor.duplicate_failed'));
    }
  };

  const remove = async () => {
    if (!personaId) return;
    setLifecycleError(null);
    try {
      await deletePersonaForScope(scope, personaId);
      setDeleteOpen(false);
      navigate(personaListPath(scope), { replace: true });
    } catch {
      setLifecycleError(t('persona_editor.delete_failed'));
      setDeleteOpen(false);
    }
  };

  const archive = async () => {
    if (!personaId || scope === 'user') return;
    setLifecycleError(null);
    try {
      await archivePersona(scope, personaId);
      setArchiveOpen(false);
      await load();
    } catch {
      setLifecycleError(t('persona_editor.archive_failed'));
      setArchiveOpen(false);
    }
  };

  const discardDraft = async () => {
    if (!personaId || scope === 'user') return;
    setLifecycleError(null);
    try {
      await discardPersonaDraft(scope, personaId);
      setDiscardDraftOpen(false);
      await load();
    } catch {
      setLifecycleError(t('persona_editor.discard_draft_failed'));
      setDiscardDraftOpen(false);
    }
  };

  const openPublish = useCallback(async () => {
    if (!personaId || scope === 'user') return;
    setPublishError(null);
    setPublishNote('');
    setPublishDiff(null);
    if (!dirty) {
      try {
        const next = await diffPersona(scope, personaId);
        setPublishDiff(next);
      } catch {
        setPublishError(t('persona_editor.diff_failed'));
      }
    }
    setPublishOpen(true);
  }, [dirty, personaId, scope, t]);

  // Deep-link from the list's Publish/History card actions.
  useEffect(() => {
    if (loading || !personaId || scope === 'user') return;
    if (!openPublishHandled.current && location.search.includes('publish=1')) {
      openPublishHandled.current = true;
      void openPublish();
    }
    if (!openHistoryHandled.current && location.search.includes('history=1')) {
      openHistoryHandled.current = true;
      const section = historySectionRef.current;
      if (section) {
        section.scrollIntoView?.({ block: 'start' });
        section.focus?.();
      }
    }
  }, [loading, location.search, openPublish, personaId, scope]);

  const confirmPublish = async () => {
    if (!personaId || scope === 'user') return;
    if (!publishNote.trim()) {
      setPublishError(t('persona_editor.publish_note_required'));
      return;
    }
    setPublishing(true);
    setPublishError(null);
    try {
      const revision =
        persona?.has_draft && persona.draft_revision !== null && persona.draft_revision !== undefined
          ? persona.draft_revision
          : undefined;
      if (revision !== undefined) {
        await publishPersona(
          scope,
          personaId,
          publishDiff?.to_hash,
          publishNote.trim(),
          revision,
        );
      } else {
        await publishPersona(scope, personaId, publishDiff?.to_hash, publishNote.trim());
      }
      setPublishOpen(false);
      await load();
    } catch (err) {
      const code = personaErrorDetail(err)?.code ?? null;
      setPublishError(
        code === 'diff_changed' || code === 'draft_conflict'
          ? t('persona_editor.publish_stale')
          : t('persona_editor.publish_failed'),
      );
    } finally {
      setPublishing(false);
    }
  };

  const compareVersion = async (version: PersonaVersion) => {
    if (!personaId || scope === 'user') return;
    setCompareVersionId(version.id);
    setCompareError(null);
    setCompareDiff(null);
    try {
      const diff = await diffPersona(scope, personaId, {
        fromVersion: version.id,
        toVersion:
          persona?.current_version_id && version.id !== persona.current_version_id
            ? persona.current_version_id
            : null,
      });
      setCompareDiff(diff);
    } catch {
      setCompareError(t('persona_editor.diff_failed'));
    }
  };

  const confirmRestore = async () => {
    if (!personaId || scope === 'user' || !restoreTarget) return;
    setRestoringVersion(restoreTarget.id);
    setLifecycleError(null);
    try {
      await restorePersonaVersion(scope, personaId, restoreTarget.id);
      setRestoreTarget(null);
      setCompareVersionId(null);
      setCompareDiff(null);
      await load();
    } catch {
      setLifecycleError(t('persona_editor.restore_failed'));
      setRestoreTarget(null);
    } finally {
      setRestoringVersion(null);
    }
  };

  const reviewActiveLocale = async () => {
    if (!personaId || scope === 'user' || !activeLocale) return;
    const currentRow = draft.locale_variants[activeLocale];
    const nextReviewed = !currentRow?.reviewed_at;
    setLocaleReviewBusy(true);
    setLocaleReviewError(null);
    try {
      const row = await reviewPersonaLocale(scope, personaId, activeLocale, nextReviewed);
      setDraft((current) => {
        const rowDraft = current.locale_variants[activeLocale] ?? {
          name: draft.name,
          description: draft.description,
          language_notes: draft.language_notes,
          source: 'authored',
          status: 'draft',
        };
        return {
          ...current,
          locale_variants: {
            ...current.locale_variants,
            [activeLocale]: {
              ...rowDraft,
              source: row.source,
              status: row.status,
              reviewed_by: row.reviewed_by,
              reviewed_at: row.reviewed_at,
              revision: row.revision,
              content_hash: row.content_hash,
            },
          },
        };
      });
    } catch {
      setLocaleReviewError(t('persona_editor.locale_review_failed'));
    } finally {
      setLocaleReviewBusy(false);
    }
  };

  const localeRows = useMemo<PersonaLocaleRow[]>(() => {
    const source = draft.default_locale || 'en';
    const rows: PersonaLocaleRow[] = [];
    if (!draft.locale_variants[source]) {
      rows.push({
        locale: source,
        name: draft.name,
        description: draft.description,
        languageNotes: draft.language_notes,
        source: 'source',
        status: 'draft',
        localized: Boolean(draft.name),
        removable: false,
      });
    }
    for (const [locale, value] of Object.entries(draft.locale_variants)) {
      rows.push({
        locale,
        name: value.name,
        description: value.description,
        languageNotes: value.language_notes,
        source:
          locale === source ? 'source' : normalizeLocaleSource(value.source) ?? 'authored',
        status: value.reviewed_at ? 'published' : value.status ?? 'draft',
        localized: Boolean(value.name || value.description || value.language_notes),
        removable: locale !== source,
      });
    }
    return rows;
  }, [
    draft.default_locale,
    draft.description,
    draft.language_notes,
    draft.locale_variants,
    draft.name,
  ]);

  useEffect(() => {
    if (!localeRows.some((row) => row.locale === activeLocale)) {
      setActiveLocale(draft.default_locale || localeRows[0]?.locale || 'en');
    }
  }, [activeLocale, draft.default_locale, localeRows]);

  const activeLocaleRow = draft.locale_variants[activeLocale];

  if (loading) {
    return (
      <div
        className="space-y-3"
        role="status"
        aria-busy="true"
        data-testid={`persona-editor-loading-${scope}`}
      >
        <Skeleton className="h-8 w-56" />
        <Skeleton className="h-40 rounded-[var(--as-radius-lg)]" />
        <Skeleton className="h-24 rounded-[var(--as-radius-lg)]" />
        <span className="sr-only">{t('common.loading')}</span>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="space-y-3" role="alert">
        <p className="text-sm text-[var(--as-danger)]">{loadError}</p>
        <Button type="button" variant="outline" onClick={() => void load()}>
          {t('persona_editor.retry')}
        </Button>
      </div>
    );
  }

  const isDefault = defaultRow?.persona_id === personaId && personaId !== null;
  const defaultLocked = Boolean(defaultRow?.locked);
  const inheritedDefault =
    defaultRow?.persona_id && defaultRow.persona_id !== personaId
      ? defaultRow
      : scope === 'tenant' && inheritedSystemDefault?.persona_id
        ? inheritedSystemDefault
        : null;
  const title = isNew
    ? t('persona_editor.editor_new_title')
    : t('persona_editor.editor_edit_title');
  const activeScopeLabel = t(scopeLabelKey(scope));
  const canDuplicate = persona ? personaCanDuplicate(persona, scope) : false;
  const canDelete = persona ? personaCanDelete(persona, scope) : false;
  const localeTagsInvalid = Boolean(fieldErrors.locales);

  return (
    <div className="min-w-0 space-y-4" data-testid={`persona-editor-${scope}`}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={goBack}
          className="gap-2"
        >
          <ArrowLeft className="size-4" aria-hidden />
          {t('persona_editor.back')}
        </Button>
      </div>

      <SettingsPageHeader
        icon={Sparkles}
        title={title}
        description={t('persona_editor.editor_subtitle')}
        scopeLabel={
          <span className="text-xs uppercase tracking-wide text-[var(--as-muted-fg)]">
            {t('persona_editor.editor_scope', { scope: activeScopeLabel })}
          </span>
        }
        actions={
          !editable && !isNew && persona && canDuplicate ? (
            <Button
              type="button"
              variant="outline"
              onClick={() => void duplicate()}
              className="gap-2 max-sm:min-h-11"
            >
              <Copy className="size-4" aria-hidden />
              {t('persona_editor.duplicate')}
            </Button>
          ) : undefined
        }
      />

      {!editable && !isNew && (
        <p
          className="rounded-[var(--as-radius)] border border-[var(--as-warning)]/50 bg-[color-mix(in_srgb,var(--as-warning)_10%,var(--as-surface))] px-4 py-3 text-sm text-[var(--as-fg)]"
          role="status"
        >
          {t('persona_editor.readonly')}
        </p>
      )}

      {formError && (
        <p
          className="rounded-[var(--as-radius)] border border-[var(--as-danger)]/50 bg-[color-mix(in_srgb,var(--as-danger)_8%,var(--as-surface))] px-4 py-3 text-sm text-[var(--as-danger)]"
          role="alert"
        >
          {formError}
        </p>
      )}

      {lifecycleError && (
        <p className="text-sm text-[var(--as-danger)]" role="alert">
          {lifecycleError}
        </p>
      )}

      <AdminResourceEditor
        mode="save-bar"
        title={t('persona_editor.details_title')}
        description={
          <span className="text-xs text-[var(--as-muted-fg)]">
            {persona ? t(statusLabelKey(persona.status)) : t('persona_editor.status_draft')}
            {persona?.has_draft ? ` · ${t('persona_editor.draft_pending')}` : ''}
          </span>
        }
        dirty={dirty}
        saving={saving}
        saved={saved}
        error={formError}
        validation={
          Object.keys(fieldErrors).length > 0 ? (
            <ul className="space-y-1 text-sm text-[var(--as-danger)]" role="alert">
              {Object.entries(fieldErrors).map(([field, message]) => (
                <li key={field}>{message}</li>
              ))}
            </ul>
          ) : undefined
        }
        onSave={() => void save()}
        onCancel={goBack}
        labels={{
          save: t('persona_editor.save'),
          saving: t('persona_editor.saving'),
          saved: t('persona_editor.saved'),
          cancel: t('common.cancel'),
          retry: t('persona_editor.retry'),
          unsavedChanges: t('persona_editor.unsaved'),
        }}
        footer={
          !isNew ? (
            <div className="flex flex-wrap items-center gap-2">
              {writable && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => void applyDefault()}
                  disabled={isDefault || defaultLocked || !editable}
                  className="gap-2 max-sm:min-h-11"
                >
                  <Star className="size-4" aria-hidden />
                  {isDefault
                    ? t('persona_editor.default_current')
                    : scope === 'user'
                      ? t('persona_editor.make_default')
                      : scope === 'tenant'
                        ? t('persona_editor.default_tenant')
                        : t('persona_editor.default_system')}
                </Button>
              )}
              {writable && scope !== 'user' && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => void toggleDefaultLock()}
                  disabled={!defaultLocked && !isDefault}
                  className="max-sm:min-h-11"
                >
                  {defaultLocked
                    ? t('persona_editor.unlock_default')
                    : t('persona_editor.lock_default')}
                </Button>
              )}
              {writable && scope !== 'user' && editable && persona?.status !== 'archived' && (
                <Button
                  type="button"
                  size="sm"
                  onClick={() => void openPublish()}
                  className="gap-2 max-sm:min-h-11"
                >
                  <Upload className="size-4" aria-hidden />
                  {t('persona_editor.publish')}
                </Button>
              )}
              {writable && scope !== 'user' && persona?.has_draft && editable && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setDiscardDraftOpen(true)}
                  className="gap-2 max-sm:min-h-11"
                >
                  {t('persona_editor.discard_draft')}
                </Button>
              )}
              {writable && editable && persona && canDuplicate && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => void duplicate()}
                  className="gap-2 max-sm:min-h-11"
                >
                  <Copy className="size-4" aria-hidden />
                  {t('persona_editor.duplicate')}
                </Button>
              )}
              {writable && scope !== 'user' && editable && persona?.status !== 'archived' && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setArchiveOpen(true)}
                  className="gap-2 max-sm:min-h-11"
                >
                  <Archive className="size-4" aria-hidden />
                  {t('persona_editor.archive')}
                </Button>
              )}
              {writable && editable && canDelete && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setDeleteOpen(true)}
                  className="gap-2 text-[var(--as-danger)] focus-visible:outline-[var(--as-danger)] max-sm:min-h-11"
                >
                  <Trash2 className="size-4" aria-hidden />
                  {t('persona_editor.delete')}
                </Button>
              )}
            </div>
          ) : undefined
        }
      >
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="space-y-4">
            <Input
              id="persona-name"
              label={t('persona_editor.name')}
              value={draft.name}
              maxLength={PERSONA_NAME_MAX}
              disabled={!editable}
              error={fieldErrors.name}
              hint={t('persona_editor.name_hint')}
              onChange={(event) => updateDraft({ name: event.target.value })}
              placeholder={t('persona_editor.name_placeholder')}
            />

            <Input
              id="persona-description"
              label={t('persona_editor.description')}
              value={draft.description}
              maxLength={PERSONA_DESCRIPTION_MAX}
              disabled={!editable}
              error={fieldErrors.description}
              hint={t('persona_editor.description_hint')}
              onChange={(event) => updateDraft({ description: event.target.value })}
            />

            <PersonaAvatarPicker
              value={draft.avatar}
              icon={iconByName(draft.icon)}
              name={draft.name}
              accent={draft.accent}
              disabled={!editable}
              onChange={(avatar) => updateDraft({ avatar })}
              labels={{
                label: t('persona_editor.avatar'),
                upload: t('persona_editor.avatar_upload'),
                remove: t('persona_editor.avatar_remove'),
                hint: t('persona_editor.avatar_hint'),
                errorUnsupportedType: t('persona_editor.image_unsupported'),
                errorTooLarge: t('persona_editor.image_too_large'),
                errorReadFailed: t('persona_editor.image_read_failed'),
              }}
            />
          </div>

          <div className="space-y-4">
            <PersonaResponseLanguageField
              id="persona-language"
              value={draft.response_language}
              onChange={(value) => updateDraft({ response_language: value })}
              disabled={!editable}
              codes={[...SHIPPED_LOCALES]}
              label={t('persona_editor.reply_language')}
              labels={{
                label: t('persona_editor.reply_language'),
                autoLabel: t('persona_editor.reply_auto'),
                placeholder: t('persona_editor.reply_placeholder'),
                searchLabel: t('persona_editor.reply_search'),
                searchPlaceholder: t('persona_editor.reply_search'),
                clearLabel: t('persona_editor.reply_auto'),
                emptyLabel: t('persona_editor.reply_empty'),
              }}
            />
            <p className="text-xs text-[var(--as-muted-fg)]">
              {t('persona_editor.reply_language_hint')}
            </p>

            <Textarea
              id="persona-notes"
              label={t('persona_editor.language_notes')}
              value={draft.language_notes}
              maxLength={PERSONA_NOTES_MAX}
              rows={3}
              disabled={!editable}
              error={fieldErrors.language_notes}
              hint={t('persona_editor.language_notes_hint')}
              onChange={(event) => updateDraft({ language_notes: event.target.value })}
            />
          </div>
        </div>

        <div className="mt-6 grid gap-5 lg:grid-cols-2">
          <PersonaTagEditor
            tags={draft.tags.map(toLibraryTag)}
            onChange={(tags) => updateDraft({ tags: tags.map(fromLibraryTag) })}
            maxTags={PERSONA_MAX_TAGS}
            disabled={!editable}
            labels={{
              label: t('persona_editor.tags'),
              hint: (max) => t('persona_editor.tags_hint', { max }),
              addTag: t('persona_editor.tag_add'),
              empty: t('persona_editor.tags_empty'),
              labelField: t('persona_editor.tag_label'),
              iconField: t('persona_editor.tag_icon'),
              iconPlaceholder: t('persona_editor.tag_icon_placeholder'),
              logoField: t('persona_editor.tag_logo'),
              uploadLogo: t('persona_editor.tag_logo_upload'),
              removeLogo: (label) =>
                t('persona_editor.tag_logo_remove', { label: label || t('persona_editor.tag_label') }),
              removeTag: (tag) => t('persona_editor.tag_remove', { label: tag.label }),
              count: (count, max) => t('persona_editor.tags_count', { count, max }),
              errorEmptyLabel: t('persona_editor.tag_error_empty'),
              errorDuplicateLabel: (label) =>
                t('persona_editor.tag_error_duplicate', { label }),
              errorLabelTooLong: t('persona_editor.tag_error_long'),
              errorIconTooLong: t('persona_editor.tag_error_icon'),
              errorMaxTags: (max) => t('persona_editor.tags_max_count', { max }),
              errorLogoUnsupportedType: t('persona_editor.image_unsupported'),
              errorLogoTooLarge: t('persona_editor.image_too_large'),
              errorLogoReadFailed: t('persona_editor.image_read_failed'),
            }}
          />

          <div className="space-y-4">
            <PersonaIconPicker
              value={draft.icon}
              onChange={(key) => {
                if (key) updateDraft({ icon: key });
              }}
              options={PERSONA_ICON_OPTIONS.map((option) => ({
                key: option.key,
                icon: option.icon,
                label: t(option.labelKey, option.fallback),
              }))}
              disabled={!editable}
              labels={{
                label: t('persona_editor.icon'),
                clear: t('persona_editor.icon_clear'),
              }}
            />

            <PersonaAccentPicker
              value={draft.accent}
              onChange={(accent) => updateDraft({ accent })}
              disabled={!editable}
              labels={{
                label: t('persona_editor.accent'),
                accents: {
                  primary: t('persona_editor.accent_primary'),
                  ai: t('persona_editor.accent_ai'),
                  success: t('persona_editor.accent_success'),
                  warning: t('persona_editor.accent_warning'),
                  neutral: t('persona_editor.accent_neutral'),
                },
              }}
            />
          </div>
        </div>

        <div className="mt-6">
          <TemplatePromptField
            value={draft.prompt_template}
            onChange={(value) => updateDraft({ prompt_template: value })}
            variables={personaVariableOptions(t)}
            maxLength={PROMPT_HARD_MAX}
            softMax={PROMPT_SOFT_MAX}
            label={t('persona_editor.instructions')}
            hint={t('persona_editor.instructions_hint')}
            error={fieldErrors.prompt_template}
            disabled={!editable}
            rows={10}
            id="persona-prompt"
            labels={{
              label: t('persona_editor.instructions'),
              placeholder: t('persona_editor.prompt_placeholder'),
              hint: t('persona_editor.instructions_hint'),
              variablesLabel: t('persona_editor.variables'),
              variablesHint: t('persona_editor.variables_hint'),
              insertVariable: (key) => t('persona_editor.insert_variable', { key }),
              byteCount: (bytes, max) => t('persona_editor.byte_count', { bytes, max }),
              softWarning: (max) => t('persona_editor.prompt_soft', { max }),
              overLimit: (max) => t('persona_editor.prompt_hard_limit', { max }),
              tooManySubstitutions: (max) => t('persona_editor.prompt_too_many', { max }),
              unsupportedSyntax: t('persona_editor.prompt_unsupported'),
              invalidEncoding: t('persona_editor.prompt_invalid_encoding'),
              unknownTokens: (tokens) =>
                t('persona_editor.prompt_unknown', { tokens: tokens.join(', ') }),
              preview: t('persona_editor.preview'),
              emptyVariables: t('persona_editor.variables_empty'),
            }}
          />
        </div>

        <section className="mt-6" aria-labelledby="persona-preview-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3
              id="persona-preview-heading"
              className="text-sm font-semibold text-[var(--as-fg)]"
            >
              {t('persona_editor.preview')}
            </h3>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void refreshPreview()}
              disabled={previewLoading}
              className="max-sm:min-h-11"
            >
              {t('persona_editor.preview_refresh')}
            </Button>
          </div>
          <p className="mt-1 text-xs text-[var(--as-muted-fg)]">
            {t('persona_editor.preview_hint')}
          </p>
          <p className="mt-1 text-xs text-[var(--as-muted-fg)]">
            {t('persona_editor.preview_order')}
          </p>
          {previewError && (
            <p className="mt-2 text-xs text-[var(--as-warning)]" role="alert">
              {previewError}
            </p>
          )}
          {previewLoading ? (
            <p className="mt-2 text-sm text-[var(--as-muted-fg)]" role="status" aria-busy="true">
              {t('common.loading')}
            </p>
          ) : (
            <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-[var(--as-radius)] bg-[var(--as-secondary)] p-3 text-xs text-[var(--as-fg)]">
              {preview?.rendered || t('persona_editor.preview_empty')}
            </pre>
          )}
          {preview?.token_estimate ? (
            <p className="mt-1 text-xs text-[var(--as-muted-fg)]">
              {t('persona_editor.preview_tokens', { count: preview.token_estimate })}
            </p>
          ) : null}
        </section>

        <section className="mt-6" aria-labelledby="persona-tools-heading">
          <h3
            id="persona-tools-heading"
            className="text-sm font-semibold text-[var(--as-fg)]"
          >
            {t('persona_editor.tools')}
          </h3>
          <p className="mt-1 text-sm text-[var(--as-muted-fg)]">
            {t('persona_editor.tools_header')}
          </p>
          <p className="mt-1 text-xs text-[var(--as-muted-fg)]">
            {t('persona_editor.tools_hint', {
              available: toolItems.filter((item) => item.available && !item.alwaysOn).length,
              total: toolItems.filter((item) => !item.alwaysOn).length,
            })}
          </p>
          <div className="mt-2">
            <ToolAccessMatrix
              items={toolItems}
              selected={selectedTools}
              onChange={onToolsChange}
              labels={matrixLabels}
            />
          </div>
        </section>

        {localesReadable && (
          <div className="mt-6 space-y-3">
            <h3
              id="persona-locales-heading"
              className="text-sm font-semibold text-[var(--as-fg)]"
            >
              {t('persona_editor.locales')}
            </h3>
            <p className="text-xs text-[var(--as-muted-fg)]">
              {t('persona_editor.locales_hint')}
            </p>
            {scope !== 'user' && personaLocaleReviewAvailable(persona, activeLocaleRow, personaId) && (
              <div className="flex flex-wrap items-center gap-2 rounded-[var(--as-radius)] border border-[var(--as-border)] bg-[var(--as-secondary)] px-3 py-2">
                <span className="text-xs text-[var(--as-fg)]" role="status">
                  {activeLocaleRow?.reviewed_at
                    ? t('persona_editor.locale_reviewed')
                    : t('persona_editor.locale_needs_review')}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  loading={localeReviewBusy}
                  disabled={localeReviewBusy || !writable}
                  className="max-sm:min-h-11"
                  onClick={() => void reviewActiveLocale()}
                >
                  {activeLocaleRow?.reviewed_at
                    ? t('persona_editor.locale_unreview')
                    : t('persona_editor.locale_review')}
                </Button>
                {localeReviewError && (
                  <p className="text-xs text-[var(--as-danger)]" role="alert">
                    {localeReviewError}
                  </p>
                )}
              </div>
            )}
            <PersonaLocalesEditor
              locales={localeRows}
              activeLocale={activeLocale}
              onActiveLocaleChange={setActiveLocale}
              sourceLocale={draft.default_locale}
              onSourceLocaleChange={(next) => {
                if (!next || next === draft.default_locale) return;
                setSaved(false);
                setLocaleTouched(true);
                updateDraft({ default_locale: next });
                setActiveLocale(next);
              }}
              sourceLocaleOptions={uiLocaleOptions}
              availableLocales={[...SHIPPED_LOCALES]}
              onAddLocale={(locale) => {
                if (draft.locale_variants[locale]) return;
                setSaved(false);
                setLocaleTouched(true);
                setDraft((current) => ({
                  ...current,
                  locale_variants: {
                    ...current.locale_variants,
                    [locale]: {
                      name: '',
                      description: '',
                      language_notes: '',
                      source: 'authored',
                      status: 'draft',
                      reviewed_by: null,
                      reviewed_at: null,
                    },
                  },
                }));
                setActiveLocale(locale);
              }}
              onRemoveLocale={(locale) => {
                if (locale === draft.default_locale) return;
                setSaved(false);
                setLocaleTouched(true);
                setDraft((current) => {
                  const next = { ...current.locale_variants };
                  delete next[locale];
                  return { ...current, locale_variants: next };
                });
              }}
              onChange={(locale, patch) => {
                if (locale === draft.default_locale) {
                  const sourcePatch: Partial<PersonaDraft> = {};
                  if (patch.name !== undefined) sourcePatch.name = patch.name;
                  if (patch.description !== undefined)
                    sourcePatch.description = patch.description;
                  if (patch.languageNotes !== undefined)
                    sourcePatch.language_notes = patch.languageNotes;
                  if (Object.keys(sourcePatch).length) {
                    setLocaleTouched(true);
                    updateDraft(sourcePatch);
                  }
                  return;
                }
                setSaved(false);
                setLocaleTouched(true);
                setDraft((current) => {
                  const existing: LocaleDraft = current.locale_variants[locale] ?? {
                    name: locale === current.default_locale ? current.name : '',
                    description: locale === current.default_locale ? current.description : '',
                    language_notes:
                      locale === current.default_locale ? current.language_notes : '',
                    source: 'authored',
                    status: 'draft',
                    reviewed_by: null,
                    reviewed_at: null,
                  };
                  return {
                    ...current,
                    locale_variants: {
                      ...current.locale_variants,
                      [locale]: {
                        ...existing,
                        ...(patch.name !== undefined ? { name: patch.name } : {}),
                        ...(patch.description !== undefined
                          ? { description: patch.description }
                          : {}),
                        ...(patch.languageNotes !== undefined
                          ? { language_notes: patch.languageNotes }
                          : {}),
                      },
                    },
                  };
                });
              }}
              maxLengths={{
                name: PERSONA_LOCALE_NAME_MAX,
                description: PERSONA_LOCALE_DESCRIPTION_MAX,
                languageNotes: PERSONA_LOCALE_NOTES_MAX,
              }}
              disabled={!editable}
              readOnly={!editable}
              error={localeTagsInvalid ? fieldErrors.locales : null}
              labels={{
                title: t('persona_editor.locales'),
                localeSwitcherLabel: t('persona_editor.locale_switcher'),
                localeOptionLabel: (endonym, code, badge) =>
                  badge
                    ? t('persona_editor.locale_option_badge', { endonym, code, badge })
                    : t('persona_editor.locale_option', { endonym, code }),
                sourceBadge: t('persona_editor.locale_source_badge'),
                authoredBadge: t('persona_editor.locale_authored'),
                machineBadge: t('persona_editor.locale_machine'),
                needsReviewBadge: t('persona_editor.locale_needs_review_badge'),
                notLocalizedBadge: t('persona_editor.locale_not_localized'),
                publishedBadge: t('persona_editor.locale_published'),
                sourceLanguageLabel: t('persona_editor.source_language'),
                sourceLanguagePlaceholder: t('persona_editor.source_language_placeholder'),
                sourceLanguageDisabledHint: t('persona_editor.source_language_disabled'),
                nameLabel: t('persona_editor.locale_name'),
                descriptionLabel: t('persona_editor.locale_description'),
                languageNotesLabel: t('persona_editor.locale_notes'),
                sourceFallback: (value) =>
                  t('persona_editor.locale_source_fallback', { value }),
                nameTooLong: (max) => t('persona_editor.name_too_long', { max }),
                descriptionTooLong: (max) => t('persona_editor.description_too_long', { max }),
                languageNotesTooLong: (max) => t('persona_editor.notes_too_long', { max }),
                generate: t('persona_editor.locale_generate'),
                generating: t('persona_editor.locale_generating'),
                generateNamed: (locale) => t('persona_editor.locale_generate_named', { locale }),
                addLocaleLabel: t('persona_editor.locale_add_label'),
                addLocalePlaceholder: t('persona_editor.locale_add_placeholder'),
                addLocale: t('persona_editor.locale_add'),
                removeLocale: t('persona_editor.locale_remove'),
                removeNamed: (locale) => t('persona_editor.locale_remove_named', { locale }),
                empty: t('persona_editor.locale_empty'),
              }}
            />
          </div>
        )}

        {scope !== 'user' && personaId && (
          <div
            ref={historySectionRef}
            tabIndex={-1}
            data-testid="persona-history-section"
            className="mt-6 focus:outline-none"
          >
            <h3
              id="persona-versions-heading"
              className="text-sm font-semibold text-[var(--as-fg)]"
            >
              {t('persona_editor.versions_title')}
            </h3>
            {versionsLoading ? (
              <div className="mt-2 space-y-2" role="status" aria-busy="true">
                <Skeleton className="h-12 w-full" />
                <span className="sr-only">{t('common.loading')}</span>
              </div>
            ) : versionsError ? (
              <div className="mt-2 space-y-2" role="alert">
                <p className="text-sm text-[var(--as-danger)]">{versionsError}</p>
                <Button type="button" size="sm" variant="outline" onClick={() => void load()}>
                  {t('persona_editor.retry')}
                </Button>
              </div>
            ) : (
              <div className="mt-2">
                <PersonaVersionHistory
                  versions={versions.map((version) => ({
                    id: version.id,
                    version: version.version,
                    createdAt: version.published_at ?? version.created_at ?? '',
                    published: Boolean(version.published_at),
                    current: persona?.current_version_id === version.id,
                    contentHash: version.content_hash,
                    ...(version.published_at
                      ? {}
                      : { note: t('persona_editor.version_draft') }),
                  }))}
                  selectedVersionId={compareVersionId}
                  onCompare={(version) => {
                    const source = versions.find((row) => row.id === version.id);
                    if (source) void compareVersion(source);
                  }}
                  diffSlot={
                    <div className="space-y-2">
                      {compareError && (
                        <p className="text-sm text-[var(--as-danger)]" role="alert">
                          {compareError}
                        </p>
                      )}
                      {compareDiff ? (
                        <>
                          <div className="flex flex-wrap gap-1">
                            {compareDiff.changed.map((field) => (
                              <span
                                key={field}
                                className="rounded-full bg-[var(--as-secondary)] px-2 py-0.5 text-[11px] text-[var(--as-muted-fg)]"
                              >
                                {t(fieldLabelKey(field), field)}
                              </span>
                            ))}
                          </div>
                          <TextDiffView
                            original={compareDiff.from_version?.prompt_template ?? ''}
                            suggested={compareDiff.to_version.prompt_template}
                            labels={{
                              original: t('persona_editor.diff_original'),
                              suggested: t('persona_editor.diff_suggested'),
                              unchangedLines: (count) =>
                                t('persona_editor.diff_unchanged', { count }),
                              showLess: t('persona_editor.diff_show_less'),
                              prevChange: t('persona_editor.diff_prev'),
                              nextChange: t('persona_editor.diff_next'),
                              changePosition: (index, total) =>
                                t('persona_editor.diff_position', { index, total }),
                            }}
                            bodyClassName="max-h-64"
                          />
                        </>
                      ) : null}
                    </div>
                  }
                  onRestore={(version) => {
                    const source = versions.find((row) => row.id === version.id);
                    if (source) setRestoreTarget(source);
                  }}
                  restoringVersion={restoringVersion}
                  disabled={!writable || saving}
                  labels={{
                    title: t('persona_editor.versions_title'),
                    empty: t('persona_editor.versions_empty'),
                    versionLabel: (version) =>
                      t('persona_editor.version_label', { version }),
                    publishedBadge: t('persona_editor.status_published'),
                    currentBadge: t('persona_editor.version_current'),
                    compare: t('persona_editor.version_compare'),
                    compareNamed: (version) =>
                      t('persona_editor.version_compare_named', { version }),
                    restore: t('persona_editor.version_restore'),
                    restoreNamed: (version) =>
                      t('persona_editor.version_restore_named', { version }),
                    restoring: t('persona_editor.version_restoring'),
                    diffLabel: t('persona_editor.version_diff'),
                    diffEmpty: t('persona_editor.version_diff_empty'),
                  }}
                />
              </div>
            )}
          </div>
        )}

        <section className="mt-6" aria-labelledby="persona-default-heading">
          <h3
            id="persona-default-heading"
            className="text-sm font-semibold text-[var(--as-fg)]"
          >
            {t('persona_editor.default')}
          </h3>
          <p className="mt-1 text-xs text-[var(--as-muted-fg)]">
            {scope === 'user'
              ? t('persona_editor.default_hint')
              : scope === 'tenant'
                ? t('persona_editor.default_hint_tenant')
                : t('persona_editor.default_hint_system')}
          </p>
          {isDefault ? (
            <p className="mt-2 text-sm font-medium text-[var(--as-success)]" role="status">
              {adminScope
                ? t('persona_editor.default_for_everyone')
                : t('persona_editor.default_current')}
            </p>
          ) : inheritedDefault ? (
            <p className="mt-2 text-sm text-[var(--as-muted-fg)]">
              {t('persona_editor.default_inherited_scope', {
                scope: t(
                  scopeLabelKey(inheritedDefault.scope as 'user' | 'tenant' | 'system'),
                ),
              })}
            </p>
          ) : null}
          {defaultLocked && (
            <p className="mt-1 text-xs text-[var(--as-warning)]" role="status">
              {t('persona_editor.default_locked_hint')}
            </p>
          )}
        </section>
      </AdminResourceEditor>

      <ConfirmationModal
        open={phiFields !== null}
        onOpenChange={(open) => {
          if (!open) setPhiFields(null);
        }}
        title={t('persona_editor.phi_title')}
        description={t('persona_editor.phi_body', {
          fields: (phiFields ?? []).map((field) => t(fieldLabelKey(field))).join(', '),
        })}
        confirmLabel={t('persona_editor.phi_confirm')}
        cancelLabel={t('common.cancel')}
        onConfirm={() => {
          setPhiFields(null);
          void save(true);
        }}
      />

      <ConfirmationModal
        open={discardOpen}
        onOpenChange={setDiscardOpen}
        title={t('persona_editor.discard_title')}
        description={t('persona_editor.discard_body')}
        destructive
        confirmLabel={t('persona_editor.discard_confirm')}
        cancelLabel={t('persona_editor.discard_stay')}
        onConfirm={() => {
          setDiscardOpen(false);
          navigate(personaListPath(scope));
        }}
      />

      <ConfirmationModal
        open={discardDraftOpen}
        onOpenChange={setDiscardDraftOpen}
        title={t('persona_editor.discard_draft_title')}
        description={t('persona_editor.discard_draft_body')}
        destructive
        busy={false}
        confirmLabel={t('persona_editor.discard_draft')}
        cancelLabel={t('common.cancel')}
        onConfirm={() => void discardDraft()}
      />

      <ConfirmationModal
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={t('persona_editor.delete_title')}
        description={t('persona_editor.delete_body')}
        destructive
        confirmLabel={t('persona_editor.delete')}
        cancelLabel={t('common.cancel')}
        typedEcho={
          persona
            ? {
                label: t('persona_editor.confirm_name', { name: persona.name }),
                expected: persona.name,
                inputLabel: t('persona_editor.name'),
                mismatchLabel: t('persona_editor.confirm_mismatch'),
              }
            : undefined
        }
        onConfirm={() => void remove()}
      />

      <ConfirmationModal
        open={archiveOpen}
        onOpenChange={setArchiveOpen}
        title={t('persona_editor.archive_title')}
        description={t('persona_editor.archive_body')}
        destructive
        confirmLabel={t('persona_editor.archive')}
        cancelLabel={t('common.cancel')}
        typedEcho={
          persona
            ? {
                label: t('persona_editor.confirm_name', { name: persona.name }),
                expected: persona.name,
                inputLabel: t('persona_editor.name'),
                mismatchLabel: t('persona_editor.confirm_mismatch'),
              }
            : undefined
        }
        onConfirm={() => void archive()}
      />

      <ConfirmationModal
        open={restoreTarget !== null}
        onOpenChange={(open) => {
          if (!open) setRestoreTarget(null);
        }}
        title={t('persona_editor.restore_title')}
        description={t('persona_editor.restore_body', {
          version: restoreTarget?.version ?? '',
        })}
        confirmLabel={t('persona_editor.version_restore')}
        cancelLabel={t('common.cancel')}
        busy={restoringVersion !== null}
        onConfirm={() => void confirmRestore()}
      />

      <PersonaPublishDialog
        open={publishOpen}
        onOpenChange={setPublishOpen}
        changeNote={publishNote}
        onChangeNote={setPublishNote}
        noteRequired
        dirty={dirty}
        dirtyReason={t('persona_editor.publish_save_first')}
        submitting={publishing}
        error={publishError}
        onSubmit={() => void confirmPublish()}
        labels={{
          title: t('persona_editor.publish_title', {
            version:
              publishDiff?.to_version?.version ??
              (persona?.current_version?.version ?? 1) + 1,
          }),
          description: t('persona_editor.publish_body', {
            version: publishDiff?.to_version?.version ?? '',
          }),
          changeNoteLabel: t('persona_editor.publish_note'),
          changeNotePlaceholder: t('persona_editor.publish_note_hint'),
          changeNoteRequired: t('persona_editor.publish_note_required'),
          dirtyNotice: (reason) =>
            reason
              ? t('persona_editor.publish_dirty_notice', { reason })
              : t('persona_editor.publish_save_first'),
          diffLabel: t('persona_editor.publish_diff'),
          diffEmpty: t('persona_editor.publish_no_diff'),
          publish: publishing ? t('persona_editor.publishing') : t('persona_editor.publish_confirm'),
          cancel: t('common.cancel'),
          close: t('common.close'),
        }}
        diff={
          publishDiff ? (
            <div className="space-y-2">
              <div className="flex flex-wrap gap-1">
                {publishDiff.changed.length > 0 ? (
                  publishDiff.changed.map((field) => (
                    <span
                      key={field}
                      className="rounded-full bg-[var(--as-secondary)] px-2 py-0.5 text-[11px] text-[var(--as-muted-fg)]"
                    >
                      {t(fieldLabelKey(field), field)}
                    </span>
                  ))
                ) : (
                  <span className="text-xs text-[var(--as-muted-fg)]">
                    {t('persona_editor.publish_no_diff')}
                  </span>
                )}
              </div>
              <TextDiffView
                original={publishDiff.from_version?.prompt_template ?? ''}
                suggested={publishDiff.to_version.prompt_template}
                labels={{
                  original: t('persona_editor.diff_original'),
                  suggested: t('persona_editor.diff_suggested'),
                  unchangedLines: (count) =>
                    t('persona_editor.diff_unchanged', { count }),
                  showLess: t('persona_editor.diff_show_less'),
                  prevChange: t('persona_editor.diff_prev'),
                  nextChange: t('persona_editor.diff_next'),
                  changePosition: (index, total) =>
                    t('persona_editor.diff_position', { index, total }),
                }}
                bodyClassName="max-h-72"
              />
            </div>
          ) : null
        }
      />
    </div>
  );
}

/** Locale review is an admin draft action on a staged locale row. */
function personaLocaleReviewAvailable(
  persona: Persona | null,
  activeLocaleRow: LocaleDraft | undefined,
  personaId: string | null,
): boolean {
  return Boolean(persona && persona.has_draft && personaId && activeLocaleRow);
}
