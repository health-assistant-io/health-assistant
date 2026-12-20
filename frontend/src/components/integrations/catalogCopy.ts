import type {
  CatalogDisplay,
  CatalogDeviceRoute,
  CatalogIntegrationEntry,
  CatalogLink,
} from '../../services/integrationService';

export interface Translate {
  (
    key: string,
    defaultValue?: string,
    options?: Record<string, unknown>,
  ): string;
  (key: string, options?: Record<string, unknown>): string;
}

/**
 * Wrap a raw i18next translator so a missing catalogue entry or a blank
 * result always falls back to the host English default — never the raw key,
 * never blank, never a thrown exception.
 */
export function makeTranslate(raw: unknown): Translate {
  const translate = (
    key: string,
    second?: string | Record<string, unknown>,
    third?: Record<string, unknown>,
  ): string => {
    const hasDefault = typeof second === 'string';
    const defaultValue = hasDefault ? second : undefined;
    const options = hasDefault ? third : second;
    try {
      const fn = raw as (
        k: string,
        d?: string | Record<string, unknown>,
        o?: Record<string, unknown>,
      ) => unknown;
      if (typeof fn === 'function') {
        const result = hasDefault
          ? fn(key, defaultValue, options)
          : fn(key, options);
        if (typeof result === 'string' && result.trim().length > 0 && result !== key) {
          return result;
        }
      }
    } catch {
      // fall through to the English default
    }
    return defaultValue ?? key;
  };
  return translate as Translate;
}

/** Own-property dictionary lookup; prototype keys (constructor/__proto__) miss. */
export function ownLookup<T>(
  dict: Record<string, T>,
  key: string | null | undefined,
): T | undefined {
  if (typeof key !== 'string') return undefined;
  return Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : undefined;
}

// --- Reason keys (ADR-0089 §6: known-key host dictionary + generic fallback) ---

const REASON_COPY: Record<string, { key: string; fallback: string }> = {
  revoked: {
    key: 'integrationCatalog.reasons.revoked',
    fallback: 'This integration has been revoked and can no longer be enabled.',
  },
  incompatible: {
    key: 'integrationCatalog.reasons.incompatible',
    fallback: 'This integration is incompatible with this server version.',
  },
  catalog_stale: {
    key: 'integrationCatalog.reasons.catalog_stale',
    fallback: 'The catalog information is out of date.',
  },
  catalog_entry_mismatch: {
    key: 'integrationCatalog.reasons.catalog_entry_mismatch',
    fallback: 'The catalog entry did not match the bundled integration.',
  },
  consent_required: {
    key: 'integrationCatalog.reasons.consent_required',
    fallback: 'Grant all required permissions before enabling this integration.',
  },
  security_revoked: {
    key: 'integrationCatalog.reasons.security_revoked',
    fallback: 'This integration was revoked for security reasons.',
  },
  integration_revoked: {
    key: 'integrationCatalog.reasons.integration_revoked',
    fallback: 'This integration has been revoked.',
  },
  integration_planned: {
    key: 'integrationCatalog.reasons.integration_planned',
    fallback: 'This integration is planned and not available yet.',
  },
  integration_not_bundled: {
    key: 'integrationCatalog.reasons.integration_not_bundled',
    fallback: 'This integration is not bundled with this server.',
  },
  catalog_unavailable: {
    key: 'integrationCatalog.reasons.catalog_unavailable',
    fallback: 'The official integration catalog is unavailable.',
  },
  invalid: {
    key: 'integrationCatalog.reasons.invalid',
    fallback: 'The request was not valid.',
  },
  unsupported: {
    key: 'integrationCatalog.reasons.unsupported',
    fallback: 'This integration is not supported by this server.',
  },
};

const REASON_FALLBACK_KEY = 'integrationCatalog.reasons.unavailable';
const REASON_FALLBACK_EN = 'This integration is unavailable';

/**
 * Resolve a backend reasonKey through the bundled host dictionary. Unknown or
 * missing keys render the generic English fallback — never the raw key.
 */
export function reasonMessage(reasonKey: string | null | undefined, t: Translate): string {
  const known = ownLookup(REASON_COPY, reasonKey);
  if (known) return t(known.key, known.fallback);
  return t(REASON_FALLBACK_KEY, REASON_FALLBACK_EN);
}

export function isKnownReasonKey(reasonKey: string | null | undefined): boolean {
  return ownLookup(REASON_COPY, reasonKey) !== undefined;
}

// --- Capability copy (bundled host dictionary keyed by bundled capability id) ---

interface CopyEntry {
  key: string;
  fallback: string;
}

