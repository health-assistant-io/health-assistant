import React, { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import { AuthShell } from '@neuronection/assistant-ui/auth-shell';
import { HealthMark } from '@neuronection/assistant-ui';
import { useAuthStore } from '../../store/slices/authSlice';
import { useSettingsStore } from '../../store/slices/settingsSlice';
import { uiLocaleOptions } from '../../lib/uiLanguages';
import api from '../../api/axios';
import AppVersion from '../../components/ui/AppVersion';
import { useTranslation } from 'react-i18next';
import packageJson from '../../../package.json';

type SetupTokenMode = 'log' | 'env' | 'time' | 'disabled';

interface SetupStatus {
  initialized: boolean;
  setup_token_required: boolean;
  token_mode: SetupTokenMode;
  setup_url_hint?: string | null;
}

/**
 * Turn an API error `detail` into a renderable string.
 *
 * FastAPI's own validation errors (422) return `detail` as an array of
 * `{type, loc, msg, input, ctx}` objects — rendering that directly crashes
 * React ("Objects are not valid as a React child"). Our own HTTPException
 * raises return `detail` as a plain string. Handle both.
 */
function normalizeDetail(detail: unknown, t: (key: string) => string): string {
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((e: any) => {
        const msg = e?.msg || t('auth.setup_invalid_value');
        const field =
          Array.isArray(e?.loc) && e.loc.length > 1
            ? e.loc[e.loc.length - 1]
            : null;
        return field ? `${field}: ${msg}` : msg;
      })
      .join('; ');
  }
  return t('auth.setup_failed_generic');
}

/**
 * Props for embedding inside the login node (plan 16 closeout): the gate
 * has no anonymous routes, so the first-run wizard renders inside the
 * `Login` node. `embedded` skips the mount-time bounce to /login (the
 * caller just probed setup-status); `onSignedIn` fires after /auth/setup
 * mints the admin session; `onAlreadyInitialized` flips the login node
 * back to its form when the instance turned out initialized under us.
 */
interface SetupProps {
  onSignedIn?: () => void;
  onAlreadyInitialized?: () => void;
  embedded?: boolean;
}

