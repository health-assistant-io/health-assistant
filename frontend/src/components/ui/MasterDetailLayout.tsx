import React from 'react';

interface Props {
  sidebar?: React.ReactNode;
  list: React.ReactNode;
  listHeader?: React.ReactNode;
  detail: React.ReactNode;
  listWidth?: string;
  className?: string;
  containerRef?: React.RefObject<HTMLDivElement>;
  showDetail?: boolean;
  withListStyling?: boolean;
}

/**
 * Responsive master-detail workspace (0023 W3):
 * CSS grid minmax(0,1fr) + container-query-style breakpoints; no fixed pane
 * heights, single scroll owner, list/detail side-by-side from lg, stacked below.
 */
export const MasterDetailLayout: React.FC<Props> = ({
  sidebar,
  list,
  listHeader,
  detail,
  listWidth = "lg:w-96",
  className = "",
  containerRef,
  showDetail = true,
  withListStyling = true
}) => {
  const hasSidebar = Boolean(sidebar);
  const detailVisible = showDetail && Boolean(detail);
  const gridCols = hasSidebar
    ? 'lg:grid-cols-[minmax(0,200px)_minmax(0,420px)_minmax(0,1fr)] xl:grid-cols-[minmax(0,220px)_minmax(0,520px)_minmax(0,1fr)] 2xl:grid-cols-[minmax(0,220px)_minmax(0,620px)_minmax(0,1fr)]'
    : 'lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)] xl:grid-cols-[minmax(0,520px)_minmax(0,1fr)] 2xl:grid-cols-[minmax(0,620px)_minmax(0,1fr)]';

  return (
    <div
      ref={containerRef}
      data-workspace-layout="true"
      data-list-width={listWidth}
      className={`grid min-h-0 min-w-0 flex-1 grid-cols-1 gap-4 overflow-hidden lg:gap-6 ${detailVisible ? gridCols : 'lg:grid-cols-1'} ${className}`}
    >
      {sidebar && (
        <aside className="hidden min-h-0 min-w-0 flex-col overflow-y-auto no-scrollbar lg:flex">
          {sidebar}
        </aside>
      )}

      <div className="flex min-h-0 min-w-0 w-full flex-col">
        {withListStyling ? (
          <div className="flex flex-col h-full min-h-0 min-w-0 overflow-hidden bg-gray-50/50 dark:bg-dark-bg/50 rounded-2xl">
            {listHeader && (
              <div className="flex min-h-12 shrink-0 items-center justify-between gap-2 px-4 pt-4 sm:px-5">
                {listHeader}
              </div>
            )}
            <div className={`flex-1 overflow-y-auto px-4 pb-4 custom-scrollbar min-h-0 min-w-0 sm:px-5 sm:pb-5 ${!listHeader ? 'pt-5' : ''}`}>
              {list}
            </div>
          </div>
        ) : (
          list
        )}
      </div>

      {detailVisible && (
        <div className="hidden lg:flex lg:min-h-0 lg:min-w-0 lg:flex-1 flex-col border border-gray-100 dark:border-dark-border bg-white dark:bg-dark-surface rounded-2xl shadow-sm overflow-hidden">
          {detail}
        </div>
      )}
    </div>
  );
};

export default MasterDetailLayout;
