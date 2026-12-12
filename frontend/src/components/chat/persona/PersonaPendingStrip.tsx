import React from 'react';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, Undo2, X } from 'lucide-react';

import { usePersonaControllerContext } from './usePersonaController';

/** Render a translated sentence around an authored persona name so bidi
 * names stay isolated (`<bdi>`) without translating the name itself. */
function SentenceWithName({
  template,
  name,
}: {
  template: string;
  name: string;
}): React.ReactElement {
  const [before, after = ''] = template.split('__NAME__');
  return (
    <>
      {before}
      <bdi>{name}</bdi>
      {after}
    </>
  );
}

/**
 * Composer strip for switch semantics (plan 87 §5): the pending persona is
 * announced here, never in the toolbar, with Undo until the next send. While a
 * reply streams the same strip gains "Stop and switch"; a pending HITL/failed
 * selection shows the blocking reason in an alert instead.
 */
export const PersonaPendingStrip: React.FC<{
  sending?: boolean;
  onStop?: () => void;
  onSwitchDefault?: () => void;
  onOpen?: () => void;
}> = ({ sending = false, onStop, onSwitchDefault, onOpen }) => {
  const persona = usePersonaControllerContext();
  const { t } = useTranslation();

  if (persona.blocked) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex w-full items-center gap-2 rounded-[var(--as-radius-md)] border border-[var(--as-warning)]/40 bg-[var(--as-warning)]/10 px-3 py-2 text-xs text-[var(--as-fg)]"
      >
        <AlertTriangle aria-hidden className="size-3.5 shrink-0 text-[var(--as-warning)]" />
        <span className="min-w-0 flex-1">{t('ai_chat.persona.blocked_unavailable')}</span>
        {onOpen ? (
          <button
            type="button"
            onClick={onOpen}
            className="shrink-0 rounded-[var(--as-radius-sm)] px-2 py-1 font-semibold text-[var(--as-primary)] hover:bg-[var(--as-secondary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
          >
            {t('ai_chat.persona.choose_another')}
          </button>
        ) : null}
      </div>
    );
  }

  if (persona.pendingName) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex w-full flex-wrap items-center gap-2 rounded-[var(--as-radius-md)] border border-[var(--as-border)] bg-[var(--as-secondary)] px-3 py-2 text-xs text-[var(--as-fg)]"
      >
        <span className="min-w-0 flex-1" data-testid="persona-pending-strip">
          <SentenceWithName
            template={t('ai_chat.persona.pending_strip', { name: '__NAME__' })}
            name={persona.pendingName}
          />
        </span>
        {sending && onStop ? (
          <button
            type="button"
            onClick={onStop}
            className="shrink-0 rounded-[var(--as-radius-sm)] px-2 py-1 font-semibold text-[var(--as-primary)] hover:bg-[var(--as-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
          >
            {t('ai_chat.persona.stop_and_switch')}
          </button>
        ) : null}
        <button
          type="button"
          onClick={() => void persona.undo()}
          className="inline-flex shrink-0 items-center gap-1 rounded-[var(--as-radius-sm)] px-2 py-1 font-semibold text-[var(--as-primary)] hover:bg-[var(--as-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
        >
          <Undo2 aria-hidden className="size-3" />
          {t('ai_chat.persona.undo')}
        </button>
      </div>
    );
  }

  const activePersona = persona.personas.find((row) => row.id === persona.activeId);
  if (activePersona?.status === 'archived') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex w-full flex-wrap items-center gap-2 rounded-[var(--as-radius-md)] border border-[var(--as-border)] bg-[var(--as-secondary)] px-3 py-2 text-xs text-[var(--as-fg)]"
      >
        <span className="min-w-0 flex-1">
          <SentenceWithName
            template={t('ai_chat.persona.archived_notice', { name: '__NAME__' })}
            name={activePersona.name}
          />
        </span>
        {onOpen ? (
          <button
            type="button"
            onClick={onOpen}
            className="shrink-0 rounded-[var(--as-radius-sm)] px-2 py-1 font-semibold text-[var(--as-primary)] hover:bg-[var(--as-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
          >
            {t('ai_chat.persona.switch_persona')}
          </button>
        ) : null}
      </div>
    );
  }

  if (persona.switchError) {
    return (
      <div
        role="alert"
        className="flex w-full flex-wrap items-center gap-2 rounded-[var(--as-radius-md)] border border-[var(--as-danger)]/40 bg-[var(--as-danger)]/10 px-3 py-2 text-xs text-[var(--as-fg)]"
      >
        <AlertTriangle aria-hidden className="size-3.5 shrink-0 text-[var(--as-danger)]" />
        <span className="min-w-0 flex-1">{persona.switchError}</span>
        {persona.switchErrorCode === 'persona_forbidden' && onSwitchDefault ? (
          <button
            type="button"
            onClick={onSwitchDefault}
            className="shrink-0 rounded-[var(--as-radius-sm)] px-2 py-1 font-semibold text-[var(--as-primary)] hover:bg-[var(--as-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
          >
            {t('ai_chat.persona.switch_to_default')}
          </button>
        ) : null}
        <button
          type="button"
          onClick={persona.dismissSwitchError}
          aria-label={t('ai_chat.persona.dismiss')}
          className="shrink-0 rounded-[var(--as-radius-sm)] p-1 text-[var(--as-muted-fg)] hover:bg-[var(--as-surface)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
        >
          <X aria-hidden className="size-3" />
        </button>
      </div>
    );
  }

  return null;
};
