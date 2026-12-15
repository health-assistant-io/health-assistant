/**
 * CodeBadge — a compact coded-identifier display: a monospace code, a tiny
 * uppercase system badge, an optional external-lookup link, and a copy button.
 *
 * Replaces the raw string dump of `code` + `coding_system` in detail views.
 * Label, colour and lookup URL come from the coding-system display registry
 * (`src/lib/codingSystems.ts`), which mirrors the backend registry; adding a
 * system is a registry row, not a new union member here. Unknown systems
 * render the code without a badge or link.
 *
 * Clickability: the external link is a real `<a target="_blank">` with
 * `rel="noopener noreferrer"` so Cmd/Ctrl-click opens a new tab. The copy
 * button uses {@link CopyButton}. Both are keyboard-focusable.
 */
import React from 'react';
import { ExternalLink } from 'lucide-react';
import { CopyButton } from './CopyButton';
import { getCodingSystem, lookupHrefFor } from '../../lib/codingSystems';

interface CodeBadgeProps {
  code: string | null | undefined;
  /** A registry id (`loinc`, `mondo`, …) or its FHIR `system` URI. */
  system?: string | null;
  /** Override or supply an external link when a system has no default
   *  resolver. A function receives the code; a string is used as-is. */
  lookupHref?: string | ((code: string) => string);
  /** Show the copy affordance (default true). */
  copyable?: boolean;
  /** Hide the system badge label (default false). */
  hideSystemBadge?: boolean;
  className?: string;
}

export const CodeBadge: React.FC<CodeBadgeProps> = ({
  code,
  system,
  lookupHref,
  copyable = true,
  hideSystemBadge = false,
  className = '',
}) => {
  const codeStr = code ? String(code).trim() : '';
  if (!codeStr) {
    return <span className={`text-gray-400 ${className}`}>—</span>;
  }

  const def = getCodingSystem(system);
  const isCustom = def?.id === 'custom' || def?.id === 'custom-state';
  const sysLabel = def && !isCustom ? def.label : '';
  const resolver =
    typeof lookupHref === 'function'
      ? lookupHref
      : typeof lookupHref === 'string'
        ? () => lookupHref
        : def
          ? (c: string) => lookupHrefFor(def, c)
          : undefined;
  const href = resolver ? resolver(codeStr) : null;

  return (
    <span className={`inline-flex items-center gap-1.5 ${className}`}>
      {def && sysLabel && !hideSystemBadge && (
        <span className="inline-flex items-center gap-1">
          <span
            className="h-1.5 w-1.5 rounded-full"
            style={{ backgroundColor: def.colour }}
            aria-hidden
          />
          <span
            className="text-[9px] font-bold uppercase tracking-wider text-gray-500 dark:text-gray-400"
            aria-hidden
          >
            {sysLabel}
          </span>
        </span>
      )}
      <span className="font-mono text-xs bg-gray-100 dark:bg-gray-700 text-gray-800 dark:text-gray-100 px-1.5 py-0.5 rounded-sm">
        {codeStr}
      </span>
      {href && (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center text-gray-400 hover:text-blue-600 dark:hover:text-blue-400 transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-blue-500 rounded-sm"
          aria-label={`${sysLabel || 'Code'} ${codeStr}, opens external`}
          title={`${sysLabel || 'Code'} ${codeStr} — opens external reference`}
        >
          <ExternalLink className="w-3.5 h-3.5" aria-hidden />
        </a>
      )}
      {copyable && <CopyButton value={codeStr} size={13} />}
    </span>
  );
};

export default CodeBadge;
