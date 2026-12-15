import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useTranslation } from 'react-i18next';

import {
  duplicatePersona as duplicatePersonaApi,
  getPersonaBootstrap,
  personaErrorCode,
  setPersonaDefault,
  switchSessionPersona,
  type Persona,
  type PersonaDefault,
  type PersonaTool,
} from '../../../api/personas';
import { personaEditorPath, personaListPath } from '../../../config/settingsRoutes';

/**
 * One persona reply. `personaName` is the app-side turn attribution used for
 * the small chip shown on turns that predate the conversation's current
 * persona (plan 87 §5). Server turns may also carry it in
 * `metadata_json.persona`; a missing value shows no chip.
 */
export interface PersonaController {
  enabled: boolean;
  loading: boolean;
  /** Visible personas (own + published org rows), unchanged by the picker. */
  personas: Persona[];
  defaultPersona: PersonaDefault | null;
  /** The persona that owns the conversation's history; flips on the next send. */
  activeId: string | null;
  activeName: string | null;
  /**
   * The chosen-but-not-yet-used persona. D1 (plan 243): the trigger renders
   * this pending identity + Pending badge; the effective persona/attribution
   * flips when the next message is sent.
   */
  pendingId: string | null;
  pendingName: string | null;
  switching: boolean;
  offline: boolean;
  /** A tombstoned/deleted persona blocks the next send until the user switches. */
  blocked: boolean;
  /** Bootstrap tool data used to compute per-row unavailable/tool-loss state. */
  toolCatalog?: PersonaTool[];
  unavailableTools?: string[];
  /** The session pin was deleted/archived and needs an explicit new choice. */
  pinnedUnavailable?: boolean;
  /** Library picker actions: create / manage / duplicate. */
  onCreate?: () => void;
  onManage?: () => void;
  onDuplicate?: (personaId: string) => Promise<void> | void;
  listError: string | null;
  switchError: string | null;
  switchErrorCode: string | null;
  /** A non-zero value asks the mounted switcher to open (the `/persona` path). */
  openSignal: number;
  requestOpen: () => void;
  reload: () => Promise<void>;
  select: (personaId: string) => Promise<void>;
  undo: () => Promise<void>;
  makeDefault: (personaId: string) => Promise<void>;
  /** Select the effective default (A17 "Switch to default"). */
  selectDefault: () => Promise<void>;
  dismissSwitchError: () => void;
  /** Apply/flush the pending switch before a turn; false means the send is blocked. */
  beforeSend: () => Promise<{ ok: boolean; persona?: Persona | null }>;
  /** New chat: drop a pending switch and fall back to the default identity. */
  resetForNewChat: () => void;
}

export const PersonaControllerContext = createContext<PersonaController | null>(null);

export function usePersonaControllerContext(): PersonaController {
  const controller = useContext(PersonaControllerContext);
  if (controller === null) {
    throw new Error('usePersonaControllerContext requires a PersonaControllerContext provider');
  }
  return controller;
}

function useOnlineStatus(): boolean {
  const [online, setOnline] = useState(() => {
    if (typeof navigator === 'undefined' || typeof navigator.onLine !== 'boolean') return true;
    return navigator.onLine;
  });
  useEffect(() => {
    const update = () => setOnline(navigator.onLine);
    window.addEventListener('online', update);
    window.addEventListener('offline', update);
    return () => {
      window.removeEventListener('online', update);
      window.removeEventListener('offline', update);
    };
  }, []);
  return online;
}

interface UsePersonaControllerOptions {
  sessionId: string | null;
  /** A turn is streaming/pending — a switch queues, it never aborts the turn. */
  sending: boolean;
  /** A card or ask_user pause blocks the switch until it is resolved. */
  hasPendingHitl: boolean;
  /** Router navigation hook for the picker's manage/create/duplicate actions. */
  navigateTo?: (path: string) => void;
}