interface CapabilityCopy {
  labelKey: string;
  descriptionKey: string;
  label: string;
  description: string;
}

const CAPABILITY_COPY: Record<string, CapabilityCopy> = {
  net: {
    labelKey: 'integrationCatalog.capabilityCopy.net.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.net.description',
    label: 'Internet access',
    description: 'Connects to external servers on the internet.',
  },
  'fs-read': {
    labelKey: 'integrationCatalog.capabilityCopy.fsRead.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.fsRead.description',
    label: 'Read stored files',
    description: 'Reads files you have stored in Health Assistant.',
  },
  'fs-write-quarantine': {
    labelKey: 'integrationCatalog.capabilityCopy.fsWriteQuarantine.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.fsWriteQuarantine.description',
    label: 'Save quarantined files',
    description: 'Saves files into a quarantined area for review.',
  },
  'fs-write-mutate': {
    labelKey: 'integrationCatalog.capabilityCopy.fsWriteMutate.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.fsWriteMutate.description',
    label: 'Change stored files',
    description: 'Creates or changes files in your Health Assistant storage.',
  },
  secrets: {
    labelKey: 'integrationCatalog.capabilityCopy.secrets.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.secrets.description',
    label: 'Store credentials',
    description: 'Stores API keys or tokens encrypted for this integration.',
  },
  'chat-tools': {
    labelKey: 'integrationCatalog.capabilityCopy.chatTools.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.chatTools.description',
    label: 'Chat tools',
    description: 'Adds tools the assistant can use during chat.',
  },
  decision: {
    labelKey: 'integrationCatalog.capabilityCopy.decision.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.decision.description',
    label: 'Decision proposals',
    description: 'Suggests decisions that you must confirm.',
  },
  llm: {
    labelKey: 'integrationCatalog.capabilityCopy.llm.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.llm.description',
    label: 'AI model calls',
    description: 'Sends content to an AI model to extract or summarize information.',
  },
  run: {
    labelKey: 'integrationCatalog.capabilityCopy.run.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.run.description',
    label: 'Run code',
    description: 'Runs extension code in the extension runtime.',
  },
  report: {
    labelKey: 'integrationCatalog.capabilityCopy.report.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.report.description',
    label: 'Reports',
    description: 'Produces structured reports from your data.',
  },
  propose: {
    labelKey: 'integrationCatalog.capabilityCopy.propose.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.propose.description',
    label: 'Change proposals',
    description: 'Proposes record changes that you must review.',
  },
  notify: {
    labelKey: 'integrationCatalog.capabilityCopy.notify.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.notify.description',
    label: 'Notifications',
    description: 'Sends notifications to you.',
  },
  push: {
    labelKey: 'integrationCatalog.capabilityCopy.push.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.push.description',
    label: 'Send data out',
    description: 'Pushes data to an external service.',
  },
  state: {
    labelKey: 'integrationCatalog.capabilityCopy.state.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.state.description',
    label: 'Integration state',
    description: 'Keeps its own state between syncs.',
  },
  'ui:panel': {
    labelKey: 'integrationCatalog.capabilityCopy.uiPanel.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.uiPanel.description',
    label: 'Panel UI',
    description: 'Shows its own panel in the interface.',
  },
  'ui:page': {
    labelKey: 'integrationCatalog.capabilityCopy.uiPage.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.uiPage.description',
    label: 'Page UI',
    description: 'Adds its own page to the interface.',
  },
  'ui:window': {
    labelKey: 'integrationCatalog.capabilityCopy.uiWindow.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.uiWindow.description',
    label: 'Window UI',
    description: 'Opens its own window in the interface.',
  },
  'ui:chat-card': {
    labelKey: 'integrationCatalog.capabilityCopy.uiChatCard.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.uiChatCard.description',
    label: 'Chat cards',
    description: 'Shows cards inside the chat.',
  },
  'ui:settings': {
    labelKey: 'integrationCatalog.capabilityCopy.uiSettings.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.uiSettings.description',
    label: 'Settings UI',
    description: 'Adds settings controls for this integration.',
  },
  'ui:custom-code': {
    labelKey: 'integrationCatalog.capabilityCopy.uiCustomCode.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.uiCustomCode.description',
    label: 'Custom interface code',
    description: 'Ships custom interface code.',
  },
  'inbound-webhook': {
    labelKey: 'integrationCatalog.capabilityCopy.inboundWebhook.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.inboundWebhook.description',
    label: 'Receive webhooks',
    description: 'Receives signed webhook calls from an external service.',
  },
  'inbound-api': {
    labelKey: 'integrationCatalog.capabilityCopy.inboundApi.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.inboundApi.description',
    label: 'External API access',
    description: 'Exposes an API that external clients can call with a secret.',
  },
  sync: {
    labelKey: 'integrationCatalog.capabilityCopy.sync.label',
    descriptionKey: 'integrationCatalog.capabilityCopy.sync.description',
    label: 'Scheduled sync',
    description: 'Pulls data on a schedule.',
  },
};