function Setup({ onSignedIn, onAlreadyInitialized, embedded = false }: SetupProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { login } = useAuthStore();
  const theme = useSettingsStore(state => state.theme);
  const language = useSettingsStore(state => state.language);
  const setLanguage = useSettingsStore(state => state.setLanguage);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [tenantName, setTenantName] = useState('');
  const [setupToken, setSetupToken] = useState('');
  const [tokenRequired, setTokenRequired] = useState(false);
  const [tokenMode, setTokenMode] = useState<SetupTokenMode>('log');
  const [loading, setLoading] = useState(false);
  const [checking, setChecking] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // If the system is already initialized, there's nothing to set up —
  // bounce to login. This also guards against someone bookmarking /setup.
  // The status response carries token_mode (setup_url_hint is always null —
  // always null since audit 2026-08 C-1; launchers compose the ?token= URL
  // themselves, which the effect below pre-fills from).
  useEffect(() => {
    // Pre-fill the token from ?token=... — the launcher URL in env mode
    // carries the bootstrap token so the user clicks once and is done.
    const params = new URLSearchParams(window.location.search);
    const urlToken = params.get('token');
    if (urlToken) {
      setSetupToken(urlToken);
    }

    const checkStatus = async () => {
      try {
        const res = await api.get('/auth/setup-status');
        const status = res.data as SetupStatus;
        if (status.initialized) {
          // Embedded in the login node: the caller decides (it flips back
          // to the login form). Standalone (a /setup bookmark): bounce.
          if (embedded) {
            onAlreadyInitialized?.();
          } else {
            navigate('/login', { replace: true });
          }
          return;
        }
        setTokenRequired(!!status.setup_token_required);
        if (status.token_mode) {
          setTokenMode(status.token_mode);
        }
      } catch {
        // If the status endpoint is unreachable, let the user try anyway —
        // the backend will return a precise error on submit.
      }
      setChecking(false);
    };
    checkStatus();
  }, [navigate, embedded, onAlreadyInitialized]);

  const passwordsMatch = password === confirmPassword;
  const passwordLongEnough = password.length >= 8;
  const canSubmit =
    !!email && passwordLongEnough && passwordsMatch && !!tenantName && (!tokenRequired || !!setupToken);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!passwordsMatch) {
      setError(t('auth.setup_passwords_mismatch'));
      return;
    }
    if (!passwordLongEnough) {
      setError(t('auth.setup_password_too_short'));
      return;
    }
    setLoading(true);
    setError(null);

    try {
      const response = await api.post('/auth/setup', {
        email,
        password,
        tenant_name: tenantName,
        setup_token: tokenRequired ? setupToken : undefined,
      });

      if (response.status < 400) {
        // §10: setup set the cookie triple; body tokens ignored (§9 clients
        // only). Continue straight into the guided setup wizard so the new
        // SYSTEM_ADMIN sees the catalog step and remaining onboarding steps.
        login();
        navigate('/setup/wizard', { replace: true });
        onSignedIn?.();
      } else {
        setError(t('auth.setup_no_session'));
      }
    } catch (err) {
      const errorObj = err as Record<string, any>;
      const detail = errorObj?.response?.data?.detail;
      if (errorObj?.response?.status === 410) {
        // Already initialized — embedded: flip back to the login form;
        // standalone: send to login.
        if (embedded) {
          onAlreadyInitialized?.();
        } else {
          navigate('/login', { replace: true });
        }
        return;
      }
      setError(normalizeDetail(detail, t));
    } finally {
      setLoading(false);
    }
  };

  if (checking) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-gray-50 dark:bg-dark-bg">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600"></div>
      </div>
    );
  }

  return (
    <AuthShell
      logo={<HealthMark size={28} theme={theme === 'dark' ? 'dark' : 'light'} />}
      appName="Health Assistant"
      tagline={t('auth.setup_welcome')}
      homeHref="https://health-assistant.io"
      homeLabel={t('auth.mainSite')}
      language={language}
      onLanguageChange={setLanguage}
      languages={uiLocaleOptions.map((option) => ({
        id: option.value,
        label: option.label,
        description: option.description,
        ariaLabel: option.ariaLabel,
      }))}
      version={packageJson.version}
      footerNote={t('auth.footerNote')}
      copyright="© 2026 Neuronection"
    >
      <div className="w-full bg-white dark:bg-dark-surface rounded-lg shadow-md p-8">
        <div className="text-center mb-8">
          <img src="/icon.png" className="w-16 h-16 mx-auto mb-4" alt={t('auth.setup_logo_alt')} />
          <h1 className="text-3xl font-bold text-blue-600">Health Assistant</h1>
          <p className="text-gray-600 dark:text-dark-muted mt-2">
            {t('auth.setup_welcome')}
          </p>
        </div>

        <div className="mb-6 p-4 bg-blue-50 dark:bg-blue-900/20 border border-blue-200 dark:border-blue-800/50 rounded-lg text-blue-700 dark:text-blue-300 text-sm">
          {t('auth.setup_fresh_before')}
          <strong>{t('auth.setup_fresh_role')}</strong>{t('auth.setup_fresh_after')}
        </div>

        {error && (
          <div className="mb-6 p-4 bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800/50 rounded-lg flex items-start gap-3 text-red-700 dark:text-red-400 text-sm animate-in fade-in slide-in-from-top-2 duration-200">
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-5 h-5 shrink-0 mt-0.5">
              <path fillRule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zM8.28 7.22a.75.75 0 00-1.06 1.06L8.94 10l-1.72 1.72a.75.75 0 101.06 1.06L10 11.06l1.72 1.72a.75.75 0 101.06-1.06L11.06 10l1.72-1.72a.75.75 0 00-1.06-1.06L10 8.94 8.28 7.22z" clipRule="evenodd" />
            </svg>
            <div>{error}</div>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-5">
          <div>
            <label htmlFor="tenant_name" className="block text-sm font-medium text-gray-700 dark:text-dark-muted mb-2">
              {t('auth.setup_org_label')}
            </label>
            <input
              id="tenant_name"
              type="text"
              required
              value={tenantName}
              onChange={(e) => { setTenantName(e.target.value); setError(null); }}
              className="w-full px-4 py-2 border border-gray-300 dark:border-dark-border rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-transparent dark:bg-dark-border dark:text-dark-text"
              placeholder={t('auth.setup_org_placeholder')}
            />
          </div>

          <div>
            <label htmlFor="email" className="block text-sm font-medium text-gray-700 dark:text-dark-muted mb-2">
              {t('auth.setup_email_label')}
            </label>
            <input
              id="email"
              type="email"
              required
              value={email}
              onChange={(e) => { setEmail(e.target.value); setError(null); }}
              className="w-full px-4 py-2 border border-gray-300 dark:border-dark-border rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-transparent dark:bg-dark-border dark:text-dark-text"
              placeholder="you@example.com"
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-sm font-medium text-gray-700 dark:text-dark-muted mb-2">
              {t('auth.password_label')}
            </label>
            <input
              id="password"
              type="password"
              required
              value={password}
              onChange={(e) => { setPassword(e.target.value); setError(null); }}
              className="w-full px-4 py-2 border border-gray-300 dark:border-dark-border rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-transparent dark:bg-dark-border dark:text-dark-text"
              placeholder={t('auth.setup_password_placeholder')}
            />
          </div>

          <div>
            <label htmlFor="confirm_password" className="block text-sm font-medium text-gray-700 dark:text-dark-muted mb-2">
              {t('auth.setup_confirm_label')}
            </label>
            <input
              id="confirm_password"
              type="password"
              required
              value={confirmPassword}
              onChange={(e) => { setConfirmPassword(e.target.value); setError(null); }}
              className={`w-full px-4 py-2 border rounded-lg focus:ring-2 focus:border-transparent dark:bg-dark-border dark:text-dark-text ${
                confirmPassword && !passwordsMatch
                  ? 'border-red-400 focus:ring-red-500'
                  : 'border-gray-300 dark:border-dark-border focus:ring-blue-500'
              }`}
              placeholder="••••••••"
            />
            {confirmPassword && !passwordsMatch && (
              <p className="mt-1 text-xs text-red-700 dark:text-red-400">{t('auth.setup_passwords_mismatch')}</p>
            )}
          </div>

          {tokenRequired && (
            <div>
              <label htmlFor="setup_token" className="block text-sm font-medium text-gray-700 dark:text-dark-muted mb-2">
                {t('auth.setup_token_label')}
              </label>
              <input
                id="setup_token"
                type="text"
                required
                value={setupToken}
                onChange={(e) => { setSetupToken(e.target.value); setError(null); }}
                className="w-full px-4 py-2 border border-gray-300 dark:border-dark-border rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-transparent dark:bg-dark-border dark:text-dark-text font-mono"
                placeholder="xxxx-xxxx"
              />
              <p className="mt-1 text-xs text-muted-fg dark:text-dark-muted">
                {tokenMode === 'env' && (
                  <>
                    {t('auth.setup_token_env_before')}<code>?token=…</code>{t('auth.setup_token_env_after')}
                  </>
                )}
                {tokenMode === 'time' && (
                  <>
                    {t('auth.setup_token_time_before')}
                    <code className="text-xs">docker compose -f docker/docker-compose.standalone.yml logs backend | grep -i -A 1 "setup token"</code>
                  </>
                )}
                {tokenMode === 'log' && (
                  <>
                    {t('auth.setup_token_log_before')}
                    <code className="text-xs">docker compose -f docker/docker-compose.standalone.yml logs backend | grep -i -A 1 "setup token"</code>
                  </>
                )}
                {tokenMode === 'disabled' && (
                  <>
                    {t('auth.setup_token_disabled_before')}
                    <code className="text-xs"> SETUP_TOKEN_MODE</code>{t('auth.setup_token_disabled_after')}
                  </>
                )}
              </p>
            </div>
          )}

          <button
            type="submit"
            disabled={loading || !canSubmit}
            className="w-full px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 focus:ring-2 focus:ring-blue-500 focus:ring-offset-2 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            {loading ? t('auth.setup_creating') : t('auth.setup_submit')}
          </button>

          <div className="text-center border-t border-gray-100 dark:border-white/5 pt-4">
            <AppVersion />
          </div>
        </form>
      </div>
    </AuthShell>
  );
}

export default Setup;
