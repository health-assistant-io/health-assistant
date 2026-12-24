import { useEffect, RefObject } from 'react';

function findScrollParent(node: HTMLElement | null): HTMLElement | null {
  let parent = node?.parentElement;
  while (parent && parent !== document.body) {
    const { overflowY } = getComputedStyle(parent);
    if (
      (overflowY === 'auto' || overflowY === 'scroll') &&
      parent.scrollHeight > parent.clientHeight
    ) {
      return parent;
    }
    parent = parent.parentElement;
  }
  return null;
}

/**
 * Hook to auto-scroll a container into view when the active tab changes.
 * Useful for long pages where switching tabs might leave the user looking at the bottom of the previous tab's content.
 *
 * @param ref The ref of the element to scroll to (usually the tab container)
 * @param activeTab The current active tab value
 * @param offset Offset from the top to prevent jumping under fixed headers
 */
export const useTabScroll = (
  ref: RefObject<HTMLElement>,
  activeTab: string | undefined,
  offset: number = 120
) => {
  useEffect(() => {
    const el = ref.current;
    if (!el || !activeTab) return;

    // Small delay to ensure content has started rendering and DOM is updated
    const timer = setTimeout(() => {
      const prefersReducedMotion =
        typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      const behavior: ScrollBehavior = prefersReducedMotion ? 'auto' : 'smooth';
      const container = findScrollParent(el);
      const viewportHeight = container ? container.clientHeight : window.innerHeight;
      const top = container
        ? el.getBoundingClientRect().top - container.getBoundingClientRect().top
        : el.getBoundingClientRect().top;

      // Only scroll when the tab strip is above the comfortable reading zone
      // or below the visible fold; avoid nudging when it is already in view.
      if (top < offset) {
        if (container) {
          container.scrollTo({ top: container.scrollTop + top - offset, behavior });
        } else {
          window.scrollTo({ top: window.scrollY + top - offset, behavior });
        }
      } else if (top > viewportHeight - 160) {
        if (container) {
          container.scrollTo({ top: container.scrollTop + top - offset, behavior });
        } else {
          window.scrollTo({ top: window.scrollY + top - offset, behavior });
        }
      }
    }, 150);

    return () => clearTimeout(timer);
  }, [activeTab, ref, offset]);
};
