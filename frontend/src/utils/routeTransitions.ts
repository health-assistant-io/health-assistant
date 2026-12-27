/**
 * Route keys that stay stable across in-page tab navigation.
 *
 * Detail pages mirror their active tab into the URL (`/…/:id/:tab`). Those
 * path changes are not page transitions: the route component must stay mounted
 * and the layout must keep its scroll position. Collapse them to the page key
 * so the shell only resets/re-renders when the user actually moves to another
 * page or record.
 */
export function routeContentKey(pathname: string): string {
  const normalized = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;

  const biomarker = normalized.match(/^(\/biomarkers\/details\/[^/]+)(?:\/[^/]+)?$/);
  if (biomarker) return biomarker[1];

  const examination = normalized.match(
    /^(\/examinations\/[^/]+)\/(?:overview|biomarkers|imaging|documents)$/,
  );
  if (examination) return examination[1];

  const patient = normalized.match(/^(\/patients\/[^/]+)\/(?:overview|access)$/);
  if (patient) return patient[1];

  const notifications = normalized.match(
    /^(\/notifications)\/(?:inbox|all|rules|triggers|admin)$/,
  );
  if (notifications) return notifications[1];

  const ai = normalized.match(/^(\/ai-assistant)(?:\/[^/]+)?$/);
  if (ai) return ai[1];

  const anatomy = normalized.match(/^(\/anatomy)(?:\/[^/]+)?$/);
  if (anatomy) return anatomy[1];

  return normalized;
}