const CAPABILITY_IDS = Object.keys(CAPABILITY_COPY);

export function isKnownCapability(id: string): boolean {
  return ownLookup(CAPABILITY_COPY, id) !== undefined;
}

export function capabilityLabel(id: string, t: Translate): string {
  const copy = ownLookup(CAPABILITY_COPY, id);
  if (!copy) {
    return t('integrationCatalog.capabilities.unknownLabel', 'Additional access');
  }
  return t(copy.labelKey, copy.label);
}

export function capabilityDescription(id: string, t: Translate): string {
  const copy = ownLookup(CAPABILITY_COPY, id);
  if (!copy) {
    return t(
      'integrationCatalog.capabilities.unknownDescription',
      'This integration requests an access type this page does not describe.',
    );
  }
  return t(copy.descriptionKey, copy.description);
}

/** All capability ids known to the bundled host dictionary (for tests/UI). */
export const KNOWN_CAPABILITY_IDS: readonly string[] = CAPABILITY_IDS;

// --- Data class copy ---

const DATA_CLASS_COPY: Record<string, CopyEntry> = {
  observation: {
    key: 'integrationCatalog.dataClassCopy.observation',
    fallback: 'Measurements and readings',
  },
  clinical_event: {
    key: 'integrationCatalog.dataClassCopy.clinicalEvent',
    fallback: 'Clinical events',
  },
  document: {
    key: 'integrationCatalog.dataClassCopy.document',
    fallback: 'Documents',
  },
  examination: {
    key: 'integrationCatalog.dataClassCopy.examination',
    fallback: 'Examinations and lab reports',
  },
  hitl_proposal: {
    key: 'integrationCatalog.dataClassCopy.hitlProposal',
    fallback: 'Review proposals',
  },
  lab_report: {
    key: 'integrationCatalog.dataClassCopy.labReport',
    fallback: 'Laboratory reports',
  },
  medication: {
    key: 'integrationCatalog.dataClassCopy.medication',
    fallback: 'Medications',
  },
  allergy: {
    key: 'integrationCatalog.dataClassCopy.allergy',
    fallback: 'Allergies',
  },
  immunization: {
    key: 'integrationCatalog.dataClassCopy.immunization',
    fallback: 'Vaccinations',
  },
  catalog_proposal: {
    key: 'integrationCatalog.dataClassCopy.catalogProposal',
    fallback: 'Catalog change proposals',
  },
};

export function dataClassLabel(id: string, t: Translate): string {
  const copy = ownLookup(DATA_CLASS_COPY, id);
  if (!copy) {
    return t('integrationCatalog.dataClasses.unknownLabel', 'Health data');
  }
  return t(copy.key, copy.fallback);
}

// --- Entry state ---

export type CatalogEntryState =
  | 'available'
  | 'installing'
  | 'installed'
  | 'paused'
  | 'pending'
  | 'expired'
  | 'update-available'
  | 'incompatible'
  | 'revoked'
  | 'failed'
  | 'planned';

export interface CatalogEntryStatus {
  state: CatalogEntryState;
  installed: boolean;
  paused: boolean;
  pending: boolean;
  expired: boolean;
  failed: boolean;
  updateAvailable: boolean;
  requiresCoreUpgrade: boolean;
  revoked: boolean;
  incompatible: boolean;
  planned: boolean;
  canInstall: boolean;
  reasonKey: string | null;
}

