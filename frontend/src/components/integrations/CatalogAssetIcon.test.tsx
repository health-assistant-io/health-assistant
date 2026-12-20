import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import CatalogAssetIcon, { clearCatalogAssetCache } from './CatalogAssetIcon';
import { integrationService } from '../../services/integrationService';

vi.mock('../../services/integrationService', () => ({
  integrationService: {
    getCatalogAsset: vi.fn(),
  },
}));

describe('CatalogAssetIcon — shared asset promise cache and fallback', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clearCatalogAssetCache();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('fetches a shared asset id once and revokes each component object URL on unmount', async () => {
    const blob = new Blob(['png'], { type: 'image/png' });
    vi.mocked(integrationService.getCatalogAsset).mockResolvedValue(blob);
    const createObjectURL = vi.fn(() => 'blob:cached-icon');
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, 'revokeObjectURL', { value: revokeObjectURL, configurable: true });

    const view = render(
      <div>
        <CatalogAssetIcon assetId="withings" />
        <CatalogAssetIcon assetId="withings" />
      </div>,
    );
    await waitFor(() => {
      const icons = screen.getAllByTestId('catalog-asset-icon');
      expect(icons.every((icon) => icon.getAttribute('data-asset-state') === 'loaded')).toBe(true);
    });
    expect(integrationService.getCatalogAsset).toHaveBeenCalledTimes(1);
    expect(integrationService.getCatalogAsset).toHaveBeenCalledWith('withings');
    expect(createObjectURL).toHaveBeenCalledTimes(2);
    view.unmount();
    expect(revokeObjectURL).toHaveBeenCalledTimes(2);
  });

  it('never fetches URL-shaped ids and falls back when an asset is missing', async () => {
    vi.mocked(integrationService.getCatalogAsset).mockRejectedValue(new Error('404'));
    render(
      <div>
        <CatalogAssetIcon assetId="https://evil.example/icon.png" />
        <CatalogAssetIcon assetId="missing-asset" />
      </div>,
    );
    await waitFor(() => {
      const icons = screen.getAllByTestId('catalog-asset-icon');
      expect(icons.every((icon) => icon.getAttribute('data-asset-state') === 'fallback')).toBe(true);
    });
    expect(integrationService.getCatalogAsset).toHaveBeenCalledTimes(1);
    expect(integrationService.getCatalogAsset).toHaveBeenCalledWith('missing-asset');
  });
});
