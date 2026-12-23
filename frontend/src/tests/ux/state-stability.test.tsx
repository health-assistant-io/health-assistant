import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { AsyncState } from '../../components/shared/AsyncState';

const labels = {
  loadingLabel: 'Loading examinations',
  emptyTitle: 'No examinations',
  emptyDescription: 'Add the first record.',
  errorMessage: 'Could not load examinations',
  retryLabel: 'Retry',
};

describe('layout-stable async state', () => {
  it('renders geometry-stable skeleton rows and announces loading', () => {
    const { container } = render(<AsyncState state="loading" rows={3} {...labels} />);
    expect(container.querySelector('[data-async-state="loading"]')).toHaveAttribute('aria-busy', 'true');
    expect(container.querySelectorAll('[data-skeleton-row="true"]')).toHaveLength(3);
    expect(screen.getByRole('status')).toHaveTextContent('Loading examinations');
  });

  it('renders in-place error with retry without blanking siblings', () => {
    const onRetry = vi.fn();
    render(<AsyncState state="error" onRetry={onRetry} {...labels} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load examinations');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('renders empty state with next step and returns children on success', () => {
    const { rerender } = render(<AsyncState state="empty" {...labels} emptyAction={<button>Add</button>} />);
    expect(screen.getByText('No examinations')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add' })).toBeInTheDocument();
    rerender(<AsyncState state="success" {...labels}><div>Last good list</div></AsyncState>);
    expect(screen.getByText('Last good list')).toBeInTheDocument();
  });
});
