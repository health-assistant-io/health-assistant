import React, { useEffect, useId } from 'react';
import { useInRouterContext, useLocation } from 'react-router-dom';
import { useUIStore } from '../../store/slices/uiSlice';
import { isFocusedChromePath } from '../../config/focusedNav';
import { StickyToolbar } from './StickyToolbar';
import { Breadcrumbs } from './Breadcrumbs';

export interface BreadcrumbItem {
  label: string;
  href?: string;
  icon?: React.ReactNode;
}

interface PageHeaderProps {
  title: string;
  subtitle?: string | React.ReactNode;
  icon?: React.ReactNode;
  details?: React.ReactNode;
  actions?: React.ReactNode;
  center?: React.ReactNode;
  breadcrumbs?: BreadcrumbItem[];
  showBackButton?: boolean;
  sticky?: boolean;
  className?: string;
  /** Render the route's sole visually hidden h1. Set false when the page owns its own h1. */
  heading?: boolean;
}

const PageHeaderView: React.FC<PageHeaderProps & { focused: boolean }> = (props) => {
  const setPageHeaderConfig = useUIStore(state => state.setPageHeaderConfig);
  const instanceId = useId();
  const focused = props.focused;

  useEffect(() => {
    // Sync metadata to the global header
    // We use an effect to avoid redundant updates during render

    // We get the current state without subscribing to avoid infinite loops
    // if the parent component re-renders when the UI store changes.
    const currentConfig = useUIStore.getState().pageHeaderConfig;

    // Check if update is actually needed to prevent infinite loops
    if (
      currentConfig?.instanceId === instanceId &&
      currentConfig?.title === props.title &&
      currentConfig?.subtitle === props.subtitle &&
      currentConfig?.icon === props.icon &&
      JSON.stringify(currentConfig?.breadcrumbs) === JSON.stringify(props.breadcrumbs) &&
      currentConfig?.showBackButton === props.showBackButton
    ) {
      return;
    }

    setPageHeaderConfig({
      instanceId,
      title: props.title,
      subtitle: props.subtitle,
      icon: props.icon,
      breadcrumbs: props.breadcrumbs,
      showBackButton: props.showBackButton,
    });
  }, [
    instanceId,
    props.title,
    props.subtitle,
    props.icon,
    JSON.stringify(props.breadcrumbs),
    props.showBackButton,
    setPageHeaderConfig
  ]);

  // Clean up only on true unmount of the PageHeader component
  useEffect(() => {
    return () => {
      // Check if the global state still contains OUR instanceId before clearing
      // to avoid clearing the header of a newly mounted page (race condition fix)
      const current = useUIStore.getState().pageHeaderConfig;
      if (current?.instanceId === instanceId) {
        setPageHeaderConfig(null);
      }
    };
  }, [instanceId, setPageHeaderConfig]);

  const hasMeta = Boolean(props.icon || props.subtitle || (props.breadcrumbs && props.breadcrumbs.length > 0));

  const heading =
    props.heading === false ? null : (
      <div
        data-page-header="true"
        data-page-header-visibility={focused ? 'focused' : 'responsive'}
        className={`min-w-0 ${focused ? 'mb-3' : 'mb-2 sm:mb-0'}`}
      >
        <div className="flex min-w-0 items-center gap-2">
          {props.icon && (
            <span
              aria-hidden="true"
              className={`${focused ? 'inline-flex' : 'inline-flex sm:hidden'} size-6 shrink-0 items-center justify-center text-[var(--as-primary)] [&>svg]:size-5`}
            >
              {props.icon}
            </span>
          )}
          <h1
            data-page-header-title="true"
            className={
              focused
                ? 'min-w-0 break-words text-xl font-black tracking-tight text-brand-navy dark:text-dark-text sm:text-2xl'
                : 'min-w-0 break-words text-lg font-black tracking-tight text-brand-navy dark:text-dark-text sm:sr-only'
            }
          >
            {props.title}
          </h1>
        </div>
        {hasMeta && (
          <div className={`${focused ? 'flex flex-col gap-1' : 'flex flex-col gap-1 sm:hidden'} mt-1 min-w-0 break-words`}>
            {props.subtitle && (
              <div className="min-w-0 break-words text-xs text-muted-fg dark:text-dark-muted">
                {props.subtitle}
              </div>
            )}
            {props.breadcrumbs && props.breadcrumbs.length > 0 && (
              <Breadcrumbs items={props.breadcrumbs} currentLabel={props.title} />
            )}
          </div>
        )}
      </div>
    );

  // Render the toolbar locally if it has content
  if (props.actions || props.details || props.center) {
    return (
      <>
        {heading}
        <StickyToolbar
          actions={props.actions}
          details={props.details}
          center={props.center}
          sticky={props.sticky ?? true}
          className={props.className}
        />
      </>
    );
  }

  return heading;
};

const PageHeaderWithRouter: React.FC<PageHeaderProps> = (props) => {
  const location = useLocation();
  return <PageHeaderView {...props} focused={isFocusedChromePath(location.pathname)} />;
};

export const PageHeader: React.FC<PageHeaderProps> = (props) => {
  const inRouter = useInRouterContext();
  if (!inRouter) return <PageHeaderView {...props} focused={false} />;
  return <PageHeaderWithRouter {...props} />;
};

export default PageHeader;
