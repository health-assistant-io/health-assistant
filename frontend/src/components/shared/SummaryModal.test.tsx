import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Activity } from 'lucide-react';
import { SummaryModal } from './SummaryModal';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

function renderModal(description: string) {
  return render(
    <SummaryModal
      isOpen
      onClose={vi.fn()}
      title="Clinical event"
      type="event"
      icon={Activity}
      description={description}
    />,
  );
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
});
