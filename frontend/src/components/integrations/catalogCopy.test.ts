import { describe, it, expect } from 'vitest';
import {
  catalogEntryStatus,
  capabilityDescription,
  capabilityLabel,
  circuitStateLabel,
  dataClassLabel,
  deletedRetentionLabel,
  deviceCategoryLabel,
  devicePlatformLabel,
  errorClassLabel,
  errorDetailOf,
  instanceStatusLabel,
  isKnownReasonKey,
  isSafeSameOriginPath,
  localizedDisplay,
  makeTranslate,
  reasonMessage,
  retainedRetentionLabel,
  routeKindLabel,
  routeSetupSteps,
  routeStatusLabel,
  runStatusLabel,
  stateLabel,
  validateCatalogLink,
  validateStoreLink,
  type Translate,
} from './catalogCopy';

const t = ((key: string, fallbackOrOptions?: string | Record<string, unknown>) =>
  typeof fallbackOrOptions === 'string' ? fallbackOrOptions : key) as Translate;

describe('catalogCopy host dictionaries and policy helpers', () => {
  it('resolves known reasonKeys through the bundled dictionary and never renders unknown keys', () => {
    expect(reasonMessage('revoked', t)).toContain('revoked');
    expect(reasonMessage('incompatible', t)).toContain('incompatible');
    expect(reasonMessage('catalog_stale', t)).toContain('out of date');
    expect(reasonMessage('catalog_entry_mismatch', t)).toContain('did not match');
    expect(reasonMessage('consent_required', t)).toContain('permissions');
    expect(reasonMessage('security_revoked', t)).toContain('security');
    expect(isKnownReasonKey('revoked')).toBe(true);
    expect(isKnownReasonKey('totally_unknown_key')).toBe(false);
    const fallback = reasonMessage('totally_unknown_key', t);
    expect(fallback).toBe('This integration is unavailable');
    expect(fallback).not.toContain('totally_unknown_key');
    expect(reasonMessage(null, t)).toBe('This integration is unavailable');
    expect(reasonMessage('', t)).toBe('This integration is unavailable');
  });

  it('falls back to English defaults when a translation is missing, blank or throws', () => {
    const missing = makeTranslate((key: string) => key);
    expect(missing('integrationCatalog.status.paused', 'Paused')).toBe('Paused');

    const blank = makeTranslate(() => '   ');
    expect(blank('integrationCatalog.status.paused', 'Paused')).toBe('Paused');

    const throwing = makeTranslate(() => {
      throw new Error('boom');
    });
    expect(throwing('integrationCatalog.status.paused', 'Paused')).toBe('Paused');

    const translated = makeTranslate((key: string, fallback?: string) =>
      key === 'integrationCatalog.status.paused' ? 'Pausiert' : fallback ?? key,
    );
    expect(translated('integrationCatalog.status.paused', 'Paused')).toBe('Pausiert');
    expect(translated('missing.key', 'English fallback')).toBe('English fallback');
  });

  it('uses host capability copy keyed by bundled ids and safe generic fallbacks', () => {
    expect(capabilityLabel('net', t)).toBe('Internet access');
    expect(capabilityDescription('net', t)).toContain('external servers');
    expect(capabilityLabel('sync', t)).toBe('Scheduled sync');
    expect(capabilityLabel('teleport', t)).toBe('Additional access');
    expect(capabilityDescription('teleport', t)).toContain('does not describe');
    expect(capabilityLabel('ui:panel', t)).toBe('Panel UI');
    expect(dataClassLabel('observation', t)).toBe('Measurements and readings');
    expect(dataClassLabel('unknown_class', t)).toBe('Health data');
  });

  it('localizes catalog display text with English fallback and tolerates unknown fields', () => {
    const display = {
      title: 'Withings',
      summary: 'Default summary',
      description: 'Default description',
      locales: {
        de: { title: 'Withings DE', summary: 'Deutsche Zusammenfassung' },
        fr: { title: '' },
      },
      extraUnknownField: { nested: true },
    };
    expect(localizedDisplay(display, 'de')).toMatchObject({
      title: 'Withings DE',
      summary: 'Deutsche Zusammenfassung',
      description: 'Default description',
      changelog: '',
    });
    expect(localizedDisplay(display, 'de-DE').title).toBe('Withings DE');
    expect(localizedDisplay(display, 'fr').title).toBe('Withings');
    expect(localizedDisplay(display, 'es').title).toBe('Withings');
    expect(localizedDisplay(null, 'en').title).toBe('');
    expect(localizedDisplay({ title: '<script>alert(1)</script>' }, 'en').title).toBe(
      '<script>alert(1)</script>',
    );
  });

  it('maps catalog entry states including paused, pending, expired, failed, update, incompatible and revoked', () => {
    const base = { id: 'withings', availability: 'bundled' as const };
    expect(catalogEntryStatus(base, []).state).toBe('available');
    expect(catalogEntryStatus({ ...base, installed: true, enabled: true }, ['ACTIVE']).state).toBe(
      'installed',
    );
    const paused = catalogEntryStatus({ ...base, installed: true, enabled: false }, ['PAUSED']);
    expect(paused.state).toBe('paused');
    expect(paused.paused).toBe(true);
    expect(paused.canInstall).toBe(true);
    // statuses absent: installed && !enabled is paused
    const pausedNoOverlay = catalogEntryStatus({ ...base, installed: true, enabled: false }, []);
    expect(pausedNoOverlay.state).toBe('paused');
    expect(pausedNoOverlay.paused).toBe(true);
    // PENDING is never paused
    const pending = catalogEntryStatus({ ...base, installed: true, enabled: false }, ['PENDING']);
    expect(pending.state).toBe('pending');
    expect(pending.paused).toBe(false);
    expect(pending.pending).toBe(true);
    // EXPIRED is never paused
    const expired = catalogEntryStatus({ ...base, installed: true, enabled: false }, ['EXPIRED']);
    expect(expired.state).toBe('expired');
    expect(expired.paused).toBe(false);
    expect(expired.expired).toBe(true);
    // statuses present, none ACTIVE/PAUSED/ERROR: still not paused
    expect(
      catalogEntryStatus(
        { ...base, installed: true, enabled: false },
        ['PENDING', 'EXPIRED'],
      ).paused,
    ).toBe(false);
    const failed = catalogEntryStatus({ ...base, installed: true, enabled: false }, ['ERROR']);
    expect(failed.state).toBe('failed');
    const update = catalogEntryStatus(
      { ...base, updateAvailable: true, requiresCoreUpgrade: true },
      [],
    );
    expect(update.state).toBe('update-available');
    expect(update.requiresCoreUpgrade).toBe(true);
    const incompatible = catalogEntryStatus({ ...base, incompatible: true }, []);
    expect(incompatible.state).toBe('incompatible');
    expect(incompatible.canInstall).toBe(false);
    const revoked = catalogEntryStatus(
      { ...base, revoked: true, reasonKey: 'security_revoked' },
      [],
    );
    expect(revoked.state).toBe('revoked');
    expect(revoked.canInstall).toBe(false);
    expect(revoked.reasonKey).toBe('security_revoked');
    const planned = catalogEntryStatus({ id: 'dexcom', availability: 'planned' }, []);
    expect(planned.state).toBe('planned');
    expect(planned.canInstall).toBe(false);
    expect(stateLabel('paused', t)).toBe('Paused');
    expect(stateLabel('installing', t)).toContain('Installing');
    expect(stateLabel('pending', t)).toBe('Pending setup');
    expect(stateLabel('expired', t)).toBe('Expired — reconnect required');
  });

  it('falls back safely for prototype-property dictionary keys', () => {
    const protoKeys = ['constructor', '__proto__', 'toString', 'hasOwnProperty'];
    for (const key of protoKeys) {
      expect(reasonMessage(key, t)).toBe('This integration is unavailable');
      expect(isKnownReasonKey(key)).toBe(false);
      expect(capabilityLabel(key, t)).toBe('Additional access');
      expect(capabilityDescription(key, t)).toContain('does not describe');
      expect(dataClassLabel(key, t)).toBe('Health data');
      expect(deviceCategoryLabel(key, t)).toBe('Other category');
      expect(devicePlatformLabel(key, t)).toBe('Platform');
      expect(routeKindLabel(key, t)).toBe('Connection route');
      expect(routeStatusLabel(key, t)).toBe('Status unavailable');
      expect(routeSetupSteps(key, t)).toContain('not documented');
      expect(errorClassLabel(key, t)).toBe('Unknown error');
      expect(deletedRetentionLabel(key, t)).toBe('Other integration data is deleted');
      expect(retainedRetentionLabel(key, t)).toBe('Other data is kept');
      expect(instanceStatusLabel(key, t)).toBe('Unknown status');
      expect(runStatusLabel(key, t)).toBe('Unknown status');
    }
  });

  it('localizes instance and run status enums with safe unknown fallback', () => {
    expect(instanceStatusLabel('ACTIVE', t)).toBe('Active');
    expect(instanceStatusLabel('paused', t)).toBe('Paused');
    expect(instanceStatusLabel('ERROR', t)).toBe('Error');
    expect(instanceStatusLabel('PENDING', t)).toBe('Pending setup');
    expect(instanceStatusLabel('EXPIRED', t)).toBe('Expired');
    expect(instanceStatusLabel('mystery', t)).toBe('Unknown status');
    expect(instanceStatusLabel(null, t)).toBe('Unknown status');
    expect(runStatusLabel('success', t)).toBe('Success');
    expect(runStatusLabel('failed', t)).toBe('Failed');
    expect(runStatusLabel('partial', t)).toBe('Partial');
    expect(runStatusLabel('mystery', t)).toBe('Unknown status');
  });

  it('validates store links: accepts allowlisted https store URLs only', () => {
    expect(
      validateStoreLink(
        'https://play.google.com/store/apps/details?id=com.withings.wiscale2',
        'android',
        'com.withings.wiscale2',
      ),
    ).toBe('https://play.google.com/store/apps/details?id=com.withings.wiscale2');
    expect(
      validateStoreLink(
        'https://apps.apple.com/app/withings-health/id1281267255',
        'ios',
        'com.withings.wiscale2',
      ),
    ).toBe('https://apps.apple.com/app/withings-health/id1281267255');

    // rejected schemes / hosts / mismatches
    const bad = [
      ['javascript:alert(1)', 'android', 'com.x'],
      ['data:text/html,<script>alert(1)</script>', 'android', 'com.x'],
      ['file:///etc/passwd', 'android', 'com.x'],
      ['intent://scan/#Intent;scheme=zxing;end', 'android', 'com.x'],
      ['market://details?id=com.withings.wiscale2', 'android', 'com.withings.wiscale2'],
      ['http://play.google.com/store/apps/details?id=com.withings.wiscale2', 'android', 'com.withings.wiscale2'],
      ['https://evil.example/store/apps/details?id=com.withings.wiscale2', 'android', 'com.withings.wiscale2'],
      ['https://play.google.com/store/apps/details?id=com.other.package', 'android', 'com.withings.wiscale2'],
      ['https://play.google.com/store/apps/dev?id=com.withings.wiscale2', 'android', 'com.withings.wiscale2'],
      ['https://play.google.com/store/apps/details?id=com.withings.wiscale2&foo=1', 'android', 'com.withings.wiscale2'],
      ['https://user:pass@play.google.com/store/apps/details?id=com.withings.wiscale2', 'android', 'com.withings.wiscale2'],
      ['https://apps.apple.com/notapp/x', 'ios'],
      ['https://apps.apple.com.evil.com/app/x', 'ios'],
      ['not a url', 'android'],
      ['', 'android'],
      [null, 'android'],
    ] as const;
    for (const [url, platform, packageId] of bad) {
      expect(validateStoreLink(url, platform, packageId)).toBeNull();
    }
  });

  it('validates catalog links against the curated host allowlist and https only', () => {
    expect(
      validateCatalogLink({ kind: 'vendor-docs', url: 'https://www.withings.com/eu/en/health' }),
    ).toBe('https://www.withings.com/eu/en/health');
    expect(
      validateCatalogLink({
        kind: 'vendor-store',
        url: 'https://play.google.com/store/apps/details?id=com.withings.wiscale2',
      }),
    ).toContain('play.google.com');
    expect(validateCatalogLink({ kind: 'vendor-site', url: 'https://evil.example/x' })).toBeNull();
    expect(validateCatalogLink({ kind: 'vendor-site', url: 'javascript:alert(1)' })).toBeNull();
    expect(validateCatalogLink({ kind: 'vendor-site', url: 'http://withings.com/' })).toBeNull();
    expect(
      validateCatalogLink({
        kind: 'vendor-store',
        url: 'https://withings.com/store',
      }),
    ).toBeNull();
    expect(validateCatalogLink({ kind: 'mystery', url: 'https://withings.com/' })).toBeNull();
  });

  it('accepts only safe same-origin docs paths', () => {
    expect(isSafeSameOriginPath('/api/v1/integrations/withings/documentation')).toBe(true);
    expect(isSafeSameOriginPath('//evil.example/x')).toBe(false);
    expect(isSafeSameOriginPath('https://evil.example/x')).toBe(false);
    expect(isSafeSameOriginPath('/x/../y')).toBe(false);
    expect(isSafeSameOriginPath('/x\\y')).toBe(false);
    expect(isSafeSameOriginPath(null)).toBe(false);
  });

  it('maps error classes, circuit states and retention ids to safe host copy', () => {
    expect(errorClassLabel('auth', t)).toBe('Authentication failed');
    expect(errorClassLabel('rate-limited', t)).toBe('Rate limited');
    expect(errorClassLabel('mystery', t)).toBe('Unknown error');
    expect(errorClassLabel(null, t)).toBeNull();
    expect(circuitStateLabel('open', t)).toBe('Open');
    expect(circuitStateLabel('half_open', t)).toBe('Half-open');
    expect(circuitStateLabel('closed', t)).toBe('Closed');
    expect(circuitStateLabel(undefined, t)).toBe('Unknown state');
    expect(circuitStateLabel('mystery', t)).toBe('Unknown state');
    expect(deletedRetentionLabel('integration_credentials', t)).toContain('credentials');
    expect(deletedRetentionLabel('mystery_id', t)).toBe('Other integration data is deleted');
    expect(retainedRetentionLabel('revoked_share_links', t)).toContain('Share links');
    expect(retainedRetentionLabel('mystery_id', t)).toBe('Other data is kept');
  });

  it('extracts typed error details from axios-shaped errors', () => {
    const typed = errorDetailOf({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'consent_required',
            reasonKey: 'consent_required',
            message: 'Consent required',
            missingCapabilities: ['sync', 'secrets'],
          },
        },
      },
    });
    expect(typed).toMatchObject({
      code: 'consent_required',
      reasonKey: 'consent_required',
      status: 409,
      missingCapabilities: ['sync', 'secrets'],
    });
    const plain = errorDetailOf({ response: { status: 400, data: { detail: 'bad payload' } } });
    expect(plain.message).toBe('bad payload');
    expect(plain.code).toBeUndefined();
  });
});