export function usePersonaController({
  sessionId,
  sending,
  hasPendingHitl,
  navigateTo,
}: UsePersonaControllerOptions): PersonaController {
  const { t } = useTranslation();
  const offline = !useOnlineStatus();
  const tRef = useRef(t);
  tRef.current = t;

  const [enabled, setEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [personas, setPersonas] = useState<Persona[]>([]);
  const [defaultPersona, setDefaultPersona] = useState<PersonaDefault | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [previousId, setPreviousId] = useState<string | null>(null);
  const [switching, setSwitching] = useState(false);
  const [toolCatalog, setToolCatalog] = useState<PersonaTool[]>([]);
  const [unavailableTools, setUnavailableTools] = useState<string[]>([]);
  const [pinnedUnavailable, setPinnedUnavailable] = useState(false);

  // Serialized switch chain + epoch: rapid A→B selections apply in order and
  // stale responses are ignored instead of diverging from the server pin.
  const switchChainRef = useRef<Promise<unknown>>(Promise.resolve());
  const switchEpochRef = useRef(0);
  const switchInFlightRef = useRef(false);
  const [blocked, setBlocked] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [switchError, setSwitchError] = useState<string | null>(null);
  const [switchErrorCode, setSwitchErrorCode] = useState<string | null>(null);
  const [openSignal, setOpenSignal] = useState(0);

  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const sendingRef = useRef(sending);
  sendingRef.current = sending;
  const hitlRef = useRef(hasPendingHitl);
  hitlRef.current = hasPendingHitl;
  const offlineRef = useRef(offline);
  offlineRef.current = offline;
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const personasRef = useRef(personas);
  personasRef.current = personas;
  const defaultRef = useRef(defaultPersona);
  defaultRef.current = defaultPersona;
  const activeRef = useRef(activeId);
  activeRef.current = activeId;
  const pendingRef = useRef(pendingId);
  pendingRef.current = pendingId;
  const previousRef = useRef(previousId);
  previousRef.current = previousId;
  const blockedRef = useRef(blocked);
  blockedRef.current = blocked;
  // Whether the pending persona has already been written to the session row.
  const appliedRef = useRef(false);
  // The session's server-side pin (or the effective default for a new chat).
  const serverIdRef = useRef<string | null>(null);

  const clearSwitchError = useCallback(() => {
    setSwitchError(null);
    setSwitchErrorCode(null);
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    setListError(null);
    try {
      const data = await getPersonaBootstrap(sessionIdRef.current);
      setEnabled(data.enabled);
      setPersonas(data.personas);
      setDefaultPersona(data.default ?? null);
      setToolCatalog(data.tool_catalog ?? []);
      setUnavailableTools(data.unavailable_tools ?? []);

      const pinnedUnavailableFlag = Boolean(data.pinned_unavailable);
      const pinnedId =
        data.pinned?.persona_id ??
        data.pinned_persona_id ??
        data.default?.persona_id ??
        null;
      // A deleted/inaccessible session pin is not a selectable persona: keep
      // its id distinct from the effective default (the picker resolves an
      // unknown non-null id to "Choose a persona", not the first/default row)
      // so selecting any visible row, including the default, can recover.
      const pinned = pinnedUnavailableFlag
        ? data.pinned_persona_id ?? '__pinned_unavailable__'
        : pinnedId;
      serverIdRef.current = pinned;
      setPinnedUnavailable(pinnedUnavailableFlag);
      // A local pending choice owns the trigger until the next send; a
      // background reload must not flip it early.
      if (pendingRef.current === null) {
        setActiveId(pinned);
      }
      if (
        data.enabled &&
        (pinnedUnavailableFlag ||
          (pinnedId !== null &&
            data.personas.length > 0 &&
            !data.personas.some((persona) => persona.id === pinnedId)))
      ) {
        setBlocked(true);
      } else if (pendingRef.current === null) {
        setBlocked(false);
      }
    } catch {
      setListError(tRef.current('ai_chat.persona.load_error'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload, sessionId]);

  const applySwitch = useCallback(
    (personaId: string, name: string): Promise<boolean> => {
      const sid = sessionIdRef.current;
      clearSwitchError();
      // Publish the pending choice *before* the write: a send that lands while
      // the switch request is in flight must wait for it, not use the old pin.
      setPendingId(personaId);
      appliedRef.current = false;
      if (sid === null) {
        // No session exists yet: the first send creates it; the reload effect
        // applies the pending choice as soon as the id arrives.
        return Promise.resolve(true);
      }
      const epoch = ++switchEpochRef.current;
      switchInFlightRef.current = true;
      setSwitching(true);
      const run = switchChainRef.current.then(async (): Promise<boolean> => {
        // A newer selection (or undo) superseded this queued request.
        if (switchEpochRef.current !== epoch) return false;
        try {
          await switchSessionPersona(sid, { persona_id: personaId });
          if (switchEpochRef.current !== epoch) return false;
          serverIdRef.current = personaId;
          appliedRef.current = true;
          setBlocked(false);
          return true;
        } catch (error) {
          if (switchEpochRef.current !== epoch) return false;
          const code = personaErrorCode(error);
          setSwitchErrorCode(code);
          if (code === 'pending_hitl') {
            setSwitchError(t('ai_chat.persona.blocked_hitl'));
          } else if (code === 'persona_unavailable') {
            setSwitchError(t('ai_chat.persona.blocked_unavailable'));
          } else if (code === 'persona_forbidden') {
            setSwitchError(t('ai_chat.persona.forbidden'));
          } else {
            setSwitchError(t('ai_chat.persona.switch_error', { name }));
          }
          setPendingId(null);
          appliedRef.current = false;
          return false;
        } finally {
          if (switchEpochRef.current === epoch) {
            switchInFlightRef.current = false;
            setSwitching(false);
          }
        }
      });
      switchChainRef.current = run.catch(() => false);
      return run;
    },
    [clearSwitchError, t],
  );

  const select = useCallback(
    async (personaId: string) => {
      if (!enabledRef.current) return;
      const target = personasRef.current.find((persona) => persona.id === personaId);
      if (!target || target.status === 'archived') return;
      if (offlineRef.current) {
        setSwitchErrorCode('offline');
        setSwitchError(t('ai_chat.persona.offline'));
        return;
      }
      if (hitlRef.current) {
        setSwitchErrorCode('pending_hitl');
        setSwitchError(t('ai_chat.persona.blocked_hitl'));
        return;
      }
      if (personaId === pendingRef.current) return;
      clearSwitchError();
      if (
        personaId === activeRef.current &&
        pendingRef.current === null &&
        !blockedRef.current
      ) {
        return;
      }

      setPreviousId(activeRef.current);

      // In-flight turn: queue the choice; the trigger keeps the active
      // persona and the strip offers "Stop and switch".
      if (sendingRef.current) {
        setPendingId(personaId);
        appliedRef.current = false;
        return;
      }
      await applySwitch(personaId, target.name);
    },
    [applySwitch, clearSwitchError, t],
  );

  // A queued switch (streaming) and a first-message choice (no session yet)
  // both apply once the turn finishes and the session id is known.
  useEffect(() => {
    if (sending || sessionId === null) return;
    if (pendingRef.current === null || appliedRef.current) return;
    const target = personasRef.current.find((persona) => persona.id === pendingRef.current);
    if (target) {
      void applySwitch(target.id, target.name);
    }
  }, [sending, sessionId, applySwitch]);

  const undo = useCallback(async () => {
    const pending = pendingRef.current;
    if (pending === null) return;
    const previous = previousRef.current ?? activeRef.current;
    const wasApplied = appliedRef.current;
    const hadInFlight = switchInFlightRef.current;
    const epoch = ++switchEpochRef.current;
    switchInFlightRef.current = false;
    setSwitching(false);
    setPendingId(null);
    appliedRef.current = false;
    setPreviousId(null);
    clearSwitchError();
    const sid = sessionIdRef.current;
    if (
      (wasApplied || hadInFlight) &&
      sid !== null &&
      previous !== null &&
      previous !== pending
    ) {
      const revert = switchChainRef.current.then(async () => {
        if (switchEpochRef.current !== epoch) return;
        try {
          await switchSessionPersona(sid, { persona_id: previous });
          if (switchEpochRef.current === epoch) {
            serverIdRef.current = previous;
            appliedRef.current = false;
          }
        } catch {
          if (switchEpochRef.current === epoch) {
            setSwitchError(t('ai_chat.persona.undo_error'));
          }
        }
      });
      switchChainRef.current = revert.catch(() => undefined);
      await revert;
    }
  }, [clearSwitchError, t]);

  const makeDefault = useCallback(
    async (personaId: string) => {
      clearSwitchError();
      try {
        const row = await setPersonaDefault(personaId);
        setDefaultPersona(row);
      } catch (error) {
        const code = personaErrorCode(error);
        setSwitchErrorCode(code);
        setSwitchError(
          code === 'default_locked'
            ? t('ai_chat.persona.default_locked')
            : t('ai_chat.persona.default_error'),
        );
      }
    },
    [clearSwitchError, t],
  );

  const selectDefault = useCallback(async () => {
    const target =
      defaultRef.current?.persona_id ??
      personasRef.current.find((persona) => persona.status !== 'archived')?.id ??
      null;
    if (target !== null) {
      await select(target);
    }
  }, [select]);

  const beforeSend = useCallback(async (): Promise<{ ok: boolean; persona?: Persona | null }> => {
    if (blockedRef.current) return { ok: false };
    const pending = pendingRef.current;
    if (pending === null) {
      return { ok: true, persona: personasRef.current.find((p) => p.id === activeRef.current) ?? null };
    }
    const target = personasRef.current.find((persona) => persona.id === pending) ?? null;
    if (target === null) {
      setBlocked(true);
      return { ok: false };
    }
    if (!appliedRef.current) {
      if (sessionIdRef.current === null) {
        // The first message creates the session. Carry the chosen persona in
        // the request so the server pins it on the new row; the choice becomes
        // active rather than being silently dropped.
        setActiveId(target.id);
        setPendingId(null);
        setPreviousId(null);
        serverIdRef.current = target.id;
        return { ok: true, persona: target };
      }
      const applied = await applySwitch(target.id, target.name);
      if (!applied) return { ok: false };
    }
    setActiveId(target.id);
    setPendingId(null);
    setPreviousId(null);
    appliedRef.current = false;
    return { ok: true, persona: target };
  }, [applySwitch]);

  const resetForNewChat = useCallback(() => {
    setPendingId(null);
    setPreviousId(null);
    appliedRef.current = false;
    clearSwitchError();
    const next = defaultRef.current?.persona_id ?? null;
    serverIdRef.current = next;
    setActiveId(next);
    setBlocked(false);
  }, [clearSwitchError]);

  const activeName = useMemo(
    () => personas.find((persona) => persona.id === activeId)?.name ?? null,
    [personas, activeId],
  );
  const pendingName = useMemo(
    () => personas.find((persona) => persona.id === pendingId)?.name ?? null,
    [personas, pendingId],
  );

  const requestOpen = useCallback(() => {
    if (!enabledRef.current) return;
    setOpenSignal((value) => value + 1);
  }, []);

  const openCreate = useCallback(() => {
    navigateTo?.(personaEditorPath('user'));
  }, [navigateTo]);

  const openManage = useCallback(() => {
    navigateTo?.(personaListPath('user'));
  }, [navigateTo]);

  const duplicatePersona = useCallback(
    async (personaId: string) => {
      clearSwitchError();
      try {
        const created = await duplicatePersonaApi(personaId);
        navigateTo?.(personaEditorPath('user', created.id));
      } catch (error) {
        setSwitchErrorCode(personaErrorCode(error));
        setSwitchError(tRef.current('persona_editor.duplicate_failed'));
      }
    },
    [clearSwitchError, navigateTo],
  );

  return {
    enabled,
    loading,
    personas,
    defaultPersona,
    activeId,
    activeName,
    pendingId,
    pendingName,
    switching,
    offline,
    blocked,
    toolCatalog,
    unavailableTools,
    pinnedUnavailable,
    onCreate: navigateTo ? openCreate : undefined,
    onManage: navigateTo ? openManage : undefined,
    onDuplicate: navigateTo ? duplicatePersona : undefined,
    listError,
    switchError,
    switchErrorCode,
    openSignal,
    requestOpen,
    reload,
    select,
    undo,
    makeDefault,
    selectDefault,
    dismissSwitchError: clearSwitchError,
    beforeSend,
    resetForNewChat,
  };
}

export function PersonaControllerProvider({
  controller,
  children,
}: {
  controller: PersonaController;
  children: React.ReactNode;
}) {
  return (
    <PersonaControllerContext.Provider value={controller}>
      {children}
    </PersonaControllerContext.Provider>
  );
}