export function catalogEntryStatus(
  entry: CatalogIntegrationEntry,
  overlayStatuses: string[] = [],
): CatalogEntryStatus {
  const upper = overlayStatuses.map((status) => String(status).toUpperCase());
  const revoked = Boolean(entry.revoked);
  const incompatible = Boolean(entry.incompatible);
  const planned = entry.availability === 'planned';
  const installed = Boolean(entry.installed) || overlayStatuses.length > 0;
  const enabled = Boolean(entry.enabled) || upper.includes('ACTIVE');
  const failed = installed && upper.includes('ERROR') && !enabled;
  const paused =
    installed &&
    !enabled &&
    !failed &&
    (upper.includes('PAUSED') ||
      (upper.length === 0 && Boolean(entry.installed) && entry.enabled === false));
  const pending =
    installed &&
    !enabled &&
    !failed &&
    !paused &&
    upper.includes('PENDING');
  const expired =
    installed &&
    !enabled &&
    !failed &&
    !paused &&
    !pending &&
    upper.includes('EXPIRED');
  const updateAvailable = Boolean(entry.updateAvailable || entry.requiresCoreUpgrade);
  const requiresCoreUpgrade = Boolean(entry.requiresCoreUpgrade ?? updateAvailable);

  let state: CatalogEntryState;
  if (revoked) state = 'revoked';
  else if (incompatible) state = 'incompatible';
  else if (planned) state = 'planned';
  else if (failed) state = 'failed';
  else if (paused) state = 'paused';
  else if (expired) state = 'expired';
  else if (pending) state = 'pending';
  else if (installed) state = 'installed';
  else if (updateAvailable) state = 'update-available';
  else state = 'available';

  return {
    state,
    installed,
    paused,
    pending,
    expired,
    failed,
    updateAvailable,
    requiresCoreUpgrade,
    revoked,
    incompatible,
    planned,
    canInstall: !revoked && !incompatible && !planned,
    reasonKey: typeof entry.reasonKey === 'string' ? entry.reasonKey : null,
  };
}

export function stateLabel(state: CatalogEntryState, t: Translate): string {
  switch (state) {
    case 'available':
      return t('integrationCatalog.status.available', 'Available');
    case 'installing':
      return t('integrationCatalog.status.installing', 'Installing…');
    case 'installed':
      return t('integrationCatalog.status.installed', 'Installed');
    case 'paused':
      return t('integrationCatalog.status.paused', 'Paused');
    case 'pending':
      return t('integrationCatalog.status.pending', 'Pending setup');
    case 'expired':
      return t('integrationCatalog.status.expired', 'Expired — reconnect required');
    case 'update-available':
      return t(
        'integrationCatalog.status.updateAvailable',
        'Newer version in the catalog — requires a core upgrade.',
      );
    case 'incompatible':
      return t(
        'integrationCatalog.status.incompatible',
        'Incompatible with this server version',
      );
    case 'revoked':
      return t('integrationCatalog.status.revoked', 'Revoked');
    case 'failed':
      return t('integrationCatalog.status.failed', 'Failed');
    case 'planned':
      return t('integrationCatalog.status.planned', 'Planned');
    default:
      return t('integrationCatalog.status.available', 'Available');
  }
}

// --- Display text (plain text only; localized with English fallback) ---

export interface LocalizedDisplayText {
  title: string;
  summary: string;
  description: string;
  changelog: string;
}

export function localizedDisplay(
  display: CatalogDisplay | null | undefined,
  language?: string | null,
): LocalizedDisplayText {
  const source = display && typeof display === 'object' ? display : {};
  const locales =
    source.locales && typeof source.locales === 'object' && !Array.isArray(source.locales)
      ? source.locales
      : {};
  const candidates: string[] = [];
  if (typeof language === 'string' && language) {
    candidates.push(language);
    const base = language.split('-')[0];
    if (base && base !== language) candidates.push(base);
  }
  let localized: Partial<Record<'title' | 'summary' | 'description' | 'changelog', string>> = {};
  for (const candidate of candidates) {
    const match = ownLookup(locales, candidate);
    if (match && typeof match === 'object') {
      localized = match;
      break;
    }
  }
  const pick = (
    field: 'title' | 'summary' | 'description' | 'changelog',
  ): string => {
    const loc = localized[field];
    if (typeof loc === 'string' && loc.trim()) return loc;
    const direct = source[field];
    return typeof direct === 'string' ? direct : '';
  };
  return {
    title: pick('title'),
    summary: pick('summary'),
    description: pick('description'),
    changelog: pick('changelog'),
  };
}

// --- Link validation (ADR-0089 §7) ---

const EXTERNAL_LINK_HOST_ALLOWLIST = new Set([
  'withings.com',
  'www.withings.com',
  'play.google.com',
  'apps.apple.com',
]);

const ANDROID_PACKAGE_RE = /^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$/;
const IOS_BUNDLE_RE = /^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$/;
const WHITESPACE_RE = /\s/;

function hasControlOrWhitespace(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code <= 0x1f || code === 0x7f || WHITESPACE_RE.test(value[index])) return true;
  }
  return false;
}

function parseHttpsUrl(raw: unknown): URL | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 512) return null;
  if (trimmed !== raw) return null;
  if (hasControlOrWhitespace(trimmed)) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'https:') return null;
  if (parsed.username || parsed.password || parsed.port) return null;
  if (!parsed.hostname) return null;
  return parsed;
}

