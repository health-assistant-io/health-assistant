import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

export const WORKSPACE_SPLIT_MIN = 280;
export const WORKSPACE_SPLIT_MAX = 720;
export const WORKSPACE_SPLIT_DEFAULT = 420;
export const WORKSPACE_SPLIT_STEP = 16;

export function clampWorkspaceSplitWidth(value: number): number {
  if (!Number.isFinite(value)) return WORKSPACE_SPLIT_DEFAULT;
  return Math.min(WORKSPACE_SPLIT_MAX, Math.max(WORKSPACE_SPLIT_MIN, Math.round(value)));
}

/**
 * Strict parser for the remembered split width. Accepts only positive decimal
 * digit strings, clamps to the supported range and returns null for anything
 * else (NaN, Infinity, negative, exponent, objects, arrays, empty strings).
 */
export function parseWorkspaceSplitWidth(raw: unknown): number | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return null;
  return clampWorkspaceSplitWidth(parsed);
}

export function workspaceSplitStorageKey(storageKey: string): string {
  return `ha-workspace-split:${storageKey}`;
}

export function readWorkspaceSplitWidth(
  storageKey: string | undefined,
  fallback: number = WORKSPACE_SPLIT_DEFAULT,
): number {
  const safeFallback = clampWorkspaceSplitWidth(fallback);
  if (!storageKey) return safeFallback;
  try {
    const stored = window.localStorage.getItem(workspaceSplitStorageKey(storageKey));
    const parsed = parseWorkspaceSplitWidth(stored);
    return parsed ?? safeFallback;
  } catch {
    return safeFallback;
  }
}

export function writeWorkspaceSplitWidth(storageKey: string | undefined, width: number): void {
  if (!storageKey) return;
  try {
    window.localStorage.setItem(
      workspaceSplitStorageKey(storageKey),
      String(clampWorkspaceSplitWidth(width)),
    );
  } catch {
    // private mode / quota errors: keep the in-memory width only
  }
}

export interface WorkspaceLayoutProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  sidebar?: React.ReactNode;
  showDetail?: boolean;
  className?: string;
  storageKey?: string;
  defaultListWidth?: number;
  containerRef?: React.Ref<HTMLDivElement>;
  listWidth?: string;
}

/**
 * Responsive master-detail/list workspace contract (0023 W3).
 * - Outer container-type wrapper + inner CSS grid with minmax(0,1fr) columns.
 * - Container query side-by-side at >=960px, optional sidebar at >=1200px.
 * - Single vertical scroll owner; panes use min-h-0/min-w-0 with no clipping.
 * - Optional remembered split width (280-720, default 420) with a keyboard
 *   accessible vertical separator when a storageKey is provided.
 */
