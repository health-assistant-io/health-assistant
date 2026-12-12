import React from 'react';
import { useTranslation } from 'react-i18next';

/**
 * The small per-turn attribution chip (plan 87 §5): shown only on turns whose
 * persona differs from the conversation's current persona. The name is data,
 * never translated, and isolated with `<bdi>`.
 */
export const PersonaTurnChip: React.FC<{ name: string }> = ({ name }) => {
  const { t } = useTranslation();
  return (
    <span
      data-testid="persona-turn-chip"
      title={t('ai_chat.persona.turn_chip', { name })}
      className="not-prose inline-flex max-w-full items-center gap-1 rounded-full border border-[var(--as-border)] bg-[var(--as-secondary)] px-2 py-0.5 text-[10px] font-medium text-[var(--as-muted-fg)]"
    >
      <bdi className="truncate">{name}</bdi>
    </span>
  );
};