/**
 * Validate a vendor app-store link against the allowlist. Returns the
 * normalised https URL or null when anything fails — non-https schemes
 * (javascript:, data:, file:, intent:, market:), unknown hosts, wrong paths,
 * a package mismatch or a malformed URL are all rejected.
 */
export function validateStoreLink(
  url: unknown,
  platform: 'android' | 'ios' | string,
  packageId?: string | null,
): string | null {
  const parsed = parseHttpsUrl(url);
  if (!parsed) return null;
  const host = parsed.hostname.toLowerCase();
  if (platform === 'android') {
    if (host !== 'play.google.com') return null;
    if (parsed.pathname !== '/store/apps/details') return null;
    if (parsed.hash) return null;
    const ids = parsed.searchParams.getAll('id');
    if (ids.length !== 1) return null;
    if ([...parsed.searchParams.keys()].some((key) => key !== 'id')) return null;
    const id = ids[0];
    if (!id || id.length > 255 || !ANDROID_PACKAGE_RE.test(id)) return null;
    if (typeof packageId === 'string' && packageId && id !== packageId) return null;
    return parsed.toString();
  }
  if (platform === 'ios') {
    if (host !== 'apps.apple.com') return null;
    if (!parsed.pathname.startsWith('/app/') || parsed.pathname.length <= 5) return null;
    if (parsed.hash) return null;
    if (packageId && !IOS_BUNDLE_RE.test(packageId)) return null;
    return parsed.toString();
  }
  return null;
}

export function validateCatalogLink(link: CatalogLink | null | undefined): string | null {
  if (!link || typeof link !== 'object') return null;
  const kind = link.kind;
  if (kind !== 'vendor-docs' && kind !== 'vendor-site' && kind !== 'vendor-store') return null;
  const parsed = parseHttpsUrl(link.url);
  if (!parsed) return null;
  const host = parsed.hostname.toLowerCase();
  if (!EXTERNAL_LINK_HOST_ALLOWLIST.has(host)) return null;
  if (kind === 'vendor-store') {
    if (host === 'play.google.com') {
      return validateStoreLink(link.url, 'android');
    }
    if (host === 'apps.apple.com') {
      return validateStoreLink(link.url, 'ios');
    }
    return null;
  }
  if (host === 'play.google.com' || host === 'apps.apple.com') return null;
  if (parsed.hash) return null;
  return parsed.toString();
}

export function isSafeSameOriginPath(path: unknown): path is string {
  if (typeof path !== 'string' || !path || path.length > 256) return false;
  if (!path.startsWith('/') || path.startsWith('//')) return false;
  if (path.includes(':') || path.includes('//') || path.includes('..') || path.includes('\\')) {
    return false;
  }
  return !hasControlOrWhitespace(path);
}

export function catalogDomainOf(entryId: string): string {
  return entryId.replace(/-/g, '_');
}

// --- Device catalog copy ---

export const DEVICE_CATEGORIES = [
  'wearables',
  'rings_bands',
  'blood_pressure',
  'scales_body',
  'cgm_glucose',
  'oximetry_thermometry',
] as const;

const DEVICE_CATEGORY_COPY: Record<string, { key: string; fallback: string }> = {
  wearables: {
    key: 'integrationCatalog.devices.category.wearables',
    fallback: 'Wearables',
  },
  rings_bands: {
    key: 'integrationCatalog.devices.category.rings_bands',
    fallback: 'Rings & bands',
  },
  blood_pressure: {
    key: 'integrationCatalog.devices.category.blood_pressure',
    fallback: 'Blood pressure',
  },
  scales_body: {
    key: 'integrationCatalog.devices.category.scales_body',
    fallback: 'Scales & body composition',
  },
  cgm_glucose: {
    key: 'integrationCatalog.devices.category.cgm_glucose',
    fallback: 'CGM & glucose',
  },
  oximetry_thermometry: {
    key: 'integrationCatalog.devices.category.oximetry_thermometry',
    fallback: 'Oximetry & thermometry',
  },
};

export function deviceCategoryLabel(category: string, t: Translate): string {
  const copy = ownLookup(DEVICE_CATEGORY_COPY, category);
  if (!copy) return t('integrationCatalog.devices.category.unknown', 'Other category');
  return t(copy.key, copy.fallback);
}

export function devicePlatformLabel(platform: string, t: Translate): string {
  if (platform === 'android') return t('integrationCatalog.devices.platform.android', 'Android');
  if (platform === 'ios') return t('integrationCatalog.devices.platform.ios', 'iOS');
  return t('integrationCatalog.devices.platform.unknown', 'Platform');
}

