import React, { useEffect, useState } from 'react';
import { Plug } from 'lucide-react';
import { integrationService } from '../../services/integrationService';

const ASSET_ID_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

interface Props {
  assetId?: string | null;
  className?: string;
  iconClassName?: string;
}

/**
 * Bundled catalog icon by asset id (ADR-0089 §7). Never accepts a URL: ids
 * outside the manifest slug grammar are ignored, and a failed/missing asset
 * renders the bundled fallback icon so the layout never shifts.
 */
const CatalogAssetIcon: React.FC<Props> = ({ assetId, className = 'h-10 w-10', iconClassName = 'h-5 w-5' }) => {
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const validId = typeof assetId === 'string' && ASSET_ID_RE.test(assetId) ? assetId : null;

  useEffect(() => {
    setObjectUrl(null);
    if (!validId) return;
    let cancelled = false;
    let created: string | null = null;
    integrationService
      .getCatalogAsset(validId)
      .then((blob) => {
        if (cancelled) return;
        if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function' && blob) {
          created = URL.createObjectURL(blob);
          setObjectUrl(created);
        }
      })
      .catch(() => {
        if (!cancelled) setObjectUrl(null);
      });
    return () => {
      cancelled = true;
      if (created && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(created);
      }
    };
  }, [validId]);

  return (
    <span
      data-testid="catalog-asset-icon"
      data-asset-state={objectUrl ? 'loaded' : 'fallback'}
      className={`${className} flex shrink-0 items-center justify-center overflow-hidden rounded-xl bg-blue-50 text-blue-600 dark:bg-blue-900/30 dark:text-blue-400`}
    >
      {objectUrl ? (
        <img src={objectUrl} alt="" aria-hidden="true" className="h-full w-full object-contain" />
      ) : (
        <Plug className={iconClassName} aria-hidden="true" />
      )}
    </span>
  );
};

export default CatalogAssetIcon;
