import { useTranslation } from 'react-i18next';
import { useLocation, useNavigate } from 'react-router-dom';
import { Building2, Globe, LayoutDashboard, UserCircle, type LucideIcon } from 'lucide-react';
import { useAuthStore } from '../../store/slices/authSlice';
import { getLayerTarget, layerForPath, type NavigationLayer } from '../../config/focusedNav';

interface LayerOption {
  id: NavigationLayer;
  icon: LucideIcon;
  labelKey: string;
  fallback: string;
}

const ALL_LAYERS: LayerOption[] = [
  { id: 'app', icon: LayoutDashboard, labelKey: 'nav.layer_app', fallback: 'App' },
  { id: 'user-settings', icon: UserCircle, labelKey: 'settings.user_header', fallback: 'My Settings' },
  { id: 'tenant-settings', icon: Building2, labelKey: 'settings.tenant_title', fallback: 'Tenant Settings' },
  { id: 'system-settings', icon: Globe, labelKey: 'settings.system_title', fallback: 'System Settings' },
];

/**
 * Compact layer switcher shown in the focused chrome: jump between the main
 * app, My Settings, Tenant Settings and System Settings directly. Each layer
 * remembers its own last visited route.
 */
export function LayerSwitcher() {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const role = useAuthStore((s) => s.user?.role);
  const current = layerForPath(pathname);

  const layers = ALL_LAYERS.filter((layer) => {
    if (layer.id === 'tenant-settings') {
      return role === 'SYSTEM_ADMIN' || role === 'ADMIN' || role === 'MANAGER';
    }
    if (layer.id === 'system-settings') return role === 'SYSTEM_ADMIN';
    return true;
  });

  return (
    <nav
      aria-label={t('nav.layer_switcher', 'Navigation layers')}
      className="flex shrink-0 items-center gap-0.5 rounded-lg border border-gray-200 dark:border-dark-border bg-gray-50 dark:bg-dark-bg p-0.5"
    >
      {layers.map((layer) => {
        const Icon = layer.icon;
        const active = current === layer.id;
        const label = t(layer.labelKey, layer.fallback);
        return (
          <button
            key={layer.id}
            type="button"
            aria-label={label}
            aria-current={active ? 'page' : undefined}
            title={label}
            onClick={() => {
              if (!active) navigate(getLayerTarget(layer.id));
            }}
            className={`inline-flex items-center gap-1.5 rounded-md px-1.5 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--as-focus-ring)] xl:px-2 ${
              active
                ? 'bg-white dark:bg-dark-surface text-brand-navy dark:text-dark-text shadow-xs'
                : 'text-muted-fg dark:text-dark-muted hover:text-gray-800 dark:hover:text-dark-text'
            }`}
          >
            <Icon className="w-3.5 h-3.5 shrink-0" aria-hidden />
            <span className="hidden xl:inline">{label}</span>
          </button>
        );
      })}
    </nav>
  );
}

export default LayerSwitcher;
