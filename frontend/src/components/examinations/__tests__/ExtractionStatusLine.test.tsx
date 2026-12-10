import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) =>
      typeof fallback === 'string' ? fallback : key,
  }),
}));

import { ExtractionStatusLine } from '../ExtractionStatusLine';

const DOCS_URL = 'https://health-assistant.io/docs/extraction-gaps';

describe('ExtractionStatusLine (examination detail)', () => {
  it('renders a clear blocked badge for blocked_injection, with no review controls', () => {
    render(<ExtractionStatusLine status="blocked_injection" />);

    expect(
      screen.getByText('examination_detail.extraction.blocked_title'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('examination_detail.extraction.blocked_body'),
    ).toBeInTheDocument();

    const link = screen.getByRole('link');
    expect(link).toHaveAttribute('href', DOCS_URL);
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));

    // Defect fix only: no queue, no accept/reject surface.
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByText(/accept/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/reject/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
  });

  it('renders the how-extraction-works link for a normal extraction', () => {
    render(<ExtractionStatusLine status="completed" />);

    const link = screen.getByRole('link', {
      name: 'examination_detail.extraction.how_it_works',
    });
    expect(link).toHaveAttribute('href', DOCS_URL);
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'));

    expect(
      screen.queryByText('examination_detail.extraction.blocked_title'),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('still offers the limitations link before any extraction has run', () => {
    render(<ExtractionStatusLine status={undefined} />);

    expect(
      screen.getByRole('link', {
        name: 'examination_detail.extraction.how_it_works',
      }),
    ).toHaveAttribute('href', DOCS_URL);
  });
});