export const WorkspaceLayout: React.FC<WorkspaceLayoutProps> = ({
  children,
  sidebar,
  showDetail = true,
  className = '',
  storageKey,
  defaultListWidth = WORKSPACE_SPLIT_DEFAULT,
  containerRef,
  listWidth: _listWidth,
  ...rest
}) => {
  const { t } = useTranslation();
  const initialWidth = useMemo(
    () => readWorkspaceSplitWidth(storageKey, defaultListWidth),
    [storageKey, defaultListWidth],
  );
  const [splitWidth, setSplitWidth] = useState<number>(initialWidth);
  const splitWidthRef = useRef(splitWidth);
  splitWidthRef.current = splitWidth;
  const dragRef = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null);

  useEffect(() => {
    const next = readWorkspaceSplitWidth(storageKey, defaultListWidth);
    setSplitWidth(next);
    splitWidthRef.current = next;
  }, [storageKey, defaultListWidth]);

  const commitWidth = useCallback(
    (next: number) => {
      const clamped = clampWorkspaceSplitWidth(next);
      setSplitWidth(clamped);
      splitWidthRef.current = clamped;
      writeWorkspaceSplitWidth(storageKey, clamped);
    },
    [storageKey],
  );

  const onSeparatorKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>) => {
      const current = splitWidthRef.current;
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        commitWidth(current - WORKSPACE_SPLIT_STEP);
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        commitWidth(current + WORKSPACE_SPLIT_STEP);
      } else if (event.key === 'Home') {
        event.preventDefault();
        commitWidth(WORKSPACE_SPLIT_MIN);
      } else if (event.key === 'End') {
        event.preventDefault();
        commitWidth(WORKSPACE_SPLIT_MAX);
      }
    },
    [commitWidth],
  );

  const onSeparatorPointerDown = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== undefined && event.button !== 0) return;
    event.preventDefault();
    const target = event.currentTarget;
    const pointerId = event.pointerId;
    dragRef.current = { pointerId, startX: event.clientX, startWidth: splitWidthRef.current };
    if (typeof target.setPointerCapture === 'function') {
      try {
        target.setPointerCapture(pointerId);
      } catch {
        // jsdom / unsupported pointer capture: drag still works via move events
      }
    }
  }, []);

  const onSeparatorPointerMove = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      const drag = dragRef.current;
      if (!drag || event.pointerId !== drag.pointerId) return;
      event.preventDefault();
      commitWidth(drag.startWidth + (event.clientX - drag.startX));
    },
    [commitWidth],
  );

  const onSeparatorPointerEnd = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || event.pointerId !== drag.pointerId) return;
    const target = event.currentTarget;
    if (typeof target.releasePointerCapture === 'function') {
      try {
        if (typeof target.hasPointerCapture !== 'function' || target.hasPointerCapture(drag.pointerId)) {
          target.releasePointerCapture(drag.pointerId);
        }
      } catch {
        // ignore unsupported pointer capture
      }
    }
    dragRef.current = null;
  }, []);

  const items = React.Children.toArray(children).filter(Boolean);
  const hasSeparator = Boolean(storageKey) && showDetail && items.length >= 2;
  const showDetailMarker = showDetail && items.length >= 2;

  const renderedChildren: React.ReactNode[] = [];
  items.forEach((child, index) => {
    if (hasSeparator && index === 1) {
      renderedChildren.push(
        <div
          key="ha-workspace-separator"
          role="separator"
          aria-orientation="vertical"
          aria-valuenow={splitWidth}
          aria-valuemin={WORKSPACE_SPLIT_MIN}
          aria-valuemax={WORKSPACE_SPLIT_MAX}
          aria-label={t('workspace.resize_panes')}
          tabIndex={0}
          data-workspace-separator="true"
          onKeyDown={onSeparatorKeyDown}
          onPointerDown={onSeparatorPointerDown}
          onPointerMove={onSeparatorPointerMove}
          onPointerUp={onSeparatorPointerEnd}
          onPointerCancel={onSeparatorPointerEnd}
          className="hidden min-h-6 min-w-6 cursor-col-resize touch-none items-center justify-center rounded focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--as-focus-ring)]"
        >
          <span aria-hidden="true" className="h-full w-px bg-gray-200 dark:bg-dark-border" />
        </div>,
      );
    }
    renderedChildren.push(
      <React.Fragment key={(child as React.ReactElement)?.key ?? `workspace-child-${index}`}>
        {child}
      </React.Fragment>,
    );
  });

  const style = {
    ...(rest.style ?? {}),
    '--ha-workspace-list-width': `${splitWidth}px`,
  } as React.CSSProperties;

  return (
    <div
      ref={containerRef}
      data-workspace-container="true"
      data-workspace-mode="container"
      className="w-full min-w-0"
      style={{ containerType: 'inline-size' }}
    >
      <div
        data-workspace-layout="true"
        data-workspace-mode="container"
        data-workspace-breakpoint="960"
        data-workspace-show-detail={showDetailMarker ? 'true' : 'false'}
        data-workspace-has-separator={hasSeparator ? 'true' : 'false'}
        data-workspace-has-sidebar={sidebar ? 'true' : 'false'}
        data-list-width={storageKey ? String(splitWidth) : undefined}
        className={`grid min-h-0 min-w-0 flex-1 grid-cols-[minmax(0,1fr)] gap-4 ${className}`}
        {...rest}
        style={style}
      >
        {sidebar && (
          <aside
            data-workspace-sidebar="true"
            className="hidden min-h-0 min-w-0 flex-col no-scrollbar"
          >
            {sidebar}
          </aside>
        )}
        {renderedChildren}
      </div>
    </div>
  );
};

export interface WorkspacePaneProps extends React.HTMLAttributes<HTMLDivElement> {
  children: React.ReactNode;
  kind?: 'list' | 'detail';
}

export const WorkspacePane: React.FC<WorkspacePaneProps> = ({
  children,
  kind = 'list',
  className = '',
  ...rest
}) => (
  <div
    data-workspace-pane={kind}
    className={`flex min-h-0 min-w-0 flex-col ${
      kind === 'list'
        ? 'w-full'
        : 'rounded-2xl border border-gray-100 bg-white dark:border-dark-border dark:bg-dark-surface'
    } ${className}`}
    {...rest}
  >
    {children}
  </div>
);

export default WorkspaceLayout;
