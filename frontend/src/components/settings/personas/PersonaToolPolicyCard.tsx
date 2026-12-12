import { useEffect, useMemo, useState } from 'react';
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

  useEffect(() => {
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

  return (
    <details className="mt-6 rounded-xl border border-slate-200 dark:border-dark-border bg-white dark:bg-dark-surface">
      <summary className="flex cursor-pointer items-center gap-2 px-5 py-4 text-sm font-semibold text-slate-900 dark:text-dark-text">
        <ShieldCheck className="h-4 w-4" aria-hidden />
        {t('persona_editor.tool_policy_title')}
      </summary>
      <div className="space-y-4 border-t border-slate-100 px-5 py-4 dark:border-dark-border">
        <p className="text-xs text-slate-500 dark:text-dark-muted">
          {t('persona_editor.tool_policy_hint')}
        </p>

        {loading && (
          <p className="text-sm text-slate-500" role="status" aria-busy="true">
            {t('common.loading')}
          </p>
        )}

        {error && (
          <p className="text-sm text-red-600 dark:text-red-400" role="alert">
            {error}
          </p>
        )}

        {!loading && !error && (
          <>
            <label className="block text-sm font-medium text-slate-700 dark:text-dark-muted">
              {t('persona_editor.tool_policy_mode')}
              <select
                className="mt-1 block w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                value={mode}
                onChange={(event) => {
                  setSaved(false);
                  setMode(event.target.value === 'closed' ? 'closed' : 'open');
                }}
              >
                <option value="open">{t('persona_editor.tool_policy_open')}</option>
                <option value="closed">{t('persona_editor.tool_policy_closed')}</option>
              </select>
            </label>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-100 text-xs uppercase tracking-wide text-slate-500 dark:border-dark-border">
                    <th scope="col" className="py-2 pr-3 font-medium">
                      {t('persona_editor.column_name')}
                    </th>
                    <th scope="col" className="py-2 pr-3 font-medium">
                      {t('persona_editor.tool_policy_decision')}
                    </th>
                    <th scope="col" className="py-2 font-medium">
                      {t('persona_editor.tool_policy_locked')}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {tools.map((tool) => {
                    const row = rows[tool.tool_key] ?? { decision: 'inherit', locked: false };
                    return (
                      <tr key={tool.tool_key} className="border-b border-slate-50 dark:border-dark-border/50">
                        <td className="py-2 pr-3">
                          <span className="font-mono text-xs">{tool.tool_key}</span>
                          {!tool.available && (
                            <span className="ml-2 text-xs text-amber-700 dark:text-amber-400">
                              {t('persona_editor.tools_unavailable')}
                            </span>
                          )}
                        </td>
                        <td className="py-2 pr-3">
                          <label className="sr-only" htmlFor={`policy-${tool.tool_key}`}>
                            {t('persona_editor.tool_policy_decision')} — {tool.tool_key}
                          </label>
                          <select
                            id={`policy-${tool.tool_key}`}
                            className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs dark:border-dark-border dark:bg-dark-border dark:text-dark-text"
                            value={row.decision}
                            onChange={(event) =>
                              update(tool.tool_key, {
                                decision: event.target.value as Decision,
                              })
                            }
                          >
                            {DECISIONS.map((decision) => (
                              <option key={decision} value={decision}>
                                {decision === 'inherit'
                                  ? t('persona_editor.tool_policy_inherit')
                                  : decision === 'allow'
                                    ? t('persona_editor.tool_policy_allow')
                                    : t('persona_editor.tool_policy_deny')}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td className="py-2">
                          <input
                            type="checkbox"
                            className="h-4 w-4"
                            checked={row.locked}
                            disabled={row.decision === 'inherit'}
                            aria-label={`${t('persona_editor.tool_policy_locked')} — ${tool.tool_key}`}
                            onChange={(event) =>
                              update(tool.tool_key, { locked: event.target.checked })
                            }
                          />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={() => void save()}
                disabled={saving}
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {saving ? t('common.saving') : t('persona_editor.tool_policy_save')}
              </button>
              {saved && (
                <span className="text-sm text-emerald-700 dark:text-emerald-400" role="status">
                  {t('persona_editor.tool_policy_saved')}
                </span>
              )}
              <span className="text-xs text-slate-400">
                {t('persona_editor.tool_policy_count', {
                  count: available.length,
                  total: tools.length,
                })}
              </span>
            </div>
            {policy && policy.rules.length > 0 && (
              <p className="text-xs text-slate-400">
                {t('persona_editor.tool_policy_current', { count: policy.rules.length })}
              </p>
            )}
          </>
        )}
      </div>
    </details>
  );
}
