import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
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
  createPersonaForScope,
  deletePersonaForScope,
  diffPersona,
  duplicatePersona,
  duplicatePersonaForScope,
  getAdminDefault,
  getPersonaBootstrap,
  getPersonaForScope,
  getPersonaLocales,
  getPersonaLocalesForScope,
  getPersonaSkills,
  getPersonaTools,
  listPersonaTools,
  listSkillCatalog,
  personaErrorDetail,
  previewPersona,
  publishPersona,
  putPersonaSkills,
  setAdminDefault,
  setAdminDefaultLock,
  setPersonaDefault,
  updatePersonaForScope,
  archivePersona,
  type Persona,
  type PersonaDefault,
  type PersonaDiff,
  type PersonaPreview,
  type PersonaSkill,
  type PersonaTool,
  type SkillCatalogEntry,
} from '../../../api/personas';
import {
  personaEditorPath,
  personaListPath,
} from '../../../config/settingsRoutes';
import { SHIPPED_LOCALES } from '../../../lib/locales';
import { localeLabel } from '../../../lib/uiLanguages';
import { useAccessStore } from '../../../store/slices/accessSlice';
import { Modal } from '../../ui/Modal';
import {
  AdminResourceEditor,
  ConfirmationModal,
  SettingsPageHeader,
  TemplatePromptField,
  ToolAccessMatrix,
  type ToolAccessMatrixLabels,
} from './personaUi';
import {
  PERSONA_ACCENTS,
  PERSONA_DESCRIPTION_MAX,
  PERSONA_ICONS,
  PERSONA_NAME_MAX,
  PERSONA_NOTES_MAX,
  PROMPT_HARD_MAX,
  PROMPT_SOFT_MAX,
  draftFingerprint,
  draftFromPersona,
  draftToPayload,
  emptyDraft,
  hasUnsupportedSyntax,
  localeName,
  personaEditable,
  personaVariableOptions,
  renderSample,
  rulesFromSelection,
  scopeLabelKey,
  selectedFromRules,
  skillInputs,
  statusLabelKey,
  toolAccessItems,
  unknownTemplateTokens,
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

/**
 * Full-page persona editor (plan 87c §4.9/§4.10). One component serves the
 * user surface and both admin surfaces; the scope decides the API base, the
 * lifecycle controls, the default copy and whether localized metadata and
 * skills are editable.
 *
 * Health rules baked in here: PHI is a blocking field error at tenant/system
 * and an attestation prompt for a user; the tool matrix can only narrow; a
 * publish requires a diff and a change note; the preview uses synthetic
 * values only.
 */
export function PersonaEditorPage({ scope }: PersonaEditorPageProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const params = useParams<{ personaId?: string }>();
  const personaId = params.personaId && params.personaId !== 'new' ? params.personaId : null;
  const can = useAccessStore((state) => state.can);
  const writable = can('persona:write');

  const [persona, setPersona] = useState<Persona | null>(null);
  const [draft, setDraft] = useState<PersonaDraft>(() => emptyDraft());
  const [baseline, setBaseline] = useState(() => draftFingerprint(emptyDraft()));
  const [tools, setTools] = useState<PersonaTool[]>([]);
  const [staleTools, setStaleTools] = useState<string[]>([]);
  const [skills, setSkills] = useState<PersonaSkill[]>([]);
  const [skillsTouched, setSkillsTouched] = useState(false);
  const [skillCatalog, setSkillCatalog] = useState<SkillCatalogEntry[]>([]);
  const [skillPick, setSkillPick] = useState('');
  const [defaultRow, setDefaultRow] = useState<PersonaDefault | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [toolRulesTouched, setToolRulesTouched] = useState(false);
  const [localeTouched, setLocaleTouched] = useState(false);
  const [localesReadable, setLocalesReadable] = useState(scope === 'user');
  const [preview, setPreview] = useState<PersonaPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [phiFields, setPhiFields] = useState<string[] | null>(null);
  const [discardOpen, setDiscardOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [publishDiff, setPublishDiff] = useState<PersonaDiff | null>(null);
  const [publishNote, setPublishNote] = useState('');
  const [publishError, setPublishError] = useState<string | null>(null);
  const [publishing, setPublishing] = useState(false);
  const [lifecycleError, setLifecycleError] = useState<string | null>(null);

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
        let locales: Array<{
          locale: string;
          name: string;
          description: string;
          language_notes: string;
        }> = [];
        let currentTools: PersonaTool[] = [];
        let rules: Record<string, 'inherit' | 'allow' | 'deny'> = {};
        if (scope === 'user' && loaded.scope === 'user') {
          const [localeRows, toolsResponse, skillRows] = await Promise.all([
            getPersonaLocales(personaId).catch(() => []),
            getPersonaTools(personaId).catch(() => null),
            getPersonaSkills(personaId).catch(() => []),
          ]);
          locales = localeRows.map((row) => ({
            locale: row.locale,
            name: row.name,
            description: row.description,
            language_notes: row.language_notes,
          }));
          currentTools = toolsResponse?.tools ?? [];
          rules = Object.fromEntries(
            (toolsResponse?.rules ?? []).map((rule) => [rule.tool_key, rule.mode]),
          ) as typeof rules;
          setStaleTools(toolsResponse?.unavailable_tools ?? []);
          setSkills(skillRows);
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
          setSkills(loaded.current_version?.skill_defaults ?? []);
          // Read the *draft/current* version's locales, not the latest
          // published one (the admin editor edits drafts).
          const adminLocales = await getPersonaLocalesForScope(
            scope,
            personaId,
            loaded.current_version?.id ?? null,
          ).catch(() => null);
          if (adminLocales) {
            locales = adminLocales.map((row) => ({
              locale: row.locale,
              name: row.name,
              description: row.description,
              language_notes: row.language_notes,
            }));
            setLocalesReadable(true);
          } else {
            setLocalesReadable(false);
          }
        }
        setSkillCatalog(await listSkillCatalog().catch(() => []));
        setSkillPick('');
        const nextDraft = draftFromPersona(loaded, locales);
        nextDraft.tool_rules = { ...nextDraft.tool_rules, ...rules };
        setPersona(loaded);
        setDraft(nextDraft);
        setBaseline(draftFingerprint(nextDraft));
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
      } else {
        const catalog = await listPersonaTools().catch(() => ({ tools: [] }));
        setPersona(null);
        setDraft(emptyDraft());
        setBaseline(draftFingerprint(emptyDraft()));
        setTools(catalog.tools);
        setToolRulesTouched(false);
        setStaleTools([]);
        setSkills([]);
        setSkillCatalog(await listSkillCatalog().catch(() => []));
        setSkillPick('');
        setSkillsTouched(false);
        setLocalesReadable(scope === 'user');
        setLocaleTouched(false);
      }

      if (scope === 'user') {
        const bootstrap = await getPersonaBootstrap().catch(() => null);
        setDefaultRow(bootstrap?.default ?? null);
      } else {
        setDefaultRow(await getAdminDefault(scope).catch(() => null));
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
      if (draft.description.length > PERSONA_DESCRIPTION_MAX) {
        errors.description = t('persona_editor.description_too_long');
      }
      if (draft.language_notes.length > PERSONA_NOTES_MAX) {
        errors.language_notes = t('persona_editor.notes_too_long');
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
        });
        // Admin rows persist skills on the version via the update payload;
        // the user surface keeps its dedicated skills endpoint.
        if (scope !== 'user' && skillsTouched) {
          payload.skill_defaults = skillInputs(skills);
        }
        const savedPersona = isNew
          ? await createPersonaForScope(scope, payload)
          : await updatePersonaForScope(scope, personaId!, payload);

        if (personaId && skillsTouched && scope === 'user') {
          await putPersonaSkills(personaId, skillInputs(skills));
          setSkillsTouched(false);
        }
        if (scope !== 'user') {
          setSkillsTouched(false);
        }

        if (isNew) {
          navigate(personaEditorPath(scope, savedPersona.id), { replace: true });
          return;
        }
        const nextDraft = draftFromPersona(savedPersona, Object.entries(draft.locale_variants).map(
          ([locale, value]) => ({ locale, ...value }),
        ));
        nextDraft.tool_rules = draft.tool_rules;
        setPersona(savedPersona);
        setBaseline(draftFingerprint(nextDraft));
        setSaved(true);
        setLocaleTouched(false);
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
        } else if (code === 'duplicate_name') {
          setFieldErrors({ name: t('persona_editor.name_duplicate') });
        } else if (code === 'tool_unavailable') {
          setFormError(t('persona_editor.tools_stale'));
        } else if (code === 'step_up_required') {
          setFormError(t('persona_editor.step_up_required'));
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
      personaId,
      scope,
      skills,
      skillsTouched,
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
    setDraft((current) => ({ ...current, ...patch }));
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
      token_estimate: Math.max(
        1,
        Math.round(draft.prompt_template.length / 4),
      ),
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

  const openPublish = async () => {
    if (!personaId || scope === 'user') return;
    setPublishError(null);
    setPublishNote('');
    if (dirty) {
      setPublishError(t('persona_editor.publish_save_first'));
      setPublishOpen(true);
      return;
    }
    try {
      const next = await diffPersona(scope, personaId);
      setPublishDiff(next);
      setPublishOpen(true);
    } catch {
      setPublishError(t('persona_editor.diff_failed'));
      setPublishOpen(true);
    }
  };

  const confirmPublish = async () => {
    if (!personaId || scope === 'user') return;
    if (!publishNote.trim()) {
      setPublishError(t('persona_editor.publish_note_required'));
      return;
    }
    setPublishing(true);
    setPublishError(null);
    try {
      await publishPersona(scope, personaId, publishDiff?.to_hash, publishNote.trim());
      setPublishOpen(false);
      await load();
    } catch {
      setPublishError(t('persona_editor.publish_failed'));
    } finally {
      setPublishing(false);
    }
  };

  if (loading) {
    return (
      <div className="space-y-3" role="status" aria-busy="true">
        <div className="h-8 w-56 animate-pulse rounded bg-slate-200 dark:bg-dark-border" />
        <div className="h-40 animate-pulse rounded-xl bg-slate-100 dark:bg-dark-border/60" />
        <span className="sr-only">{t('common.loading')}</span>
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="space-y-3" role="alert">
        <p className="text-sm text-red-600 dark:text-red-400">{loadError}</p>
        <button
          type="button"
          onClick={() => void load()}
          className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
        >
          {t('persona_editor.retry')}
        </button>
      </div>
    );
  }

  const isDefault = defaultRow?.persona_id === personaId && personaId !== null;
  const defaultLocked = Boolean(defaultRow?.locked);
  const inheritedDefault =
    defaultRow?.persona_id && defaultRow.persona_id !== personaId
      ? defaultRow
      : null;
  const title = isNew
    ? t('persona_editor.editor_new_title')
    : t('persona_editor.editor_edit_title');
  const activeScopeLabel = t(scopeLabelKey(scope));

  return (
    <div className="min-w-0 space-y-4" data-testid={`persona-editor-${scope}`}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <button
          type="button"
          onClick={goBack}
          className="inline-flex items-center gap-2 rounded-lg px-2 py-1 text-sm font-medium text-slate-600 hover:bg-slate-100 dark:text-dark-muted dark:hover:bg-dark-border"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden />
          {t('persona_editor.back')}
        </button>
      </div>

      <SettingsPageHeader
        icon={Sparkles}
        title={title}
        description={t('persona_editor.editor_subtitle')}
        scopeLabel={
          <span className="text-xs uppercase tracking-wide text-slate-500 dark:text-dark-muted">
            {t('persona_editor.editor_scope', { scope: activeScopeLabel })}
          </span>
        }
        actions={
          !editable && !isNew ? (
            <button
              type="button"
              onClick={() => void duplicate()}
              className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
            >
              <Copy className="h-4 w-4" aria-hidden />
              {t('persona_editor.duplicate')}
            </button>
          ) : undefined
        }
      />

      {!editable && !isNew && (
        <p className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800 dark:border-amber-900/40 dark:bg-amber-900/10 dark:text-amber-300" role="status">
          {t('persona_editor.readonly')}
        </p>
      )}

      {formError && (
        <p className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900/40 dark:bg-red-900/10 dark:text-red-300" role="alert">
          {formError}
        </p>
      )}

      {lifecycleError && (
        <p className="text-sm text-red-600 dark:text-red-400" role="alert">
          {lifecycleError}
        </p>
      )}

      <AdminResourceEditor
        mode="save-bar"
        title={t('persona_editor.details_title')}
        description={
          <span className="text-xs text-slate-500 dark:text-dark-muted">
            {persona ? t(statusLabelKey(persona.status)) : t('persona_editor.status_draft')}
          </span>
        }
        dirty={dirty}
        saving={saving}
        saved={saved}
        error={formError}
        validation={
          Object.keys(fieldErrors).length > 0 ? (
            <ul className="space-y-1 text-sm text-red-600 dark:text-red-400" role="alert">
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
                <button
                  type="button"
                  onClick={() => void applyDefault()}
                  disabled={isDefault || defaultLocked || !editable}
                  className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
                >
                  <Star className="h-4 w-4" aria-hidden />
                  {isDefault
                    ? t('persona_editor.default_current')
                    : scope === 'user'
                      ? t('persona_editor.make_default')
                      : scope === 'tenant'
                        ? t('persona_editor.default_tenant')
                        : t('persona_editor.default_system')}
                </button>
              )}
              {writable && scope !== 'user' && (
                <button
                  type="button"
                  onClick={() => void toggleDefaultLock()}
                  disabled={!defaultLocked && !isDefault}
                  className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
                >
                  {defaultLocked
                    ? t('persona_editor.unlock_default')
                    : t('persona_editor.lock_default')}
                </button>
              )}
              {writable && scope !== 'user' && (
                <button
                  type="button"
                  onClick={() => void openPublish()}
                  className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-700"
                >
                  <Upload className="h-4 w-4" aria-hidden />
                  {t('persona_editor.publish')}
                </button>
              )}
              {writable && persona?.copyable && (
                <button
                  type="button"
                  onClick={() => void duplicate()}
                  className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-700 hover:bg-slate-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
                >
                  <Copy className="h-4 w-4" aria-hidden />
                  {t('persona_editor.duplicate')}
                </button>
              )}
              {writable && scope !== 'user' && persona?.status !== 'archived' && (
                <button
                  type="button"
                  onClick={() => setArchiveOpen(true)}
                  className="inline-flex items-center gap-2 rounded-lg border border-amber-300 px-3 py-2 text-sm text-amber-800 hover:bg-amber-50 dark:border-amber-900/40 dark:text-amber-300 dark:hover:bg-amber-900/10"
                >
                  <Archive className="h-4 w-4" aria-hidden />
                  {t('persona_editor.archive')}
                </button>
              )}
              {writable && (
                <button
                  type="button"
                  onClick={() => setDeleteOpen(true)}
                  className="inline-flex items-center gap-2 rounded-lg border border-red-300 px-3 py-2 text-sm text-red-700 hover:bg-red-50 dark:border-red-900/40 dark:text-red-300 dark:hover:bg-red-900/10"
                >
                  <Trash2 className="h-4 w-4" aria-hidden />
                  {t('persona_editor.delete')}
                </button>
              )}
            </div>
          ) : undefined
        }
      >
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="space-y-4">
            <div>
              <label htmlFor="persona-name" className="block text-sm font-medium text-slate-700 dark:text-dark-muted">
                {t('persona_editor.name')}
              </label>
              <input
                id="persona-name"
                value={draft.name}
                maxLength={80}
                disabled={!editable}
                aria-invalid={Boolean(fieldErrors.name)}
                aria-describedby={fieldErrors.name ? 'persona-name-error' : undefined}
                onChange={(event) => updateDraft({ name: event.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                placeholder={t('persona_editor.name_placeholder')}
              />
              {fieldErrors.name && (
                <p id="persona-name-error" className="mt-1 text-xs text-red-600 dark:text-red-400" role="alert">
                  {fieldErrors.name}
                </p>
              )}
              <p className="mt-1 text-xs text-slate-400">{t('persona_editor.name_hint')}</p>
            </div>

            <div>
              <label htmlFor="persona-description" className="block text-sm font-medium text-slate-700 dark:text-dark-muted">
                {t('persona_editor.description')}
              </label>
              <input
                id="persona-description"
                value={draft.description}
                maxLength={200}
                disabled={!editable}
                aria-invalid={Boolean(fieldErrors.description)}
                onChange={(event) => updateDraft({ description: event.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
              />
              <p className="mt-1 text-xs text-slate-400">{t('persona_editor.description_hint')}</p>
            </div>

            <fieldset>
              <legend className="text-sm font-medium text-slate-700 dark:text-dark-muted">
                {t('persona_editor.icon')}
              </legend>
              <div className="mt-2 flex flex-wrap gap-2">
                {Object.entries(PERSONA_ICONS).map(([key, Icon]) => (
                  <button
                    key={key}
                    type="button"
                    disabled={!editable}
                    aria-pressed={draft.icon === key}
                    aria-label={`${t('persona_editor.icon')}: ${key}`}
                    onClick={() => updateDraft({ icon: key })}
                    className={`rounded-lg border p-2 ${
                      draft.icon === key
                        ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-900/20 dark:text-blue-300'
                        : 'border-slate-200 text-slate-500 hover:bg-slate-50 dark:border-dark-border dark:text-dark-muted dark:hover:bg-dark-border'
                    }`}
                  >
                    <Icon className="h-4 w-4" aria-hidden />
                  </button>
                ))}
              </div>
            </fieldset>

            <fieldset>
              <legend className="text-sm font-medium text-slate-700 dark:text-dark-muted">
                {t('persona_editor.accent')}
              </legend>
              <div className="mt-2 flex flex-wrap gap-2">
                {PERSONA_ACCENTS.map((accent) => (
                  <button
                    key={accent}
                    type="button"
                    disabled={!editable}
                    aria-pressed={draft.accent === accent}
                    onClick={() => updateDraft({ accent })}
                    className={`rounded-full border px-3 py-1 text-xs ${
                      draft.accent === accent
                        ? 'border-blue-500 text-blue-700 dark:text-blue-300'
                        : 'border-slate-200 text-slate-500 dark:border-dark-border dark:text-dark-muted'
                    }`}
                  >
                    {t(`persona_editor.accent_${accent}`)}
                  </button>
                ))}
              </div>
            </fieldset>
          </div>

          <div className="space-y-4">
            <div>
              <label htmlFor="persona-language" className="block text-sm font-medium text-slate-700 dark:text-dark-muted">
                {t('persona_editor.reply_language')}
              </label>
              <select
                id="persona-language"
                value={draft.response_language}
                disabled={!editable}
                onChange={(event) => updateDraft({ response_language: event.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
              >
                <option value="auto">{t('persona_editor.reply_auto')}</option>
                {SHIPPED_LOCALES.map((locale) => {
                  const label = localeLabel(locale);
                  return (
                    <option key={locale} value={locale}>
                      {label?.label ?? locale}
                    </option>
                  );
                })}
              </select>
              <p className="mt-1 text-xs text-slate-400">{t('persona_editor.reply_language_hint')}</p>
            </div>

            <div>
              <label htmlFor="persona-notes" className="block text-sm font-medium text-slate-700 dark:text-dark-muted">
                {t('persona_editor.language_notes')}
              </label>
              <textarea
                id="persona-notes"
                value={draft.language_notes}
                maxLength={PERSONA_NOTES_MAX}
                rows={3}
                disabled={!editable}
                onChange={(event) => updateDraft({ language_notes: event.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
              />
              <p className="mt-1 text-xs text-slate-400">{t('persona_editor.language_notes_hint')}</p>
            </div>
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
              tooManySubstitutions: (max) =>
                t('persona_editor.prompt_too_many', { max }),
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
            <h3 id="persona-preview-heading" className="text-sm font-semibold text-slate-900 dark:text-dark-text">
              {t('persona_editor.preview')}
            </h3>
            <button
              type="button"
              onClick={() => void refreshPreview()}
              disabled={previewLoading}
              className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
            >
              {t('persona_editor.preview_refresh')}
            </button>
          </div>
          <p className="mt-1 text-xs text-slate-400">{t('persona_editor.preview_hint')}</p>
          <p className="mt-1 text-xs text-slate-400">{t('persona_editor.preview_order')}</p>
          {previewError && (
            <p className="mt-2 text-xs text-amber-700 dark:text-amber-400" role="alert">
              {previewError}
            </p>
          )}
          {previewLoading ? (
            <p className="mt-2 text-sm text-slate-500" role="status" aria-busy="true">
              {t('common.loading')}
            </p>
          ) : (
            <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-50 p-3 text-xs text-slate-700 dark:bg-dark-border dark:text-dark-text">
              {preview?.rendered || t('persona_editor.preview_empty')}
            </pre>
          )}
          {preview?.token_estimate ? (
            <p className="mt-1 text-xs text-slate-400">
              {t('persona_editor.preview_tokens', { count: preview.token_estimate })}
            </p>
          ) : null}
        </section>

        <section className="mt-6" aria-labelledby="persona-tools-heading">
          <h3 id="persona-tools-heading" className="text-sm font-semibold text-slate-900 dark:text-dark-text">
            {t('persona_editor.tools')}
          </h3>
          <p className="mt-1 text-sm text-slate-600 dark:text-dark-muted">
            {t('persona_editor.tools_header')}
          </p>
          <p className="mt-1 text-xs text-slate-400">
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

        {(skills.length > 0 || (editable && skillCatalog.length > 0)) && (
          <section className="mt-6" aria-labelledby="persona-skills-heading">
            <h3 id="persona-skills-heading" className="text-sm font-semibold text-slate-900 dark:text-dark-text">
              {t('persona_editor.skills')}
            </h3>
            <p className="mt-1 text-xs text-slate-400">{t('persona_editor.skills_hint')}</p>
            <ul className="mt-2 space-y-2">
              {skills.map((skill) => (
                <li key={skill.skill_key} className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2 dark:border-dark-border">
                  <span className="font-mono text-xs text-slate-700 dark:text-dark-text">
                    <bdi>{skill.skill_key}</bdi>
                    {skill.skill_version_id ? (
                      <span className="ml-2 text-[10px] text-slate-400">
                        {skill.skill_version_id.slice(0, 8)}
                      </span>
                    ) : null}
                  </span>
                  <span className="flex items-center gap-3">
                    <label className="flex items-center gap-2 text-xs text-slate-600 dark:text-dark-muted">
                      <input
                        type="checkbox"
                        disabled={!editable}
                        checked={skill.activation === 'always'}
                        onChange={(event) => {
                          setSkillsTouched(true);
                          setSaved(false);
                          setSkills((current) =>
                            current.map((row) =>
                              row.skill_key === skill.skill_key
                                ? { ...row, activation: event.target.checked ? 'always' : 'off' }
                                : row,
                            ),
                          );
                        }}
                      />
                      {t('persona_editor.skills_always')}
                    </label>
                    {editable && (
                      <button
                        type="button"
                        aria-label={t('persona_editor.skills_remove', { key: skill.skill_key })}
                        onClick={() => {
                          setSkillsTouched(true);
                          setSaved(false);
                          setSkills((current) =>
                            current.filter((row) => row.skill_key !== skill.skill_key),
                          );
                        }}
                        className="rounded p-1 text-slate-400 hover:bg-slate-100 hover:text-red-600 dark:hover:bg-dark-border"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden />
                      </button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
            {editable && skillCatalog.length > 0 && (
              <div className="mt-2 flex flex-wrap items-end gap-2">
                <label className="text-xs text-slate-600 dark:text-dark-muted">
                  {t('persona_editor.skills_pick')}
                  <select
                    value={skillPick}
                    onChange={(event) => setSkillPick(event.target.value)}
                    className="mt-1 block rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                  >
                    <option value="">{t('persona_editor.skills_pick_none')}</option>
                    {skillCatalog.map((entry) => (
                      <option key={entry.version.id} value={entry.version.id}>
                        {`${entry.name} — v${entry.version.version} (${entry.scope})`}
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  disabled={!skillPick}
                  onClick={() => {
                    const entry = skillCatalog.find((row) => row.version.id === skillPick);
                    if (!entry) return;
                    if (skills.some((row) => row.skill_key === entry.key)) return;
                    setSkillsTouched(true);
                    setSaved(false);
                    setSkills((current) => [
                      ...current,
                      {
                        skill_key: entry.key,
                        activation: 'off',
                        variables: {},
                        priority: 0,
                        skill_version_id: entry.version.id,
                      },
                    ]);
                    setSkillPick('');
                  }}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
                >
                  {t('persona_editor.skills_add')}
                </button>
              </div>
            )}
          </section>
        )}

        {localesReadable && (
          <section className="mt-6" aria-labelledby="persona-locales-heading">
            <h3 id="persona-locales-heading" className="text-sm font-semibold text-slate-900 dark:text-dark-text">
              {t('persona_editor.locales')}
            </h3>
            <p className="mt-1 text-xs text-slate-400">{t('persona_editor.locales_hint')}</p>
            <div className="mt-2 space-y-2">
              {SHIPPED_LOCALES.map((locale) => {
                const value = draft.locale_variants[locale] ?? {
                  name: '',
                  description: '',
                  language_notes: '',
                };
                const label = localeLabel(locale);
                return (
                  <details key={locale} className="rounded-lg border border-slate-200 px-3 py-2 dark:border-dark-border">
                    <summary className="flex cursor-pointer items-center justify-between text-sm text-slate-700 dark:text-dark-text">
                      <span>
                        <bdi>{label?.label ?? localeName(locale)}</bdi>
                        <span className="ml-2 text-xs text-slate-400">{locale}</span>
                      </span>
                      {!value.name && (
                        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] uppercase tracking-wide text-slate-500 dark:bg-dark-border dark:text-dark-muted">
                          {t('persona_editor.locale_not_localized')}
                        </span>
                      )}
                    </summary>
                    <div className="mt-3 grid gap-2 sm:grid-cols-2">
                      <label className="block text-xs text-slate-600 dark:text-dark-muted">
                        {t('persona_editor.locale_name')}
                        <input
                          value={value.name}
                          disabled={!editable}
                          onChange={(event) => {
                            setSaved(false);
                            setLocaleTouched(true);
                            setDraft((current) => ({
                              ...current,
                              locale_variants: {
                                ...current.locale_variants,
                                [locale]: { ...value, name: event.target.value },
                              },
                            }));
                          }}
                          className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                        />
                      </label>
                      <label className="block text-xs text-slate-600 dark:text-dark-muted">
                        {t('persona_editor.locale_description')}
                        <input
                          value={value.description}
                          disabled={!editable}
                          onChange={(event) => {
                            setSaved(false);
                            setLocaleTouched(true);
                            setDraft((current) => ({
                              ...current,
                              locale_variants: {
                                ...current.locale_variants,
                                [locale]: { ...value, description: event.target.value },
                              },
                            }));
                          }}
                          className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                        />
                      </label>
                      <label className="block text-xs text-slate-600 dark:text-dark-muted sm:col-span-2">
                        {t('persona_editor.locale_notes')}
                        <textarea
                          value={value.language_notes}
                          rows={2}
                          disabled={!editable}
                          onChange={(event) => {
                            setSaved(false);
                            setLocaleTouched(true);
                            setDraft((current) => ({
                              ...current,
                              locale_variants: {
                                ...current.locale_variants,
                                [locale]: { ...value, language_notes: event.target.value },
                              },
                            }));
                          }}
                          className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                        />
                      </label>
                    </div>
                  </details>
                );
              })}
            </div>
          </section>
        )}

        <section className="mt-6" aria-labelledby="persona-default-heading">
          <h3 id="persona-default-heading" className="text-sm font-semibold text-slate-900 dark:text-dark-text">
            {t('persona_editor.default')}
          </h3>
          <p className="mt-1 text-xs text-slate-400">
            {scope === 'user'
              ? t('persona_editor.default_hint')
              : scope === 'tenant'
                ? t('persona_editor.default_hint_tenant')
                : t('persona_editor.default_hint_system')}
          </p>
          {isDefault ? (
            <p className="mt-2 text-sm font-medium text-emerald-700 dark:text-emerald-400" role="status">
              {adminScope ? t('persona_editor.default_for_everyone') : t('persona_editor.default_current')}
            </p>
          ) : inheritedDefault ? (
            <p className="mt-2 text-sm text-slate-600 dark:text-dark-muted">
              {t('persona_editor.default_inherited_scope', {
                scope: t(scopeLabelKey(inheritedDefault.scope as 'user' | 'tenant' | 'system')),
              })}
            </p>
          ) : null}
          {defaultLocked && (
            <p className="mt-1 text-xs text-amber-700 dark:text-amber-400" role="status">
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

      <Modal
        open={publishOpen}
        onOpenChange={setPublishOpen}
        title={t('persona_editor.publish_title')}
        description={t('persona_editor.publish_body', {
          version: publishDiff?.to_version?.version ?? '',
        })}
        footer={
          <div className="flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setPublishOpen(false)}
              className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-border"
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              disabled={publishing}
              onClick={() => void confirmPublish()}
              className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {publishing ? t('persona_editor.publishing') : t('persona_editor.publish_confirm')}
            </button>
          </div>
        }
      >
        <div className="space-y-3">
          {publishError && (
            <p className="text-sm text-red-600 dark:text-red-400" role="alert">
              {publishError}
            </p>
          )}
          {publishDiff ? (
            <div className="rounded-lg bg-slate-50 p-3 text-xs dark:bg-dark-border">
              <p className="font-semibold text-slate-700 dark:text-dark-text">
                {t('persona_editor.publish_diff')}
              </p>
              <p className="mt-1 text-slate-600 dark:text-dark-muted">
                {publishDiff.changed.length > 0
                  ? publishDiff.changed.join(', ')
                  : t('persona_editor.publish_no_diff')}
              </p>
            </div>
          ) : null}
          <label className="block text-sm font-medium text-slate-700 dark:text-dark-muted">
            {t('persona_editor.publish_note')}
            <textarea
              value={publishNote}
              onChange={(event) => setPublishNote(event.target.value)}
              rows={3}
              placeholder={t('persona_editor.publish_note_hint')}
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
            />
          </label>
        </div>
      </Modal>
    </div>
  );
}
