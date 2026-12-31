import React from 'react';

export interface StickyActionBarProps extends React.HTMLAttributes<HTMLDivElement> {
  children?: React.ReactNode;
  heading?: React.ReactNode;
  actions?: React.ReactNode;
  overflow?: React.ReactNode;
  sticky?: boolean;
  childrenFullWidth?: boolean;
}

/**
 * Stable-height sticky action/header bar. Toolbar geometry does not change
 * between loading and loaded states. One route-level sticky bar per route.
 */
export const StickyActionBar: React.FC<StickyActionBarProps> = ({
  children,
  heading,
  actions,
  overflow,
  sticky = true,
  childrenFullWidth = false,
  className = '',
  ...rest
}) => (
  <div
    data-sticky-toolbar="true"
    data-sticky-action-bar="true"
    className={`${sticky ? 'sticky top-0' : ''} z-[var(--ha-z-sticky)] flex min-h-14 w-full min-w-0 flex-wrap items-center justify-between gap-2 border-b border-gray-100/80 bg-white/95 px-2 py-2 backdrop-blur-xs dark:border-dark-border dark:bg-dark-surface/95 ${className}`}
    {...rest}
  >
    {heading && (
      <div className="min-w-0 flex-1 break-words text-sm font-bold text-gray-900 dark:text-dark-text">
        {heading}
      </div>
    )}
    {children && (
      <div
        className={`flex min-w-0 flex-1 flex-wrap items-center gap-2 ${
          childrenFullWidth ? 'max-sm:basis-full max-sm:order-3 max-sm:w-full' : ''
        }`}
      >
        {children}
      </div>
    )}
    {(actions || overflow) && (
      <div className="ml-auto flex min-w-0 max-w-full shrink-0 flex-wrap items-center justify-end gap-2">
        {overflow && <div className="flex min-w-0 items-center gap-2">{overflow}</div>}
        {actions}
      </div>
    )}
  </div>
);

export default StickyActionBar;
