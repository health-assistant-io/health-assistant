import React from 'react';

export interface StickyActionBarProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  heading?: React.ReactNode;
  actions?: React.ReactNode;
}

/**
 * Stable-height sticky action/header bar. Toolbar geometry does not change
 * between loading and loaded states.
 */
export const StickyActionBar: React.FC<StickyActionBarProps> = ({
  children,
  heading,
  actions,
  className = '',
  ...rest
}) => (
  <div
    data-sticky-toolbar="true"
    className={`sticky top-0 z-20 flex min-h-14 w-full flex-wrap items-center justify-between gap-2 border-b border-gray-100/80 bg-white/95 px-1 py-2 backdrop-blur-xs dark:border-dark-border dark:bg-dark-surface/95 ${className}`}
    {...rest}
  >
    {heading && <div className="min-w-0 flex-1 text-sm font-bold text-gray-900 dark:text-dark-text">{heading}</div>}
    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">{children}</div>
    {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
  </div>
);

export default StickyActionBar;
