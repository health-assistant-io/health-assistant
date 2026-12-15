import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) =>
      typeof fallback === 'string' ? fallback : key,
  }),
}));

vi.mock('../TaskLogViewer', () => ({
  TaskLogViewer: () => null,
}));

import { TaskProgressIndicator } from '../TaskProgressIndicator';

describe('TaskProgressIndicator', () => {
  it('treats blocked_injection as blocked, not as an in-progress extraction', () => {
    render(<TaskProgressIndicator examinationStatus="blocked_injection" />);

    expect(
      screen.getByText('examination_detail.extraction.blocked_title'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('examination_detail.extraction.blocked_short'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/in progress/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/pipeline is running/i)).not.toBeInTheDocument();
  });
});