const ROUTE_KIND_COPY: Record<string, { key: string; fallback: string }> = {
  health_connect: {
    key: 'integrationCatalog.devices.routeKind.health_connect',
    fallback: 'Health Connect (relay)',
  },
  cloud: {
    key: 'integrationCatalog.devices.routeKind.cloud',
    fallback: 'Vendor cloud connector',
  },
  gadgetbridge: {
    key: 'integrationCatalog.devices.routeKind.gadgetbridge',
    fallback: 'Gadgetbridge',
  },
  apple_export: {
    key: 'integrationCatalog.devices.routeKind.apple_export',
    fallback: 'Apple Health export',
  },
  healthkit: {
    key: 'integrationCatalog.devices.routeKind.healthkit',
    fallback: 'HealthKit',
  },
};

export function routeKindLabel(kind: string, t: Translate): string {
  const copy = ownLookup(ROUTE_KIND_COPY, kind);
  if (!copy) return t('integrationCatalog.devices.routeKind.unknown', 'Connection route');
  return t(copy.key, copy.fallback);
}

const ROUTE_STATUS_COPY: Record<string, { key: string; fallback: string }> = {
  supported: {
    key: 'integrationCatalog.devices.routeStatus.supported',
    fallback: 'Supported today',
  },
  via_relay: {
    key: 'integrationCatalog.devices.routeStatus.via_relay',
    fallback: 'Works via Health Connect relay',
  },
  planned: {
    key: 'integrationCatalog.devices.routeStatus.planned',
    fallback: 'Planned',
  },
  no_public_api: {
    key: 'integrationCatalog.devices.routeStatus.no_public_api',
    fallback: 'No public patient API',
  },
};

export function routeStatusLabel(status: string, t: Translate): string {
  const copy = ownLookup(ROUTE_STATUS_COPY, status);
  if (!copy) return t('integrationCatalog.devices.routeStatus.unknown', 'Status unavailable');
  return t(copy.key, copy.fallback);
}

const SETUP_STEPS_COPY: Record<string, { key: string; fallback: string }> = {
  health_connect: {
    key: 'integrationCatalog.devices.setup.health_connect',
    fallback:
      'Install the vendor companion app, pair the device, then allow the app to write to Health Connect. Health Assistant reads those record types from Health Connect.',
  },
  cloud: {
    key: 'integrationCatalog.devices.setup.cloud',
    fallback:
      'Connect the vendor cloud account from this server. The connector pulls your data and keeps credentials sealed.',
  },
  gadgetbridge: {
    key: 'integrationCatalog.devices.setup.gadgetbridge',
    fallback:
      'Gadgetbridge export is planned. Support for this model and its export path must be verified before it can be offered.',
  },
  apple_export: {
    key: 'integrationCatalog.devices.setup.apple_export',
    fallback:
      'Apple Health export import is planned. Until then, export an archive from Apple Health and import it through your records.',
  },
  healthkit: {
    key: 'integrationCatalog.devices.setup.healthkit',
    fallback:
      'HealthKit support arrives with the future iOS app. No iOS app ships in this release.',
  },
};

export function routeSetupSteps(kind: string, t: Translate): string {
  const copy = ownLookup(SETUP_STEPS_COPY, kind);
  if (!copy) {
    return t(
      'integrationCatalog.devices.setup.unknown',
      'Setup steps for this route are not documented yet.',
    );
  }
  return t(copy.key, copy.fallback);
}

export function routeKeyLabel(route: CatalogDeviceRoute): string {
  return `${route.platform}:${route.kind}:${route.status}:${route.integrationId ?? ''}`;
}

// --- Diagnostics copy ---

