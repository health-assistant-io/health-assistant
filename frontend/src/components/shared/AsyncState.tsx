import React from 'react';
import { AlertCircle, Inbox, RefreshCw } from 'lucide-react';

export interface AsyncStateProps {
  state: 'loading' | 'empty' | 'error' | 'success';
  loadingLabel: string;
  emptyTitle: string;
  emptyDescription?: string;
  emptyAction?: React.ReactNode;
  errorMessage: string;
  onRetry?: () => void;
  retryLabel: string;
  rows?: number;
  className?: string;
  children?: React.ReactNode;
}

function SkeletonRows({ rows = 4 }: { rows?: number }) {
  return (
    <ul data-async-skeleton="true" className="w-full divide-y divide-gray-100 dark:divide-dark-border" aria-hidden="true">
      {Array.from({ length: rows }).map((_, i) => (
        <li key={i} data-skeleton-row="true" className="grid min-h-16 w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-4 px-4 py-3 sm:px-5">
          <div className="min-w-0 space-y-2">
            <div className="h-3 w-24 max-w-full rounded bg-gray-100 dark:bg-dark-border" />
            <div className="h-4 w-2/3 max-w-full rounded bg-gray-100 dark:bg-dark-border" />
            <div className="h-3 w-1/2 max-w-full rounded bg-gray-50 dark:bg-dark-bg" />
          </div>
          <div className="h-8 w-16 rounded-lg bg-gray-100 dark:bg-dark-border" />
        </li>
      ))}
    </ul>
  );
}

/**
 * Layout-stable async state surface: skeletons mirror final row geometry;
 * refresh keeps last-good content visible; error/empty render in place.
 */
export const AsyncState: React.FC<AsyncStateProps> = ({
  state,
  loadingLabel,
  emptyTitle,
  emptyDescription,
  emptyAction,
  errorMessage,
  onRetry,
  retryLabel,
  rows = 4,
  className = '',
  children,
}) => {
  if (state === 'success') return <>{children}</>;
  return (
    <div data-async-state={state} aria-busy={state === 'loading'} className={`w-full ${className}`}>
      {state === 'loading' && (
        <>
          <span role="status" className="sr-only">{loadingLabel}</span>
          <div className="w-full overflow-hidden rounded-2xl border border-gray-100 bg-white dark:border-dark-border dark:bg-dark-surface">
            <SkeletonRows rows={rows} />
          </div>
        </>
      )}
      {state === 'empty' && (
        <div className="flex min-h-52 w-full flex-col items-center justify-center rounded-2xl border border-dashed border-gray-200 bg-gray-50/50 px-6 py-10 text-center dark:border-dark-border dark:bg-dark-bg/30">
          <Inbox className="mb-3 h-8 w-8 text-muted-fg" aria-hidden="true" />
          <h3 className="text-sm font-bold text-gray-800 dark:text-dark-text">{emptyTitle}</h3>
          {emptyDescription && <p className="mt-1 max-w-md text-sm text-muted-fg dark:text-dark-muted">{emptyDescription}</p>}
          {emptyAction && <div className="mt-4">{emptyAction}</div>}
        </div>
      )}
      {state === 'error' && (
        <div role="alert" className="flex min-h-52 w-full flex-col items-center justify-center rounded-2xl border border-red-100 bg-red-50/40 px-6 py-10 text-center dark:border-red-900/40 dark:bg-red-900/10">
          <AlertCircle className="mb-3 h-8 w-8 text-red-700 dark:text-red-400" aria-hidden="true" />
          <h3 className="text-sm font-bold text-gray-900 dark:text-dark-text">{errorMessage}</h3>
          {onRetry && (
            <button
              type="button"
              onClick={onRetry}
              className="mt-4 inline-flex items-center gap-2 rounded-xl border border-gray-200 bg-white px-4 py-2 text-sm font-bold text-gray-700 hover:bg-gray-50 dark:border-dark-border dark:bg-dark-surface dark:text-dark-text"
            >
              <RefreshCw className="h-4 w-4" /> {retryLabel}
            </button>
          )}
        </div>
      )}
    </div>
  );
};

export default AsyncState;
