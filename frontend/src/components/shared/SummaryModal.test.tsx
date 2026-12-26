import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Activity } from 'lucide-react';
import { SummaryModal } from './SummaryModal';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

function renderModal(description: string, onClose = vi.fn()) {
  render(
    <SummaryModal
      isOpen
      onClose={onClose}
      title="Clinical event"
      type="event"
      icon={Activity}
      description={description}
    />,
  );
  return onClose;
}

describe('SummaryModal rich description', () => {
  it('renders stored HTML descriptions safely instead of literal tags', () => {
    renderModal('<p>Started after <strong>lunch</strong>.</p><script>alert(1)</script>');
    expect(screen.getByText(/Started after/)).toBeInTheDocument();
    expect(document.body.querySelector('strong')).toHaveTextContent('lunch');
    expect(screen.queryByText(/<p>/)).not.toBeInTheDocument();
    expect(document.body.querySelector('script')).toBeNull();
  });

  it('renders Markdown descriptions as formatted prose', () => {
    renderModal('**Mild** findings');
    expect(document.body.querySelector('strong')).toHaveTextContent('Mild');
    expect(screen.queryByText(/\*\*Mild\*\*/)).not.toBeInTheDocument();
  });

  it('uses the top modal layer with accessible dialog semantics and Escape handling', () => {
    const onClose = renderModal('Plain description');
    const dialog = screen.getByRole('dialog', { name: 'Clinical event' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAttribute('data-layer', 'modal');

    const overlay = screen.getByTestId('summary-modal-overlay');
    expect(overlay).toHaveClass('z-modal');
    expect(overlay).toHaveAttribute('data-layer', 'modal');
    expect(overlay).toHaveClass('fixed', 'inset-0');

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