const ERROR_CLASS_COPY: Record<string, CopyEntry> = {
  'not-ready': {
    key: 'integrationCatalog.diagnostics.errorClassLabels.notReady',
    fallback: 'Not ready',
  },
  'needs-secret': {
    key: 'integrationCatalog.diagnostics.errorClassLabels.needsSecret',
    fallback: 'Needs credentials',
  },
  invalid: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.invalid',
    fallback: 'Invalid request',
  },
  unsupported: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.unsupported',
    fallback: 'Unsupported',
  },
  io: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.io',
    fallback: 'Storage error',
  },
  'not-found': {
    key: 'integrationCatalog.diagnostics.errorClassLabels.notFound',
    fallback: 'Not found',
  },
  'path-denied': {
    key: 'integrationCatalog.diagnostics.errorClassLabels.pathDenied',
    fallback: 'Path denied',
  },
  'net-denied': {
    key: 'integrationCatalog.diagnostics.errorClassLabels.netDenied',
    fallback: 'Network blocked',
  },
  auth: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.auth',
    fallback: 'Authentication failed',
  },
  'rate-limited': {
    key: 'integrationCatalog.diagnostics.errorClassLabels.rateLimited',
    fallback: 'Rate limited',
  },
  unreachable: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.unreachable',
    fallback: 'Service unreachable',
  },
  protocol: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.protocol',
    fallback: 'Protocol error',
  },
  provider: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.provider',
    fallback: 'Provider error',
  },
  budget: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.budget',
    fallback: 'Budget exhausted',
  },
  canceled: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.canceled',
    fallback: 'Canceled',
  },
  mapping_gap: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.mappingGap',
    fallback: 'Mapping gap',
  },
  credential: {
    key: 'integrationCatalog.diagnostics.errorClassLabels.credential',
    fallback: 'Credential problem',
  },
};

export function errorClassLabel(errorClass: string | null | undefined, t: Translate): string | null {
  if (!errorClass) return null;
  const copy = ownLookup(ERROR_CLASS_COPY, errorClass);
  if (!copy) {
    return t('integrationCatalog.diagnostics.errorClassUnknown', 'Unknown error');
  }
  return t(copy.key, copy.fallback);
}

const INSTANCE_STATUS_COPY: Record<string, { key: string; fallback: string }> = {
  ACTIVE: {
    key: 'integrationCatalog.diagnostics.instanceStatus.active',
    fallback: 'Active',
  },
  active: {
    key: 'integrationCatalog.diagnostics.instanceStatus.active',
    fallback: 'Active',
  },
  PAUSED: {
    key: 'integrationCatalog.diagnostics.instanceStatus.paused',
    fallback: 'Paused',
  },
  paused: {
    key: 'integrationCatalog.diagnostics.instanceStatus.paused',
    fallback: 'Paused',
  },
  ERROR: {
    key: 'integrationCatalog.diagnostics.instanceStatus.error',
    fallback: 'Error',
  },
  error: {
    key: 'integrationCatalog.diagnostics.instanceStatus.error',
    fallback: 'Error',
  },
  PENDING: {
    key: 'integrationCatalog.diagnostics.instanceStatus.pending',
    fallback: 'Pending setup',
  },
  pending: {
    key: 'integrationCatalog.diagnostics.instanceStatus.pending',
    fallback: 'Pending setup',
  },
  EXPIRED: {
    key: 'integrationCatalog.diagnostics.instanceStatus.expired',
    fallback: 'Expired',
  },
  expired: {
    key: 'integrationCatalog.diagnostics.instanceStatus.expired',
    fallback: 'Expired',
  },
  DISABLED: {
    key: 'integrationCatalog.diagnostics.instanceStatus.disabled',
    fallback: 'Disabled',
  },
  disabled: {
    key: 'integrationCatalog.diagnostics.instanceStatus.disabled',
    fallback: 'Disabled',
  },
};

export function instanceStatusLabel(status: string | null | undefined, t: Translate): string {
  const copy = ownLookup(INSTANCE_STATUS_COPY, status);
  if (!copy) {
    return t('integrationCatalog.diagnostics.instanceStatus.unknown', 'Unknown status');
  }
  return t(copy.key, copy.fallback);
}

const RUN_STATUS_COPY: Record<string, { key: string; fallback: string }> = {
  success: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.success',
    fallback: 'Success',
  },
  succeeded: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.success',
    fallback: 'Success',
  },
  failed: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.failed',
    fallback: 'Failed',
  },
  error: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.error',
    fallback: 'Error',
  },
  partial: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.partial',
    fallback: 'Partial',
  },
  running: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.running',
    fallback: 'Running',
  },
  pending: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.pending',
    fallback: 'Pending',
  },
  skipped: {
    key: 'integrationCatalog.diagnostics.runStatusLabels.skipped',
    fallback: 'Skipped',
  },
};

export function runStatusLabel(status: string | null | undefined, t: Translate): string {
  const copy = ownLookup(RUN_STATUS_COPY, status);
  if (!copy) {
    return t('integrationCatalog.diagnostics.runStatusLabels.unknown', 'Unknown status');
  }
  return t(copy.key, copy.fallback);
}

