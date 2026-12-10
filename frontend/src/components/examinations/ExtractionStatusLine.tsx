import { AlertTriangle, BookOpen, Info } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const EXTRACTION_GAPS_URL = 'https://health-assistant.io/docs/extraction-gaps';

interface ExtractionStatusLineProps {
  status?: string | null;
}

/**
 * One-line extraction status/limitations hint for the examination detail.
 *
 * A blocked run is surfaced as a plain badge with a short reason — never as a
 * review queue, and never with accept/reject actions. A normal run only gets a
 * quiet link to the documented pipeline limitations.
 */
export function ExtractionStatusLine({ status }: ExtractionStatusLineProps) {
  const { t } = useTranslation();
  const isBlocked = status === 'blocked_injection';

  if (isBlocked) {
    return (
      <div
        role="status"
        className="mb-6 flex flex-col gap-2 rounded-2xl border border-red-200 bg-red-50 px-5 py-4 text-red-800 dark:border-red-900/40 dark:bg-red-900/20 dark:text-red-200 sm:flex-row sm:items-start sm:justify-between"
      >
        <div className="flex items-start gap-3">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
          <div>
            <p className="text-sm font-bold">{t('examination_detail.extraction.blocked_title')}</p>
            <p className="text-xs">{t('examination_detail.extraction.blocked_body')}</p>
          </div>
        </div>
        <a
          href={EXTRACTION_GAPS_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex shrink-0 items-center gap-1 text-xs font-bold underline underline-offset-2 hover:no-underline"
        >
          <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
          {t('examination_detail.extraction.blocked_link')}
        </a>
      </div>
    );
  }

  return (
    <div className="mb-6 flex items-center gap-2 text-xs text-gray-500 dark:text-dark-muted">
      <Info className="h-3.5 w-3.5" aria-hidden="true" />
      <a
        href={EXTRACTION_GAPS_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="font-semibold underline underline-offset-2 hover:text-blue-600 hover:no-underline dark:hover:text-blue-400"
      >
        {t('examination_detail.extraction.how_it_works')}
      </a>
    </div>
  );
}
