import React from 'react';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MasterDetailLayout } from '../../components/ui/MasterDetailLayout';
import {
  WorkspaceLayout,
  WorkspacePane,
  WORKSPACE_SPLIT_DEFAULT,
  WORKSPACE_SPLIT_MAX,
  WORKSPACE_SPLIT_MIN,
  clampWorkspaceSplitWidth,
  parseWorkspaceSplitWidth,
  readWorkspaceSplitWidth,
  workspaceSplitStorageKey,
  writeWorkspaceSplitWidth,
} from '../../components/shared/WorkspaceLayout';
import { StickyActionBar } from '../../components/shared/StickyActionBar';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', '..');

beforeEach(() => {
  localStorage.clear();
});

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
    expect(bar?.className).toContain('z-[var(--ha-z-sticky)]');
    expect(screen.getByText('History')).toBeInTheDocument();
  });

  it('renders the opt-in container wrapper, inner grid markers and container-query CSS scoped to the mode', () => {
    const { container } = render(
      <WorkspaceLayout storageKey="examinations" showDetail>
        <WorkspacePane kind="list"><div>List</div></WorkspacePane>
        <WorkspacePane kind="detail"><div>Detail</div></WorkspacePane>
      </WorkspaceLayout>,
    );
    const outer = container.querySelector('[data-workspace-container="true"]') as HTMLElement;
    expect(outer).toBeTruthy();
    expect(outer.style.containerType).toBe('inline-size');
    expect(outer.getAttribute('data-workspace-mode')).toBe('container');
    const layout = container.querySelector('[data-workspace-layout="true"]') as HTMLElement;
    expect(layout).toBeTruthy();
    expect(layout.getAttribute('data-workspace-mode')).toBe('container');
    expect(layout.getAttribute('data-workspace-breakpoint')).toBe('960');
    expect(layout.className).toContain('minmax(0,1fr)');
    expect(layout.className).not.toContain('lg:grid-cols');
    expect(layout.getAttribute('data-list-width')).toBe(String(WORKSPACE_SPLIT_DEFAULT));

    const css = readFileSync(join(SRC, 'index.css'), 'utf8');
    expect(css).toContain('@container (min-width: 960px)');
    expect(css).toContain('[data-workspace-mode="container"] [data-workspace-layout="true"]');
    expect(css).toContain('minmax(0, var(--ha-workspace-list-width, 420px))');
    expect(css).toContain('@container (min-width: 1200px)');
    // Every workspace layout rule is scoped to the container mode selector.
    for (const line of css.split('\n')) {
      if (line.includes('[data-workspace-layout="true"]') && line.includes('{')) {
        expect(line, `unscoped workspace rule: ${line}`).toContain('[data-workspace-mode="container"]');
      }
    }
    // #root preserves the 100vh fallback and adds 100dvh in order.
    expect(css).toMatch(/#root\s*\{\s*min-height:\s*100vh;\s*min-height:\s*100dvh;\s*\}/);
    // No layer token strings/theme/global typography are introduced in index.css.
    expect(css).not.toContain('--ha-z-');
  });

  it('opt-in MasterDetailLayout uses WorkspaceLayout + StickyActionBar list header with no nested list scroll or overflow-hidden', () => {
    const { container } = render(
      <MasterDetailLayout
        storageKey="documents"
        list={<div>Document list</div>}
        listHeader={<h2>History</h2>}
        detail={<div>Preview</div>}
        showDetail
      />,
    );
    expect(container.querySelector('[data-workspace-container="true"]')).toBeTruthy();
    expect(container.querySelector('[data-workspace-layout="true"]')?.getAttribute('data-workspace-mode')).toBe('container');
    const listPane = container.querySelector('[data-workspace-pane="list"]') as HTMLElement;
    expect(listPane).toBeTruthy();
    expect(listPane.className).not.toContain('overflow-hidden');
    const headerBar = listPane.querySelector('[data-sticky-toolbar="true"]') as HTMLElement;
    expect(headerBar).toBeTruthy();
    expect(headerBar.className).toContain('min-h-14');
    const nestedScrollers = listPane.querySelectorAll('.overflow-y-auto, [data-as="scroll-region"]');
    expect(nestedScrollers).toHaveLength(0);
    const detailPane = container.querySelector('[data-workspace-pane="detail"]') as HTMLElement;
    expect(detailPane.className).not.toContain('overflow-hidden');
    expect(container.querySelectorAll('[data-workspace-pane]').length).toBe(2);
  });

  it('keeps the original non-storageKey MasterDetailLayout markup and scroll for existing consumers', () => {
    const { container } = render(
      <MasterDetailLayout
        list={<div>Legacy list</div>}
        detail={<div>Legacy detail</div>}
        listWidth="lg:w-96"
        showDetail
      />,
    );
    const layout = container.querySelector('[data-workspace-layout="true"]') as HTMLElement;
    expect(layout.getAttribute('data-list-width')).toBe('lg:w-96');
    expect(layout.getAttribute('data-workspace-mode')).toBeNull();
    expect(container.querySelector('[data-workspace-container="true"]')).toBeNull();
    expect(layout.className).toContain('lg:grid-cols-[minmax(0,420px)_minmax(0,1fr)]');
    expect(layout.querySelector('.overflow-y-auto')).toBeTruthy();

    for (const rel of [
      'pages/Events/ClinicalEventList.tsx',
      'features/instances/views/ExaminationView.tsx',
      'components/instances/InstanceBrowseModal.tsx',
    ]) {
      const source = readFileSync(join(SRC, rel), 'utf8');
      expect(source, `${rel} must stay on the original path`).toContain('MasterDetailLayout');
      expect(source, `${rel} must not opt into storageKey`).not.toContain('storageKey');
    }
  });

  it('remembers the split width under the exact keys with strict parse, clamp and safe fallbacks', () => {
    expect(workspaceSplitStorageKey('examinations')).toBe('ha-workspace-split:examinations');
    expect(workspaceSplitStorageKey('documents')).toBe('ha-workspace-split:documents');
    expect(parseWorkspaceSplitWidth('512')).toBe(512);
    expect(parseWorkspaceSplitWidth('99999')).toBe(WORKSPACE_SPLIT_MAX);
    expect(parseWorkspaceSplitWidth('10')).toBe(WORKSPACE_SPLIT_MIN);
    for (const tampered of ['', ' ', '-1', '1e309', 'abc', 'NaN', 'Infinity', '12.5', ' 0x10 ']) {
      expect(parseWorkspaceSplitWidth(tampered), `reject ${tampered}`).toBeNull();
    }
    for (const tampered of [null, undefined, {}, [], 420, true]) {
      expect(parseWorkspaceSplitWidth(tampered)).toBeNull();
    }
    expect(clampWorkspaceSplitWidth(WORKSPACE_SPLIT_MIN - 50)).toBe(WORKSPACE_SPLIT_MIN);
    expect(clampWorkspaceSplitWidth(WORKSPACE_SPLIT_MAX + 50)).toBe(WORKSPACE_SPLIT_MAX);
    expect(clampWorkspaceSplitWidth(Number.NaN)).toBe(WORKSPACE_SPLIT_DEFAULT);

    expect(readWorkspaceSplitWidth('examinations')).toBe(420);
    writeWorkspaceSplitWidth('examinations', 99999);
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe('720');
    expect(readWorkspaceSplitWidth('examinations')).toBe(720);
    localStorage.setItem('ha-workspace-split:documents', '1e309');
    expect(readWorkspaceSplitWidth('documents')).toBe(420);
    localStorage.setItem('ha-workspace-split:documents', JSON.stringify({ width: 500 }));
    expect(readWorkspaceSplitWidth('documents')).toBe(420);
    localStorage.setItem('ha-workspace-split:documents', '10');
    expect(readWorkspaceSplitWidth('documents')).toBe(WORKSPACE_SPLIT_MIN);

    // localStorage failures (private mode SecurityError) fall back in memory.
    const getSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('denied', 'SecurityError');
    });
    expect(readWorkspaceSplitWidth('examinations')).toBe(420);
    expect(() => writeWorkspaceSplitWidth('examinations', 500)).not.toThrow();
    getSpy.mockRestore();
    setSpy.mockRestore();
  });

  it('restores the remembered split on remount and exposes a keyboard separator with clamped steps', () => {
    localStorage.setItem('ha-workspace-split:examinations', '480');
    const first = render(
      <WorkspaceLayout storageKey="examinations" showDetail>
        <WorkspacePane kind="list"><div>List</div></WorkspacePane>
        <WorkspacePane kind="detail"><div>Detail</div></WorkspacePane>
      </WorkspaceLayout>,
    );
    const layout = first.container.querySelector('[data-workspace-layout="true"]') as HTMLElement;
    expect(layout.getAttribute('data-list-width')).toBe('480');
    const separator = first.container.querySelector('[data-workspace-separator="true"]') as HTMLElement;
    expect(separator).toBeTruthy();
    expect(separator.getAttribute('role')).toBe('separator');
    expect(separator.getAttribute('aria-orientation')).toBe('vertical');
    expect(separator.getAttribute('aria-valuenow')).toBe('480');
    expect(separator.getAttribute('aria-valuemin')).toBe(String(WORKSPACE_SPLIT_MIN));
    expect(separator.getAttribute('aria-valuemax')).toBe(String(WORKSPACE_SPLIT_MAX));
    expect(separator.getAttribute('tabindex')).toBe('0');
    expect(separator.className).toContain('min-h-6');
    expect(separator.className).toContain('min-w-6');

    fireEvent.keyDown(separator, { key: 'ArrowRight' });
    expect(layout.getAttribute('data-list-width')).toBe('496');
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe('496');
    fireEvent.keyDown(separator, { key: 'ArrowLeft' });
    expect(layout.getAttribute('data-list-width')).toBe('480');
    fireEvent.keyDown(separator, { key: 'Home' });
    expect(layout.getAttribute('data-list-width')).toBe('280');
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe('280');
    fireEvent.keyDown(separator, { key: 'ArrowLeft' });
    expect(layout.getAttribute('data-list-width')).toBe('280');
    fireEvent.keyDown(separator, { key: 'End' });
    expect(layout.getAttribute('data-list-width')).toBe('720');
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe('720');
    first.unmount();

    const second = render(
      <WorkspaceLayout storageKey="examinations" showDetail>
        <WorkspacePane kind="list"><div>List</div></WorkspacePane>
        <WorkspacePane kind="detail"><div>Detail</div></WorkspacePane>
      </WorkspaceLayout>,
    );
    expect(second.container.querySelector('[data-workspace-layout="true"]')?.getAttribute('data-list-width')).toBe('720');

    const noStorage = render(
      <WorkspaceLayout showDetail>
        <WorkspacePane kind="list"><div>List</div></WorkspacePane>
        <WorkspacePane kind="detail"><div>Detail</div></WorkspacePane>
      </WorkspaceLayout>,
    );
    expect(noStorage.container.querySelector('[data-workspace-separator="true"]')).toBeNull();
  });

  it('drags the separator with pointer events, clamps to range and remembers the width', () => {
    const { container } = render(
      <WorkspaceLayout storageKey="examinations" showDetail>
        <WorkspacePane kind="list"><div>List</div></WorkspacePane>
        <WorkspacePane kind="detail"><div>Detail</div></WorkspacePane>
      </WorkspaceLayout>,
    );
    const layout = container.querySelector('[data-workspace-layout="true"]') as HTMLElement;
    const separator = container.querySelector('[data-workspace-separator="true"]') as HTMLElement;
    expect(layout.getAttribute('data-list-width')).toBe(String(WORKSPACE_SPLIT_DEFAULT));

    fireEvent.pointerDown(separator, { button: 0, pointerId: 7, clientX: 400 });
    fireEvent.pointerMove(separator, { pointerId: 7, clientX: 480 });
    expect(layout.getAttribute('data-list-width')).toBe('500');
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe('500');

    fireEvent.pointerMove(separator, { pointerId: 7, clientX: 5000 });
    expect(layout.getAttribute('data-list-width')).toBe(String(WORKSPACE_SPLIT_MAX));
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe(String(WORKSPACE_SPLIT_MAX));

    fireEvent.pointerMove(separator, { pointerId: 7, clientX: -5000 });
    expect(layout.getAttribute('data-list-width')).toBe(String(WORKSPACE_SPLIT_MIN));
    expect(localStorage.getItem('ha-workspace-split:examinations')).toBe(String(WORKSPACE_SPLIT_MIN));

    fireEvent.pointerUp(separator, { pointerId: 7, clientX: -5000 });
    fireEvent.pointerMove(separator, { pointerId: 7, clientX: 900 });
    expect(layout.getAttribute('data-list-width')).toBe(String(WORKSPACE_SPLIT_MIN));

    // A cancelled pointer release also ends the drag without throwing in jsdom.
    fireEvent.pointerDown(separator, { button: 0, pointerId: 9, clientX: 500 });
    fireEvent.pointerMove(separator, { pointerId: 9, clientX: 540 });
    expect(layout.getAttribute('data-list-width')).toBe('320');
    fireEvent.pointerCancel(separator, { pointerId: 9 });
    fireEvent.pointerMove(separator, { pointerId: 9, clientX: 700 });
    expect(layout.getAttribute('data-list-width')).toBe('320');
  });

  it('opts examination/document list workspaces into the 1280px side-by-side breakpoint', () => {
    for (const rel of [
      'pages/Examinations/ExaminationList.tsx',
      'pages/Documents/DocumentList.tsx',
    ]) {
      const source = readFileSync(join(SRC, rel), 'utf8');
      expect(source, `${rel} must pass breakpoint 1280`).toContain('breakpoint: 1280');
      expect(source, `${rel} uses useMasterDetail`).toContain('useMasterDetail({');
    }
  });

  it('stable toolbar contract: right-aligned actions/overflow slot and filter row keep min-h-14 geometry', () => {
    const { container } = render(
      <StickyActionBar
        heading={<span>Tasks</span>}
        actions={<button type="button">Refresh</button>}
        overflow={<button type="button" aria-label="More">…</button>}
      >
        <input aria-label="Search" />
      </StickyActionBar>,
    );
    const bar = container.querySelector('[data-sticky-toolbar="true"]') as HTMLElement;
    expect(bar.className).toContain('min-h-14');
    expect(bar.className).toContain('z-[var(--ha-z-sticky)]');
    expect(bar.className).toContain('flex-wrap');
    expect(bar.querySelector('input[aria-label="Search"]')).toBeTruthy();
    expect(bar.textContent).toContain('Refresh');
    expect(bar.querySelector('[aria-label="More"]')).toBeTruthy();
    // No bottom safe-area inset is added to the top-sticky bar.
    expect(bar.className).not.toContain('safe-bottom');
  });

  it('supports opt-in full-width stacked children on phone without changing the default row layout', () => {
    const full = render(
      <StickyActionBar
        heading={<span>Tasks</span>}
        actions={<button type="button">Refresh</button>}
        childrenFullWidth
      >
        <input aria-label="Search" />
      </StickyActionBar>,
    );
    const fullWrap = full.container.querySelector('input[aria-label="Search"]')?.parentElement as HTMLElement;
    expect(fullWrap.className).toContain('max-sm:basis-full');
    expect(fullWrap.className).toContain('max-sm:order-3');
    expect(fullWrap.className).toContain('max-sm:w-full');
    full.unmount();

    const defaultBar = render(
      <StickyActionBar heading={<span>Tasks</span>} actions={<button type="button">Refresh</button>}>
        <input aria-label="Search" />
      </StickyActionBar>,
    );
    const defaultWrap = defaultBar.container.querySelector('input[aria-label="Search"]')?.parentElement as HTMLElement;
    expect(defaultWrap.className).not.toContain('max-sm:basis-full');
  });

  it('negative fixtures: fixed height, nested scroll, overflow-hidden ancestor and layout jump are detected', () => {
    function workspaceIssues(root: ParentNode): string[] {
      const issues: string[] = [];
      const layout = root.querySelector('[data-workspace-layout="true"]');
      if (!layout) return ['missing workspace layout'];
      const html = layout.innerHTML;
      if (/h-\[(?:550|700)px\]|h-96|calc\(100vh-180px\)/.test(html)) issues.push('fixed pane height');
      if (/overflow-y-auto|overflow-x-auto/.test(html)) issues.push('nested scroll');
      let parent = layout.parentElement;
      while (parent) {
        if ((parent.getAttribute('class') ?? '').includes('overflow-hidden') || (parent.getAttribute('class') ?? '').includes('overflow-x-hidden')) {
          issues.push('hidden ancestor');
          break;
        }
        parent = parent.parentElement;
      }
      return issues;
    }
    const good = document.createElement('div');
    good.innerHTML = '<div data-workspace-container="true"><div data-workspace-layout="true"><div>ok</div></div></div>';
    expect(workspaceIssues(good)).toEqual([]);
    const broken = document.createElement('div');
    broken.innerHTML = '<div class="overflow-hidden"><div data-workspace-layout="true"><div class="h-[700px] overflow-y-auto">bad</div></div></div>';
    expect(workspaceIssues(broken)).toEqual(expect.arrayContaining([
      'fixed pane height',
      'nested scroll',
      'hidden ancestor',
    ]));
    // Layout jump fixture: stable toolbar contract rejects a toolbar without min-h-14.
    const jump = render(<div data-sticky-toolbar="true" className="sticky">bar</div>);
    expect(jump.container.firstElementChild?.className).not.toContain('min-h-14');
    jump.unmount();
  });
});