export function circuitStateLabel(state: string | null | undefined, t: Translate): string {
  switch (state) {
    case 'open':
      return t('integrationCatalog.diagnostics.circuitOpen', 'Open');
    case 'half_open':
      return t('integrationCatalog.diagnostics.circuitHalfOpen', 'Half-open');
    case 'closed':
      return t('integrationCatalog.diagnostics.circuitClosed', 'Closed');
    default:
      return t('integrationCatalog.diagnostics.circuitUnknown', 'Unknown state');
  }
}

// --- Uninstall retention copy ---

const DELETED_COPY: Record<string, { key: string; fallback: string }> = {
  integration_instance: {
    key: 'integrationCatalog.uninstall.deleted.integrationInstance',
    fallback: 'The integration instance and its configuration',
  },
  integration_credentials: {
    key: 'integrationCatalog.uninstall.deleted.integrationCredentials',
    fallback: 'Stored credentials and tokens',
  },
  integration_sync_state: {
    key: 'integrationCatalog.uninstall.deleted.integrationSyncState',
    fallback: 'Sync state and retry counters',
  },
  integration_sync_history: {
    key: 'integrationCatalog.uninstall.deleted.integrationSyncHistory',
    fallback: 'Sync history log',
  },
  integration_debug_logs: {
    key: 'integrationCatalog.uninstall.deleted.integrationDebugLogs',
    fallback: 'Debug logs',
  },
  integration_principal: {
    key: 'integrationCatalog.uninstall.deleted.integrationPrincipal',
    fallback: 'Integration access principal',
  },
};

const RETAINED_COPY: Record<string, { key: string; fallback: string }> = {
  stored_observations_and_clinical_records: {
    key: 'integrationCatalog.uninstall.retained.storedRecords',
    fallback: 'Stored observations and clinical records stay in the record',
  },
  consent_decisions: {
    key: 'integrationCatalog.uninstall.retained.consentDecisions',
    fallback: 'Consent decisions are kept as an audit record',
  },
  audit_events: {
    key: 'integrationCatalog.uninstall.retained.auditEvents',
    fallback: 'Audit events are kept',
  },
  revoked_share_links: {
    key: 'integrationCatalog.uninstall.retained.revokedShareLinks',
    fallback: 'Share links are revoked but kept',
  },
  deactivated_mobile_push_targets: {
    key: 'integrationCatalog.uninstall.retained.deactivatedPushTargets',
    fallback: 'Mobile push targets are deactivated but kept',
  },
};

export const DEFAULT_UNINSTALL_DELETED_IDS = [
  'integration_instance',
  'integration_credentials',
  'integration_sync_state',
  'integration_sync_history',
  'integration_debug_logs',
  'integration_principal',
] as const;

export const DEFAULT_UNINSTALL_RETAINED_IDS = [
  'stored_observations_and_clinical_records',
  'consent_decisions',
  'audit_events',
  'revoked_share_links',
  'deactivated_mobile_push_targets',
] as const;

export function deletedRetentionLabel(id: string, t: Translate): string {
  const copy = ownLookup(DELETED_COPY, id);
  if (!copy) {
    return t('integrationCatalog.uninstall.unknownDeleted', 'Other integration data is deleted');
  }
  return t(copy.key, copy.fallback);
}

export function retainedRetentionLabel(id: string, t: Translate): string {
  const copy = ownLookup(RETAINED_COPY, id);
  if (!copy) {
    return t('integrationCatalog.uninstall.unknownRetained', 'Other data is kept');
  }
  return t(copy.key, copy.fallback);
}

export function errorDetailOf(error: unknown): {
  code?: string;
  reasonKey?: string;
  message?: string;
  status?: number;
  missingCapabilities?: string[];
} {
  const response = (
    error as {
      response?: {
        status?: number;
        data?: { detail?: unknown; message?: string };
      };
      message?: string;
    }
  )?.response;
  const detail = response?.data?.detail;
  if (detail && typeof detail === 'object') {
    const record = detail as Record<string, unknown>;
    return {
      code: typeof record.code === 'string' ? record.code : undefined,
      reasonKey: typeof record.reasonKey === 'string' ? record.reasonKey : undefined,
      message: typeof record.message === 'string' ? record.message : undefined,
      status: response?.status,
      missingCapabilities: Array.isArray(record.missingCapabilities)
        ? record.missingCapabilities.filter((item): item is string => typeof item === 'string')
        : undefined,
    };
  }
  return {
    code: undefined,
    reasonKey: undefined,
    message:
      typeof detail === 'string'
        ? detail
        : typeof response?.data?.message === 'string'
          ? response.data.message
          : typeof (error as { message?: unknown })?.message === 'string'
            ? String((error as { message: string }).message)
            : undefined,
    status: response?.status,
  };
}


