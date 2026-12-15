import React, { useMemo } from 'react';
import { useTranslation } from 'react-i18next';

import { Button } from '@neuronection/assistant-ui/button';

import { PersonaSwitchStrip } from '../../ui/persona';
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
 * Actionable switch notices (plan 87 §5, plan 247 §3, owner UX feedback
 * 2026-12-15). Pending identity is already visible on the trigger/picker row
 * (D1), so no pending success strip is rendered. Only genuinely actionable
 * states remain: blocked/unavailable, archived, and failed switches.
 */
export const PersonaPendingStrip: React.FC<{
  sending?: boolean;
  onStop?: () => void;
  onSwitchDefault?: () => void;
  onOpen?: () => void;
}> = ({ onSwitchDefault, onOpen }) => {
  const persona = usePersonaControllerContext();
  const { t } = useTranslation();

  const labels = useMemo(
    () => ({
      blocked: () => t('ai_chat.persona.blocked_unavailable'),
      error: () => persona.switchError ?? '',
      retryAction:
        persona.switchErrorCode === 'persona_forbidden'
          ? t('ai_chat.persona.switch_to_default')
          : t('ai_chat.persona.choose_another'),
      dismissAction: t('ai_chat.persona.dismiss'),
    }),
    [persona.switchError, persona.switchErrorCode, t],
  );

  if (persona.blocked) {
    return (
      <PersonaSwitchStrip
        state="blocked"
        pendingName=""
        labels={labels}
        onRetry={onOpen}
        className="w-full text-xs"
      />
    );
  }

  // Pending identity lives on the trigger/picker row; no redundant strip.
  if (persona.pendingName) {
    return null;
  }

  const activePersona = persona.personas.find((row) => row.id === persona.activeId);
  if (activePersona?.status === 'archived') {
    return (
      <div
        role="status"
        aria-live="polite"
        className="flex w-full flex-wrap items-center gap-2 rounded-[var(--as-radius)] border border-[var(--as-border)] bg-[var(--as-secondary)] px-3 py-2 text-xs text-[var(--as-fg)]"
      >
        <span className="min-w-0 flex-1">
          <SentenceWithName
            template={t('ai_chat.persona.archived_notice', { name: '__NAME__' })}
            name={activePersona.name}
          />
        </span>
        {onOpen ? (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={onOpen}
            className="max-sm:min-h-11"
          >
            {t('ai_chat.persona.switch_persona')}
          </Button>
        ) : null}
      </div>
    );
  }

  if (persona.switchError) {
    const canSwitchDefault =
      persona.switchErrorCode === 'persona_forbidden' && onSwitchDefault;
    return (
      <PersonaSwitchStrip
        state="error"
        pendingName=""
        labels={labels}
        onRetry={canSwitchDefault ? onSwitchDefault : undefined}
        onDismiss={persona.dismissSwitchError}
        className="w-full text-xs"
      />
    );
  }

  return null;
};
