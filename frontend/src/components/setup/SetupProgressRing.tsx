import React from 'react';

interface SetupProgressRingProps {
  /** Progress value, 0.0–1.0. */
  value: number;
  /** Diameter in px. */
  size?: number;
  /** Stroke width in px. */
  stroke?: number;
  /** Optional center label override (defaults to the percentage). */
  label?: string;
  /** Accessible name for the progressbar (defaults to the percentage label). */
  ariaLabel?: string;
  className?: string;
}

/**
 * Circular SVG progress ring for the setup wizard.
 *
 * Renders the mandatory-completion ratio (`SetupChecklist.completion`) as
 * an indigo arc on a slate track, with the percentage in the centre.
 * Reused by the wizard header, the PatientDetail completion card, and the
 * header role-completion badge.
 *
 * Pure presentational — no data fetching, no i18n (the caller localises
 * `label` if it overrides the default percentage).
 */
export const SetupProgressRing: React.FC<SetupProgressRingProps> = ({
  value,
  size = 64,
  stroke = 6,
  label,
  ariaLabel,
  className = '',
}) => {
  const ratio = Math.max(0, Math.min(1, value));
  const radius = (size - stroke) / 2;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - ratio);
  const pct = Math.round(ratio * 100);
  const done = ratio >= 1;
  const center = size / 2;
  const display = label ?? `${pct}%`;

  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
      aria-label={ariaLabel ?? display}
      className={`relative inline-flex shrink-0 items-center justify-center ${className}`}
      style={{ width: size, height: size }}
    >
      <svg width={size} height={size} className="-rotate-90" aria-hidden="true">
        <circle
          cx={center}
          cy={center}
          r={radius}
          fill="none"
          strokeWidth={stroke}
          className="text-gray-200 dark:text-dark-border"
          stroke="currentColor"
        />
        <circle
          cx={center}
          cy={center}
          r={radius}
          fill="none"
          strokeWidth={stroke}
          strokeDasharray={circumference}
          strokeDashoffset={offset}
          strokeLinecap="round"
          className={done ? 'text-green-700 dark:text-green-400' : 'text-blue-600'}
          stroke="currentColor"
          style={{ transition: 'stroke-dashoffset 0.4s ease' }}
        />
      </svg>
      <span
        aria-hidden="true"
        className="absolute text-[11px] font-bold text-brand-navy tabular-nums dark:text-dark-text"
        style={{ fontSize: Math.max(10, size / 5) }}
      >
        {display}
      </span>
    </div>
  );
};

export default SetupProgressRing;
