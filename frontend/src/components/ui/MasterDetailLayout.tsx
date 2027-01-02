import React from 'react';
import { WorkspaceLayout, WorkspacePane } from '../shared/WorkspaceLayout';
import { StickyActionBar } from '../shared/StickyActionBar';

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
  storageKey?: string;
  defaultListWidth?: number;
}

/**
 * Responsive master-detail workspace (0023 W3):
 * - Default path (no storageKey) preserves the original lg: grid and list scroll
 *   markup for the existing consumers (ClinicalEventList, ExaminationView,
 *   InstanceBrowseModal).
 * - Opt-in path (storageKey) composes the container-query WorkspaceLayout with
 *   a stable StickyActionBar list header, remembered split width and no nested
 *   list scroll (single vertical scroll owner).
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
  withListStyling = true,
  storageKey,
  defaultListWidth,
}) => {
  const hasSidebar = Boolean(sidebar);
  const detailVisible = showDetail && Boolean(detail);

  if (storageKey) {
    return (
      <WorkspaceLayout
        storageKey={storageKey}
        defaultListWidth={defaultListWidth}
        sidebar={sidebar}
        showDetail={detailVisible}
        className={className}
        containerRef={containerRef as React.Ref<HTMLDivElement>}
      >
        <WorkspacePane kind="list">
          {withListStyling ? (
            <div className="flex min-h-0 min-w-0 w-full flex-col rounded-2xl bg-gray-50/50 dark:bg-dark-bg/50">
              {listHeader && <StickyActionBar heading={listHeader} sticky={false} />}
              <div className={`min-w-0 flex-1 px-4 pb-4 custom-scrollbar sm:px-5 sm:pb-5 ${!listHeader ? 'pt-5' : ''}`}>
                {list}
              </div>
            </div>
          ) : (
            list
          )}
        </WorkspacePane>
        {detailVisible && <WorkspacePane kind="detail">{detail}</WorkspacePane>}
      </WorkspaceLayout>
    );
  }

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
