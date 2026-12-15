import { useCallback, useEffect, useMemo, useState } from 'react';
import { ShieldCheck } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  getToolPolicy,
  listPersonaTools,
  putToolPolicy,
  type PersonaTool,
  type ToolPolicy,
  type ToolPolicyRule,
} from '../../../api/personas';
import {
  Badge,
  Button,
  Combobox,
  Input,
  Skeleton,
} from './personaUi';

type Decision = 'inherit' | 'allow' | 'deny';

interface DecisionRow {
  decision: Decision;
  locked: boolean;
}

const DECISIONS: Decision[] = ['inherit', 'allow', 'deny'];

/**
 * Tenant/system tool ceiling (plan 87c §4.6, §4.10 admin surface). It is the
 * organization half of the resolver: a locked decision cannot be widened by a
 * persona; unlocked rows can. Health has no per-user tool grants, so this is
 * the only authority editor next to the persona matrix.
 */
export function PersonaToolPolicyCard({ scope }: { scope: 'tenant' | 'system' }) {
  const { t } = useTranslation();
  const [tools, setTools] = useState<PersonaTool[]>([]);
  const [policy, setPolicy] = useState<ToolPolicy | null>(null);
  const [rows, setRows] = useState<Record<string, DecisionRow>>({});
  const [mode, setMode] = useState<'open' | 'closed'>('open');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const load = useCallback(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    Promise.all([listPersonaTools(), getToolPolicy(scope)])
      .then(([catalog, current]) => {
        if (cancelled) return;
        setTools(catalog.tools.filter((tool) => tool.persona_selectable && !tool.always_on));
        setPolicy(current);
        setMode(current.allowlist_mode === 'closed' ? 'closed' : 'open');
        const next: Record<string, DecisionRow> = {};
        for (const rule of current.rules) {
          next[rule.tool_key] = {
            decision: rule.decision,
            locked: Boolean(rule.locked),
          };
        }
        setRows(next);
      })
      .catch(() => {
        if (!cancelled) setError(t('persona_editor.tool_policy_error'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [scope, t]);

  useEffect(() => load(), [load]);

  const available = useMemo(
    () => tools.filter((tool) => tool.available && !tool.locked),
    [tools],
  );

  const update = (key: string, patch: Partial<DecisionRow>) => {
    setSaved(false);
    setRows((current) => ({
      ...current,
      [key]: { ...current[key], decision: 'inherit', locked: false, ...patch },
    }));
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const rules: ToolPolicyRule[] = Object.entries(rows)
        .filter(([, row]) => row.decision !== 'inherit')
        .map(([tool_key, row]) => ({
          tool_key,
          decision: row.decision === 'allow' ? 'allow' : 'deny',
          locked: row.locked,
          config_profile_id: null,
        }));
      const next = await putToolPolicy(scope, { allowlist_mode: mode, rules });
      setPolicy(next);
      setSaved(true);
    } catch {
      setError(t('persona_editor.tool_policy_save_error'));
    } finally {
      setSaving(false);
    }
  };

  const decisionOptions = useMemo(
    () =>
      DECISIONS.map((decision) => ({
        value: decision,
        label:
          decision === 'inherit'
            ? t('persona_editor.tool_policy_inherit')
            : decision === 'allow'
              ? t('persona_editor.tool_policy_allow')
              : t('persona_editor.tool_policy_deny'),
      })),
    [t],
  );

  return (
    <section
      className="mt-6 rounded-[var(--as-radius-lg)] border border-[var(--as-border)] bg-[var(--as-surface)]"
      aria-labelledby="persona-tool-policy-heading"
      data-as="persona-tool-policy"
    >
      <div className="flex items-center gap-2 border-b border-[var(--as-border)] px-4 py-3 sm:px-5">
        <ShieldCheck className="size-4 text-[var(--as-muted-fg)]" aria-hidden />
        <h3
          id="persona-tool-policy-heading"
          className="text-sm font-semibold text-[var(--as-fg)]"
        >
          {t('persona_editor.tool_policy_title')}
        </h3>
      </div>
      <div className="space-y-4 px-4 py-4 sm:px-5">
        <p className="text-xs text-[var(--as-muted-fg)]">
          {t('persona_editor.tool_policy_hint')}
        </p>

        {loading && (
          <div className="space-y-2" role="status" aria-busy="true">
            <Skeleton className="h-10 w-full" />
            <Skeleton className="h-10 w-full" />
            <span className="sr-only">{t('common.loading')}</span>
          </div>
        )}

        {!loading && error && (
          <p
            className="text-sm text-[var(--as-danger)]"
            role="alert"
          >
            {error}
          </p>
        )}
        {!loading && error && (
          <Button type="button" size="sm" variant="outline" onClick={() => load()}>
            {t('persona_editor.retry')}
          </Button>
        )}

        {!loading && !error && (
          <>
            <Combobox
              id="persona-tool-policy-mode"
              label={t('persona_editor.tool_policy_mode')}
              options={[
                { value: 'open', label: t('persona_editor.tool_policy_open') },
                { value: 'closed', label: t('persona_editor.tool_policy_closed') },
              ]}
              value={mode}
              onChange={(value) => {
                setSaved(false);
                setMode(value === 'closed' ? 'closed' : 'open');
              }}
            />

            <ul className="space-y-2" aria-label={t('persona_editor.tool_policy_title')}>
              {tools.map((tool) => {
                const row = rows[tool.tool_key] ?? { decision: 'inherit', locked: false };
                return (
                  <li
                    key={tool.tool_key}
                    className="flex flex-col gap-2 rounded-[var(--as-radius)] border border-[var(--as-border)] px-3 py-2 sm:flex-row sm:items-center"
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-xs text-[var(--as-fg)]" dir="ltr">
                          {tool.tool_key}
                        </span>
                        {!tool.available && (
                          <Badge variant="warning">
                            {t('persona_editor.tools_unavailable')}
                          </Badge>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-3">
                      <div className="w-40">
                        <Combobox
                          id={`policy-${tool.tool_key}`}
                          hideLabel
                          label={`${t('persona_editor.tool_policy_decision')} — ${tool.tool_key}`}
                          options={decisionOptions}
                          value={row.decision}
                          onChange={(value) =>
                            update(tool.tool_key, {
                              decision: value as Decision,
                            })
                          }
                        />
                      </div>
                      <label className="flex min-h-11 cursor-pointer items-center gap-2 text-xs text-[var(--as-muted-fg)] max-sm:min-h-11">
                        <Input
                          type="checkbox"
                          className="size-4"
                          checked={row.locked}
                          disabled={row.decision === 'inherit'}
                          aria-label={`${t('persona_editor.tool_policy_locked')} — ${tool.tool_key}`}
                          onChange={(event) =>
                            update(tool.tool_key, { locked: event.target.checked })
                          }
                        />
                        {t('persona_editor.tool_policy_locked')}
                      </label>
                    </div>
                  </li>
                );
              })}
            </ul>

            <div className="flex flex-wrap items-center gap-3">
              <Button
                type="button"
                size="sm"
                onClick={() => void save()}
                loading={saving}
                disabled={saving}
                className="max-sm:min-h-11"
              >
                {saving ? t('common.saving') : t('persona_editor.tool_policy_save')}
              </Button>
              {saved && (
                <span className="text-sm text-[var(--as-success)]" role="status">
                  {t('persona_editor.tool_policy_saved')}
                </span>
              )}
              <span className="text-xs text-[var(--as-muted-fg)]">
                {t('persona_editor.tool_policy_count', {
                  count: available.length,
                  total: tools.length,
                })}
              </span>
            </div>
            {policy && policy.rules.length > 0 && (
              <p className="text-xs text-[var(--as-muted-fg)]">
                {t('persona_editor.tool_policy_current', { count: policy.rules.length })}
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}
