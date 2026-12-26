import React from 'react';
import { Activity } from 'lucide-react';
import { useTranslation } from 'react-i18next';

interface LoadingStateProps {
  message?: string;
  className?: string;
  variant?: 'fullscreen' | 'section' | 'inline' | 'mini';
  showText?: boolean;
}

/**
 * Reusable Loading State component for consistent UX across the application.
 * `section` renders a layout-stable content skeleton (no blank page flash)
 * while `inline`/`mini` keep compact spinners for local refreshes.
 */
export const LoadingState: React.FC<LoadingStateProps> = ({ 
  message = '',
  className = '',
  variant = 'section',
  showText = true
}) => {
  const { t } = useTranslation();
  const loadingLabel = message || t('common.loading', 'Loading...');

  if (variant === 'section') {
    return (
      <div
        data-loading-state="true"
        role="status"
        aria-busy="true"
        aria-label={loadingLabel}
        className={`w-full ${className}`}
      >
        <span className="sr-only">{loadingLabel}</span>
        <div
          aria-hidden="true"
          className="mx-auto w-full max-w-6xl space-y-4 px-1 py-3 motion-safe:animate-pulse"
        >
          <div className="space-y-2">
            <div className="h-6 w-44 max-w-[60%] rounded-lg bg-gray-100 dark:bg-dark-border/70" />
            <div className="h-3 w-64 max-w-[80%] rounded bg-gray-100/80 dark:bg-dark-border/50" />
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {[0, 1, 2].map((i) => (
              <div
                key={i}
                className="rounded-2xl border border-gray-100 bg-white p-4 dark:border-dark-border dark:bg-dark-surface"
              >
                <div className="flex items-center gap-3">
                  <div className="h-10 w-10 shrink-0 rounded-xl bg-gray-100 dark:bg-dark-border/70" />
                  <div className="min-w-0 flex-1 space-y-2">
                    <div className="h-3 w-2/3 rounded bg-gray-100 dark:bg-dark-border/70" />
                    <div className="h-2.5 w-1/2 rounded bg-gray-50 dark:bg-dark-border/40" />
                  </div>
                </div>
              </div>
            ))}
          </div>
          <div className="space-y-3 rounded-2xl border border-gray-100 bg-white p-4 dark:border-dark-border dark:bg-dark-surface">
            {[0, 1, 2].map((i) => (
              <div key={i} className="flex items-center gap-3">
                <div className="h-9 w-9 shrink-0 rounded-xl bg-gray-100 dark:bg-dark-border/70" />
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="h-3 w-2/5 rounded bg-gray-100 dark:bg-dark-border/70" />
                  <div className="h-2.5 w-3/5 rounded bg-gray-50 dark:bg-dark-border/40" />
                </div>
                <div className="h-7 w-16 shrink-0 rounded-lg bg-gray-50 dark:bg-dark-border/40" />
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  const isMini = variant === 'mini';
  const isInline = variant === 'inline';

  const containerClasses = {
    fullscreen: 'fixed inset-0 z-modal flex flex-col items-center justify-center bg-white/80 dark:bg-dark-bg/80 backdrop-blur-xs',
    section: '',
    inline: 'flex items-center space-x-2 py-2',
    mini: 'flex items-center justify-center p-4',
  }[variant];

  const iconSize = isMini || isInline ? 'w-5 h-5' : 'w-10 h-10';

  return (
    <div data-loading-state="true" role="status" aria-busy="true" aria-label={loadingLabel} className={`${containerClasses} ${className} animate-in fade-in duration-300`}>
      <div className="relative flex items-center justify-center">
        {/* Subtle Background Glow */}
        <div className={`absolute ${iconSize} bg-blue-500/10 rounded-full blur-xl animate-pulse`} />
        
        {/* Discrete Progress Ring */}
        <svg className={`${variant === 'fullscreen' ? 'w-14 h-14' : 'w-7 h-7'} absolute animate-spin-slow opacity-20`} viewBox="0 0 100 100">
          <circle 
            cx="50" cy="50" r="45" 
            fill="none" 
            stroke="currentColor" 
            strokeWidth="2" 
            className="text-blue-600 dark:text-blue-400"
            strokeDasharray="70 200"
            strokeLinecap="round"
          />
        </svg>

        {/* Pulsing Core Icon */}
        <Activity className={`${iconSize} text-blue-600/80 dark:text-blue-400/80 animate-pulse stroke-[1.5px] relative z-10`} />
      </div>
      
      {showText && message && !isMini && (
        <div className="flex flex-col items-center mt-4 space-y-1">
          <p className={`text-gray-500 dark:text-dark-muted font-medium tracking-wide text-center text-xs`}>
            {message}
          </p>
          {/* Discrete Dot Animation for status */}
          <div className="flex space-x-1">
            <div className="w-1 h-1 bg-blue-400 rounded-full animate-bounce [animation-delay:-0.3s]"></div>
            <div className="w-1 h-1 bg-blue-400 rounded-full animate-bounce [animation-delay:-0.15s]"></div>
            <div className="w-1 h-1 bg-blue-400 rounded-full animate-bounce"></div>
          </div>
        </div>
      )}
    </div>
  );
};
