import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { LoadingState } from '../../components/ui/LoadingState';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

describe('LoadingState', () => {
  it('renders a layout-stable skeleton instead of a blank section', () => {
    const { container } = render(<LoadingState variant="section" message="Loading record" />);

    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-busy', 'true');
    expect(status).toHaveAttribute('aria-label', 'Loading record');
    expect(screen.getByText('Loading record')).toHaveClass('sr-only');

    const skeleton = container.querySelector('[data-loading-state="true"] [aria-hidden="true"]');
    expect(skeleton).toBeTruthy();
    expect(skeleton?.className).toContain('animate-pulse');
    expect(container.querySelector('.animate-spin')).toBeNull();
  });

  it('keeps compact inline spinner for local refreshes', () => {
    const { container } = render(<LoadingState variant="inline" message="Syncing" />);
    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true');
    expect(container.querySelector('.animate-spin-slow')).toBeTruthy();
  });
});
