import React from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowUpCircle, ArrowDownCircle, CheckCircle2 } from 'lucide-react';

interface BiomarkerStatusIndicatorProps {
  interpretation: string;
  compact?: boolean;
  className?: string;
}

export const BiomarkerStatusIndicator: React.FC<BiomarkerStatusIndicatorProps> = ({ 
  interpretation, 
  compact = false,
  className = ''
}) => {
  const { t } = useTranslation();
  const status = (interpretation || '').toLowerCase().trim();
  const isHigh = status.includes('high') || status === 'h';
  const isLow = status.includes('low') || status === 'l';
  const isEmpty = !status || status === 'empty' || status === 'no data' || status === 'unknown' || status === '--';

  if (isEmpty) {
    return (
      <div className={`flex flex-col items-end shrink-0 ${className}`}>
        <span className={`rounded-full border border-gray-200 bg-gray-100 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-gray-600 dark:border-dark-border dark:bg-dark-bg dark:text-dark-muted ${compact ? '' : 'px-2.5 py-1'}`}>
          {t('common.no_data')}
        </span>
      </div>
    );
  }

  if (isHigh) {
    return (
      <div className={`flex flex-col items-end shrink-0 ${className}`}>
        <div className={`${compact ? 'p-1.5' : 'p-2'} bg-red-50 dark:bg-red-900/20 rounded-2xl shadow-inner animate-pulse`}>
          <ArrowUpCircle className={`${compact ? 'w-5 h-5' : 'w-6 h-6'} text-red-700 dark:text-red-400 shadow-[0_0_12px_rgba(239,68,68,0.3)]`} />
        </div>
        <span className="mt-1 text-[8px] font-black uppercase tracking-tighter text-red-700 dark:text-red-400">
          {interpretation}
        </span>
      </div>
    );
  }

  if (isLow) {
    return (
      <div className={`flex flex-col items-end shrink-0 ${className}`}>
        <div className={`${compact ? 'p-1.5' : 'p-2'} bg-blue-50 dark:bg-blue-900/20 rounded-2xl shadow-inner animate-pulse`}>
          <ArrowDownCircle className={`${compact ? 'w-5 h-5' : 'w-6 h-6'} text-blue-600 shadow-[0_0_12px_rgba(59,130,246,0.3)]`} />
        </div>
        <span className="mt-1 text-[8px] font-black uppercase tracking-tighter text-blue-600">
          {interpretation}
        </span>
      </div>
    );
  }

  return (
    <div className={`flex flex-col items-end shrink-0 ${className}`}>
      <div className={`${compact ? 'p-1.5' : 'p-2'} bg-green-50/30 dark:bg-green-900/10 rounded-2xl`}>
        <CheckCircle2 className={`${compact ? 'w-5 h-5' : 'w-6 h-6'} text-green-300 dark:text-green-800/40`} />
      </div>
      <span className="mt-1 text-[8px] font-black uppercase tracking-tighter text-muted-fg">
        {interpretation}
      </span>
    </div>
  );
};
