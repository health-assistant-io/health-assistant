import React from 'react';

export interface WorkspaceLayoutProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  sidebar?: React.ReactNode;
  showDetail?: boolean;
  className?: string;
}

/**
 * Responsive master-detail/list workspace contract (0023 W3).
 * - CSS grid with minmax(0, 1fr) prevents flex min-content overflow.
 * - Side-by-side at >=lg; stacked at narrow widths.
 * - One scroll owner in the page; panes use min-h-0/min-w-0.
 */
export const WorkspaceLayout: React.FC<WorkspaceLayoutProps> = ({
  children,
  sidebar,
  showDetail = true,
  className = '',
  ...rest
}) => {
  const gridCols = sidebar
    ? 'lg:grid-cols-[minmax(0,200px)_minmax(0,420px)_minmax(0,1fr)] xl:grid-cols-[minmax(0,220px)_minmax(0,520px)_minmax(0,1fr)]'
    : showDetail
      ? 'lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)] xl:grid-cols-[minmax(0,520px)_minmax(0,1fr)] 2xl:grid-cols-[minmax(0,620px)_minmax(0,1fr)]'
      : 'lg:grid-cols-1';
  return (
  <div
    data-workspace-layout="true"
    className={`grid min-h-0 min-w-0 flex-1 grid-cols-1 gap-4 overflow-hidden lg:gap-6 ${gridCols} ${className}`}
    {...rest}
  >
    {sidebar && (
      <aside className="hidden min-h-0 min-w-0 flex-col overflow-y-auto no-scrollbar lg:flex" data-workspace-sidebar="true">
        {sidebar}
      </aside>
    )}
    {children}
  </div>
  );
};

export interface WorkspacePaneProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  kind?: 'list' | 'detail';
}

export const WorkspacePane: React.FC<WorkspacePaneProps> = ({ children, kind = 'list', className = '', ...rest }) => (
  <div
    data-workspace-pane={kind}
    className={`flex min-h-0 min-w-0 flex-col overflow-hidden ${
      kind === 'list'
        ? 'w-full'
        : 'border border-gray-100 bg-white dark:border-dark-border dark:bg-dark-surface rounded-2xl'
    } ${className}`}
    {...rest}
  >
    {children}
  </div>
);

export default WorkspaceLayout;
