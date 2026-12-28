import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { UNAUTHENTICATED_EVENT } from '../../api/axios';
import { invalidateBootGeneration, useAuthStore } from '../../store/slices/authSlice';
import { useAccessStore } from '../../store/slices/accessSlice';

import Login from '../../pages/Auth/Login';

/**
 * Bounds the whole boot flow (`/auth/validate` + `/me/access`) so a hung
 * transport surfaces the localized error/retry state instead of an infinite
 * checking splash. Exported as a fake-timer seam for tests.
 */
export const BOOT_TIMEOUT_MS = 15_000;

type BootStatus = 'checking' | 'authenticated' | 'anonymous' | 'error';

async function bootGate(): Promise<Exclude<BootStatus, 'checking'>> {
  try {
    await useAuthStore.getState().initialize();
  } catch {
    return 'error';
  }
  const auth = useAuthStore.getState();
  if (!auth.isAuthenticated) return 'anonymous';
  const access = useAccessStore.getState();
  if (!access.isHydrated || access.hasError) return 'error';
  return 'authenticated';
}

/**
 * Four-state boot controller (`checking → authenticated | anonymous |
 * error`). A dead/401 cookie session keeps the existing Login path; a hung or
 * failed session/access hydrate is withheld behind a generic localized error
 * screen with Retry and Sign out (never rendered as Login or as the app).
 */
export function SessionGate({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const logout = useAuthStore((state) => state.logout);
  const [epoch, setEpoch] = useState(0);
  const [status, setStatus] = useState<BootStatus>('checking');
  const runToken = useRef(0);
  const headingRef = useRef<HTMLHeadingElement>(null);

  const recheck = useCallback(() => {
    invalidateBootGeneration();
    useAccessStore.getState().clear();
    setEpoch((value) => value + 1);
  }, []);

  const retry = useCallback(() => {
    setStatus('checking');
    recheck();
  }, [recheck]);

  useEffect(() => {
    window.addEventListener(UNAUTHENTICATED_EVENT, recheck);
    return () => window.removeEventListener(UNAUTHENTICATED_EVENT, recheck);
  }, [recheck]);

  useEffect(() => {
    const token = ++runToken.current;
    let finished = false;
    setStatus('checking');
    useAccessStore.getState().clear();
    const timer = setTimeout(() => {
      if (finished || token !== runToken.current) return;
      finished = true;
      invalidateBootGeneration();
      useAccessStore.getState().abortHydrate();
      setStatus('error');
    }, BOOT_TIMEOUT_MS);
    void bootGate().then((outcome) => {
      if (finished || token !== runToken.current) return;
      finished = true;
      clearTimeout(timer);
      setStatus(outcome);
    });
    return () => {
      finished = true;
      clearTimeout(timer);
      if (runToken.current === token) runToken.current += 1;
    };
  }, [epoch]);

  useEffect(() => {
    if (status === 'error') {
      headingRef.current?.focus();
    }
  }, [status]);

  if (status === 'checking') {
    return (
      <div
        data-as="auth-gate"
        role="status"
        aria-busy="true"
        className="flex items-center justify-center min-h-screen bg-gray-50 dark:bg-dark-bg"
      >
        <div
          className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600 motion-reduce:animate-none"
          aria-label={t('auth.checking', 'Checking session…')}
        />
      </div>
    );
  }

  if (status === 'error') {
    return (
      <div
        data-as="auth-gate"
        className="flex items-center justify-center min-h-screen bg-gray-50 dark:bg-dark-bg px-4"
      >
        <div
          role="alert"
          className="w-full max-w-md rounded-xl border border-gray-200 bg-white p-6 shadow-sm dark:border-dark-border dark:bg-dark-surface"
        >
          <h1
            ref={headingRef}
            tabIndex={-1}
            className="text-lg font-semibold text-gray-900 outline-none dark:text-dark-text"
          >
            {t('auth.boot_error_title')}
          </h1>
          <p className="mt-2 text-sm text-gray-600 dark:text-dark-muted">
            {t('auth.boot_error_body')}
          </p>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={retry}
              className="inline-flex min-h-9 items-center justify-center rounded-lg bg-blue-600 px-3 py-2 text-sm font-semibold text-white transition-colors hover:bg-blue-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-600 motion-reduce:transition-none"
            >
              {t('common.retry')}
            </button>
            <button
              type="button"
              onClick={() => { void logout(); }}
              className="inline-flex min-h-9 items-center justify-center rounded-lg border border-gray-300 px-3 py-2 text-sm font-semibold text-gray-700 transition-colors hover:bg-gray-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gray-500 dark:border-dark-border dark:text-dark-text dark:hover:bg-dark-bg motion-reduce:transition-none"
            >
              {t('common.logout')}
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (status === 'anonymous') {
    return (
      <div data-as="auth-gate">
        <Login onSignedIn={recheck} />
      </div>
    );
  }

  return <div data-as="auth-gate">{children}</div>;
}
