import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ListSurface } from '../../components/shared/ListSurface';
import { ListRow } from '../../components/shared/ListRow';
import { DocumentCard } from '../../components/documents/DocumentCard';
import { ClinicalEventCard } from '../../components/events/ClinicalEventCard';
import { ExaminationCard } from '../../components/examinations/ExaminationCard';

vi.mock('react-i18next', () => {
  const t = (key: string, fallback?: unknown, vars?: Record<string, unknown>) => {
    if (typeof fallback === 'string') return fallback.replace(/\{\{(\w+)\}\}/g, (_, k) => String(vars?.[k] ?? ''));
    const last = String(key).split('.').pop() ?? key;
    if (last === 'clinical_examination') return 'Clinical Examination';
    return last.replace(/_/g, ' ');
  };
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('../../components/events/AssociatedEvents', () => ({
  AssociatedEvents: () => null,
}));
vi.mock('../../components/ui/TaskProgressIndicator', () => ({
  TaskProgressIndicator: () => null,
}));
vi.mock('../../components/ui/DynamicIcon', () => ({
  DynamicIcon: () => null,
}));

describe('full-width list surfaces', () => {
  it('uses one divider-separated surface and no per-row card chrome', () => {
    const { container } = render(
      <ListSurface>
        <ListRow isSelected={false} onClick={() => {}}>Row one</ListRow>
        <ListRow isSelected>Row two</ListRow>
      </ListSurface>,
    );
    const surface = container.querySelector('[data-list-surface="rows"]');
    expect(surface).toBeTruthy();
    expect(surface).toHaveClass('w-full', 'divide-y');
    const rows = container.querySelectorAll('[data-list-row="true"]');
    expect(rows).toHaveLength(2);
    expect(rows[0]).not.toHaveClass('rounded-2xl');
    expect(rows[0]).not.toHaveClass('shadow-md');
    expect(rows[0]).toHaveClass('w-full');
  });

  it('activates a row with Enter/Space for keyboard users', () => {
    const onClick = vi.fn();
    render(<ListSurface><ListRow onClick={onClick}>Row</ListRow></ListSurface>);
    const row = screen.getByText('Row').closest('li')!;
    fireEvent.keyDown(row, { key: 'Enter' });
    fireEvent.keyDown(row, { key: ' ' });
    expect(onClick).toHaveBeenCalledTimes(2);
  });

  it('renders DocumentCard list mode as an integrated full-width row', () => {
    const { container } = render(
      <ListSurface>
        <DocumentCard
          doc={{ id: 'd1', filename: 'blood-panel.pdf', created_at: '2026-06-15T10:00:00Z', status: 'ready' }}
          viewMode="list"
          isSelected={false}
          onClick={() => {}}
          category="Lab"
        />
      </ListSurface>,
    );
    expect(container.querySelector('[data-list-surface="rows"]')).toBeTruthy();
    const row = container.querySelector('[data-list-row="true"]');
    expect(row).toBeTruthy();
    expect(row).not.toHaveClass('rounded-2xl');
    expect(screen.getByText('blood-panel.pdf')).toBeInTheDocument();
  });

  it('renders ClinicalEventCard row variant as a full-width row', () => {
    const { container } = render(
      <MemoryRouter>
        <ListSurface>
          <ClinicalEventCard
            event={{
              id: 'e1',
              title: 'Migraine episode',
              description: 'Started after lunch',
              status: 'active',
              onset_date: '2026-06-15',
              type_details: { name: 'Neurological', slug: 'neuro', color: '#6366f1' },
            } as never}
            variant="row"
            onClick={() => {}}
          />
        </ListSurface>
      </MemoryRouter>,
    );
    const row = container.querySelector('[data-list-row="true"]');
    expect(row).toBeTruthy();
    expect(row).not.toHaveClass('rounded-2xl');
    expect(screen.getByText('Migraine episode')).toBeInTheDocument();
  });

  it('renders ExaminationCard row variant as a full-width row', () => {
    const { container } = render(
      <MemoryRouter>
        <ListSurface>
          <ExaminationCard
            examination={{
              id: 'exam1',
              patient_id: 'p1',
              examination_date: '2026-06-15T10:00:00Z',
              notes: 'Routine checkup',
              category: 'General',
            } as never}
            variant="row"
            onClick={() => {}}
          />
        </ListSurface>
      </MemoryRouter>,
    );
    const row = container.querySelector('[data-list-row="true"]');
    expect(row).toBeTruthy();
    expect(row).not.toHaveClass('rounded-2xl');
    expect(screen.getByText('Clinical Examination')).toBeInTheDocument();
  });

  it('keeps list-mode containers wired to ListSurface on the named routes', async () => {
    const fs = await import('node:fs');
    const path = await import('node:path');
    const root = path.resolve(process.cwd(), 'src/pages');
    const pages = [
      ['Examinations/ExaminationList.tsx', "variant=\"row\"", '<ListSurface>'],
      ['Documents/DocumentList.tsx', 'renderDocumentCard(doc, \'list\')', '<ListSurface>'],
      ['Events/ClinicalEventList.tsx', "variant=\"row\"", '<ListSurface>'],
      ['Medications/MedicationList.tsx', '<ListSurface>', '<ListRow'],
      ['Allergies/AllergyList.tsx', '<ListSurface>', '<ListRow'],
      ['Vaccinations/VaccinationList.tsx', '<ListSurface>', '<ListRow'],
    ] as const;
    for (const [file, a, b] of pages) {
      const text = fs.readFileSync(path.join(root, file), 'utf8');
      expect(text, `${file} missing ${a}`).toContain(a);
      expect(text, `${file} missing ${b}`).toContain(b);
      expect(text, `${file} still renders card stack`).not.toContain('flex flex-col space-y-4');
    }
  });
});
