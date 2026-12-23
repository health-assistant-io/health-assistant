import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MasterDetailLayout } from '../../components/ui/MasterDetailLayout';
import { WorkspaceLayout, WorkspacePane } from '../../components/shared/WorkspaceLayout';
import { StickyActionBar } from '../../components/shared/StickyActionBar';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

describe('workspace layout stability', () => {
  it('uses CSS grid split panes with minmax(0,1fr) and single scroll ownership markers', () => {
    const { container } = render(
      <MasterDetailLayout
        list={<div>List</div>}
        listHeader={<h2>History</h2>}
        detail={<div>Detail</div>}
        showDetail
      />,
    );
    const layout = container.querySelector('[data-workspace-layout="true"]');
    expect(layout).toBeTruthy();
    expect(layout).toHaveClass('grid', 'min-h-0', 'min-w-0');
    expect(layout?.className).toContain('minmax(0,1fr)');
    expect(screen.getByText('List')).toBeInTheDocument();
    expect(screen.getByText('Detail')).toBeInTheDocument();
  });

  it('expands the list to full width when detail is hidden', () => {
    const { container } = render(
      <MasterDetailLayout list={<div>List</div>} detail={null} showDetail={false} />,
    );
    const layout = container.querySelector('[data-workspace-layout="true"]');
    expect(layout).toHaveClass('lg:grid-cols-1');
  });

  it('provides workspace panes and a stable sticky action bar', () => {
    const { container } = render(
      <WorkspaceLayout showDetail>
        <WorkspacePane kind="list"><StickyActionBar heading="History" actions={<button>Add</button>}>Filters</StickyActionBar><div>Rows</div></WorkspacePane>
        <WorkspacePane kind="detail"><div>Preview</div></WorkspacePane>
      </WorkspaceLayout>,
    );
    expect(container.querySelector('[data-workspace-pane="list"]')).toBeTruthy();
    expect(container.querySelector('[data-workspace-pane="detail"]')).toBeTruthy();
    const bar = container.querySelector('[data-sticky-toolbar="true"]');
    expect(bar).toHaveClass('sticky', 'min-h-14');
    expect(screen.getByText('History')).toBeInTheDocument();
  });
});
