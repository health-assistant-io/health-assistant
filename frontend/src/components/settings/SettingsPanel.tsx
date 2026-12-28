import React, { useEffect, useMemo, useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { RotateCcw, Monitor, Bell, Loader2, Info, AlertCircle } from 'lucide-react';
import { toast } from 'react-toastify';
import {
  settingsService,
  SettingDefinition,
  SettingCategory,
  SettingLevel,
} from '../../services/settingsService';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import i18n from '../../i18n';
import { languageOptionLabel } from '../../lib/languageOptionLabel';
import { PageHeader } from '../ui/PageHeader';
import { LoadingState } from '../ui/LoadingState';

interface SettingsPanelProps {
  level: SettingLevel;
  title: string;
  subtitle?: string;
  icon?: React.ReactNode;
  /**
   * Render only these setting keys. Applied *after* `isRelevant()`, so a key
   * that the current level may not see is never revealed by this filter.
   * An empty array means "no restriction".
   */
  onlyKeys?: string[];
  /**
   * Drop these setting keys. Applied *after* `isRelevant()`, so storage and
   * `allowed_levels` still decide visibility first. Use this to keep a
   * category's remaining keys while moving a subset to another page.
   */
  excludeKeys?: string[];
}

const LEVEL_LABEL_KEY: Record<SettingLevel, string> = {
  system: 'settings.level_system',
  tenant: 'settings.level_tenant',
  user: 'settings.level_user',
};

const SCOPE_BANNER: Record<SettingLevel, { key: string; fallback: string }> = {
  system: {
    key: 'settings.scope_banner.system',
    fallback: 'System Settings — instance-wide configuration',
  },
  tenant: {
    key: 'settings.scope_banner.tenant',
    fallback: 'Tenant Settings — defaults for everyone in this tenant',
  },
  user: {
    key: 'settings.scope_banner.user',
    fallback: 'My Settings — your personal preferences',
  },
};

/**
 * Categories whose USER-facing editing surface is a dedicated page. The
 * tiered definitions stay the storage/registry contract (admins still set the
 * inherited defaults here); rendering them again at user level would be a
 * second surface over the same preference.
 */
const USER_SURFACE_OWNED_CATEGORIES: Record<
  string,
  { labelKey: string; linkKey: string; to: string }
> = {
  notifications: {
    labelKey: 'settings.notifications_surface_moved',
    linkKey: 'settings.notifications_surface_link',
    to: '/notifications/settings',
  },
};

/**
 * The server's effective payload carries `en` with source `default` when the
 * user has no saved language. The app runs the detector's resolved language
 * in that case, so show that language instead of the unused default.
 */
function effectiveWithUiLanguage(effRes: {
  settings?: Record<string, any>;
  sources?: Record<string, string>;
}): Record<string, any> {
  const settings = { ...(effRes.settings || {}) };
  if (effRes.sources?.['localization.language'] === 'default') {
    settings['localization.language'] = 'en';
  }
  return settings;
}

export const SettingsPanel: React.FC<SettingsPanelProps> = ({
  level,
  title,
  subtitle,
  icon,
  onlyKeys,
  excludeKeys,
}) => {
  const { t } = useTranslation();
  const theme = useSettingsStore(state => state.theme);
  const setTheme = useSettingsStore(state => state.setTheme);
  const applyEffectivePatch = useSettingsStore(state => state.applyEffectivePatch);
  const resetLanguage = useSettingsStore(state => state.resetLanguage);

  const [definitions, setDefinitions] = useState<SettingDefinition[]>([]);
  const [categories, setCategories] = useState<SettingCategory[]>([]);
  const [overrides, setOverrides] = useState<Record<string, any>>({});
  const [effective, setEffective] = useState<Record<string, any>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    Promise.all([
      settingsService.getDefinitions(),
      settingsService.getOverrides(level),
      settingsService.getEffective(),
    ])
      .then(([defsRes, overridesRes, effRes]) => {
        if (cancelled) return;
        setDefinitions(defsRes.definitions || []);
        setCategories(defsRes.categories || []);
        setOverrides(overridesRes.settings || {});
        setEffective(effectiveWithUiLanguage(effRes));
      })
      .catch((e: any) => {
        if (cancelled) return;
        setDefinitions([]);
        setCategories([]);
        setOverrides({});
        setEffective({});
        setError(e?.message || t('settings.load_failed', 'Failed to load settings. Make sure the server is running.'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [level, t]);

  const sortedCategories = useMemo(
    () =>
      [...categories]
        .sort((a, b) => a.order - b.order)
        .filter((c) => level !== 'user' || !(c.key in USER_SURFACE_OWNED_CATEGORIES)),
    [categories, level]
  );

  const defsByCategory = useMemo(() => {
    const map: Record<string, SettingDefinition[]> = {};
    [...definitions]
      .sort((a, b) => a.order - b.order)
      .forEach((d) => {
        if (!map[d.category]) map[d.category] = [];
        map[d.category].push(d);
      });
    return map;
  }, [definitions]);

  const isRelevant = (d: SettingDefinition): boolean => {
    // Device settings are only meaningful at the user (personal) level.
    if (d.storage === 'device') return level === 'user';
    return d.allowed_levels.includes(level);
  };

  // Page-scoped subset for the user General/Appearance split. Runs after
  // `isRelevant()`, so a system-only or device-only definition is filtered by
  // its own storage/allowed_levels before the page filter can see it.
  const matchesKeyFilter = (d: SettingDefinition): boolean => {
    if (onlyKeys && onlyKeys.length > 0 && !onlyKeys.includes(d.key)) return false;
    if (excludeKeys && excludeKeys.length > 0 && excludeKeys.includes(d.key)) return false;
    return true;
  };

  const resolveDisplayValue = (d: SettingDefinition): { value: any; overridden: boolean } => {
    if (d.storage === 'device') {
      const deviceValues: Record<string, unknown> = { 'appearance.theme': theme };
      return { value: deviceValues[d.key], overridden: true };
    }
    const overridden = Object.prototype.hasOwnProperty.call(overrides, d.key);
    if (overridden) return { value: overrides[d.key], overridden: true };
    // Inherited: show the effective resolved value (or default) as context.
    const inherited = d.key in effective ? effective[d.key] : d.default;
    return { value: inherited, overridden: false };
  };

  const writeTiered = async (d: SettingDefinition, value: any, reset = false) => {
    const key = d.key;
    setBusyKey(key);
    const prev = overrides[key];
    // Optimistic panel-state update (what is explicitly set at THIS level)
    setOverrides((cur) => {
      const next = { ...cur };
      if (reset) delete next[key];
      else next[key] = value;
      return next;
    });
    try {
      if (reset) {
        await settingsService.resetOverride(level, key);
      } else {
        await settingsService.updateOverride(level, key, value);
      }
      // For user-level edits, sync the live effective cache so dependent UI
      // (biomarker cards, reference-range toggles, i18n) updates immediately.
      if (level === 'user') {
        if (reset && key === 'localization.language') {
          // Reset returns to the browser-detected language. Clearing the
          // explicit marker and re-running detection is what makes the H14
          // notice eligible again.
          const resolved = await resetLanguage();
          setEffective((cur) => ({ ...cur, [key]: resolved }));
        } else {
          const synced = reset ? (key in effective ? effective[key] : d.default) : value;
          setEffective((cur) => ({ ...cur, [key]: synced }));
          applyEffectivePatch(key, synced);
        }
      }
    } catch (e: any) {
      setOverrides((cur) => ({ ...cur, [key]: prev }));
      toast.error(e?.message || t('common.error'));
    } finally {
      setBusyKey(null);
    }
  };

  const writeDevice = async (d: SettingDefinition, value: any) => {
    if (d.key === 'appearance.theme') setTheme(value);
  };

  const handleChange = (d: SettingDefinition, value: any, reset = false) => {
    if (d.storage === 'device') {
      writeDevice(d, value);
    } else {
      writeTiered(d, value, reset);
    }
  };

  const scopeBanner = SCOPE_BANNER[level];
  const scopeBannerNode = (
    <div
      data-testid="settings-scope-banner"
      role="note"
      className="flex min-w-0 items-center gap-2 rounded-xl border border-[var(--as-border)] bg-[var(--as-surface)] px-3 py-2 text-xs font-semibold text-muted-fg dark:text-dark-muted"
    >
      <span className="min-w-0 break-words">{t(scopeBanner.key, scopeBanner.fallback)}</span>
    </div>
  );

  if (loading && definitions.length === 0) {
    return (
      <div className="space-y-6">
        {scopeBannerNode}
        <PageHeader title={title} subtitle={subtitle} icon={icon} />
        <LoadingState variant="section" />
      </div>
    );
  }

  if (error && definitions.length === 0) {
    return (
      <div className="space-y-6">
        {scopeBannerNode}
        <PageHeader title={title} subtitle={subtitle} icon={icon} />
        <div className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-red-100 dark:border-red-900/30 p-8 flex items-start gap-3">
          <AlertCircle className="w-5 h-5 text-red-700 dark:text-red-400 shrink-0 mt-0.5" />
          <div>
            <p className="text-sm font-bold text-gray-900 dark:text-dark-text">
              {t('settings.load_failed', 'Failed to load settings')}
            </p>
            <p className="text-xs text-muted-fg dark:text-dark-muted mt-1">{error}</p>
            <button
              onClick={() => {
                setError(null);
                setLoading(true);
                settingsService.getDefinitions().then(async (defsRes) => {
                  setDefinitions(defsRes.definitions || []);
                  setCategories(defsRes.categories || []);
                  const [overridesRes, effRes] = await Promise.all([
                    settingsService.getOverrides(level),
                    settingsService.getEffective(),
                  ]);
                  setOverrides(overridesRes.settings || {});
                  setEffective(effectiveWithUiLanguage(effRes));
                }).catch((e: any) => setError(e?.message || 'Error')).finally(() => setLoading(false));
              }}
              className="mt-3 px-3 py-1.5 text-xs font-bold rounded-lg bg-blue-600 text-white hover:bg-blue-700 transition-colors"
            >
              {t('common.retry', 'Retry')}
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {scopeBannerNode}
      <PageHeader title={title} subtitle={subtitle} icon={icon} />

      {level === 'user' &&
        Object.values(USER_SURFACE_OWNED_CATEGORIES).map((owned) => (
          <div
            key={owned.to}
            className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-blue-50 dark:bg-blue-900/20 border border-blue-100 dark:border-blue-900/30 text-xs text-blue-700 dark:text-blue-300"
          >
            <Bell className="w-3.5 h-3.5 shrink-0" />
            <span>
              {t(owned.labelKey, 'Notification preferences live in the Notification Center.')}{' '}
              <Link to={owned.to} className="font-bold underline">
                {t(owned.linkKey, 'Open notification settings')}
              </Link>
            </span>
          </div>
        ))}

      {sortedCategories.map((cat) => {
        const defs = (defsByCategory[cat.key] || [])
          .filter(isRelevant)
          .filter(matchesKeyFilter);
        if (defs.length === 0) return null;
        return (
          <div
            key={cat.key}
            className="bg-white dark:bg-dark-surface rounded-2xl shadow-xs border border-gray-100 dark:border-dark-border overflow-hidden"
          >
            <div className="px-6 py-4 border-b border-gray-100 dark:border-dark-border">
              <h2 className="text-base font-black text-gray-900 dark:text-dark-text">
                {t(cat.label_key, cat.label_key)}
              </h2>
              {cat.description_key && (
                <p className="text-xs text-muted-fg dark:text-dark-muted mt-0.5">
                  {t(cat.description_key, cat.description_key)}
                </p>
              )}
            </div>

            <div className="divide-y divide-gray-50 dark:divide-dark-border">
              {defs.map((d) => (
                <SettingRow
                  key={d.key}
                  definition={d}
                  level={level}
                  {...resolveDisplayValue(d)}
                  busy={busyKey === d.key}
                  onChange={(value, reset) => handleChange(d, value, reset)}
                  t={t}
                />
              ))}
            </div>
          </div>
        );
      })}

      <p className="text-xs text-muted-fg dark:text-dark-muted px-2 pb-4 flex items-center gap-1.5">
        <Info className="w-3.5 h-3.5" />
        {t('settings.inheritance_hint', 'Higher levels (System → Tenant → User) set defaults. Explicit values here override what is inherited.')}
      </p>
    </div>
  );
};

interface SettingRowProps {
  definition: SettingDefinition;
  level: SettingLevel;
  value: any;
  overridden: boolean;
  busy: boolean;
  onChange: (value: any, reset?: boolean) => void;
  t: any;
}

const SettingRow: React.FC<SettingRowProps> = ({
  definition: d,
  level,
  value,
  overridden,
  busy,
  onChange,
  t,
}) => {
  const isDevice = d.storage === 'device';
  const labelId = useId();
  const sourceLabel = isDevice
    ? t('settings.source_device', 'This device')
    : overridden
      ? t(LEVEL_LABEL_KEY[level])
      : t('settings.inherited', 'Inherited');

  return (
    <div className="px-6 py-4 flex items-start justify-between gap-4">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 flex-wrap">
          <span
            id={labelId}
            className="text-sm font-bold text-gray-900 dark:text-dark-text"
          >
            {t(d.label_key, d.label_key)}
          </span>
          <SourceBadge
            label={sourceLabel}
            overridden={overridden}
            isDevice={isDevice}
          />
        </div>
        <p className="text-xs text-muted-fg dark:text-dark-muted mt-0.5">
          {t(d.description_key, d.description_key)}
        </p>
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {busy && <Loader2 className="w-4 h-4 text-muted-fg animate-spin" aria-hidden="true" />}
        <SettingControl definition={d} value={value} onChange={onChange} labelId={labelId} />
        {!isDevice && overridden && (
          <button
            type="button"
            onClick={() => onChange(null, true)}
            title={t('settings.reset_to_inherited', 'Reset to inherited')}
            aria-label={t('settings.reset_to_inherited')}
            className="p-1.5 rounded-lg text-muted-fg hover:text-gray-600 dark:hover:text-dark-text hover:bg-gray-50 dark:hover:bg-dark-border transition-colors"
          >
            <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
        )}
      </div>
    </div>
  );
};

const SourceBadge: React.FC<{ label: string; overridden: boolean; isDevice: boolean }> = ({ label, overridden, isDevice }) => {
  const cls = isDevice
    ? 'bg-purple-50 text-purple-700 border-purple-100 dark:bg-purple-900/20 dark:text-purple-300 dark:border-purple-900/30'
    : overridden
      ? 'bg-blue-50 text-blue-700 border-blue-100 dark:bg-blue-900/20 dark:text-blue-300 dark:border-blue-900/30'
      : 'bg-gray-50 text-muted-fg border-gray-100 dark:bg-dark-bg dark:text-dark-muted dark:border-dark-border';
  return (
    <span className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md border text-[9px] font-black uppercase tracking-widest ${cls}`}>
      {isDevice && <Monitor className="w-2.5 h-2.5" />}
      {label}
    </span>
  );
};

interface SettingControlProps {
  definition: SettingDefinition;
  value: any;
  onChange: (value: any, reset?: boolean) => void;
  labelId: string;
}

const SettingControl: React.FC<SettingControlProps> = ({ definition: d, value, onChange, labelId }) => {
  const { t, i18n } = useTranslation();
  const uiLocale = i18n.resolvedLanguage ?? i18n.language;
  const base = 'px-3 py-1.5 rounded-lg border text-sm font-medium transition-colors';

  if (d.type === 'boolean') {
    const on = !!value;
    return (
      <button
        type="button"
        onClick={() => onChange(!on)}
        className={`w-12 h-7 rounded-full relative transition-colors shrink-0 ${on ? 'bg-blue-600' : 'bg-gray-300 dark:bg-dark-border'}`}
        role="switch"
        aria-checked={on}
        aria-labelledby={labelId}
      >
        <span className={`absolute top-1 w-5 h-5 bg-white rounded-full shadow-sm transition-all ${on ? 'left-6' : 'left-1'}`} />
      </button>
    );
  }

  if (d.type === 'integer' || d.type === 'float') {
    const step = d.type === 'integer' ? 1 : 0.1;
    return (
      <input
        type="number"
        step={step}
        min={d.min ?? undefined}
        max={d.max ?? undefined}
        value={value ?? ''}
        aria-labelledby={labelId}
        onChange={(e) => {
          const raw = e.target.value;
          onChange(raw === '' ? null : d.type === 'integer' ? parseInt(raw, 10) : parseFloat(raw));
        }}
        className={`${base} w-24 bg-white dark:bg-dark-bg border-gray-200 dark:border-dark-border text-gray-900 dark:text-dark-text`}
      />
    );
  }

  if (d.type === 'enum') {
    return (
      <select
        value={value ?? ''}
        aria-labelledby={labelId}
        onChange={(e) => onChange(e.target.value)}
        className={`${base} bg-white dark:bg-dark-bg border-gray-200 dark:border-dark-border text-gray-900 dark:text-dark-text min-w-[140px]`}
      >
        {(d.options || []).map((opt) => (
          <option key={opt.value} value={opt.value}>
            {opt.label_key
              ? t(opt.label_key)
              : (languageOptionLabel(opt.value, uiLocale) ?? opt.value)}
          </option>
        ))}
      </select>
    );
  }

  return (
    <input
      type="text"
      value={value ?? ''}
      aria-labelledby={labelId}
      onChange={(e) => onChange(e.target.value)}
      className={`${base} w-48 bg-white dark:bg-dark-bg border-gray-200 dark:border-dark-border text-gray-900 dark:text-dark-text`}
    />
  );
};

export default SettingsPanel;
