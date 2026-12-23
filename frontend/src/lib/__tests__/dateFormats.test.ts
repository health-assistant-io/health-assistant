import { format } from 'date-fns';
import { afterEach, describe, expect, it } from 'vitest';

import i18n from '../../i18n';
import {
  DATE_LONG,
  DATE_SHORT,
  WEEKDAY_LONG,
  WEEKDAY_SHORT,
  formatDate,
  uiLocale,
} from '../dateFormats';
import { dateLocaleFor, dateLocaleKey } from '../dateLocale';
const DATE = new Date(2026, 0, 15, 14, 30);

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('dateFormats', () => {
  it('renders Greek month and weekday names in Greek', async () => {
    await i18n.changeLanguage('el');
    expect(uiLocale()).toBe('el');
    expect(formatDate(DATE, DATE_SHORT)).toBe('15 Ιαν');
    expect(formatDate(DATE, DATE_LONG)).toBe('15 Ιανουαρίου 2026');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('Πέμ');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('Πέμπτη');
  });

  it('renders Spanish month and weekday names in Spanish', async () => {
    await i18n.changeLanguage('es');
    expect(uiLocale()).toBe('es');
    expect(formatDate(DATE, DATE_SHORT)).toBe('15 ene');
    expect(formatDate(DATE, DATE_LONG)).toBe('15 de enero de 2026');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('jue');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('jueves');
  });

  it('renders German month and weekday names in German', async () => {
    await i18n.changeLanguage('de');
    expect(uiLocale()).toBe('de');
    expect(formatDate(DATE, DATE_SHORT)).toBe('15. Jan.');
    expect(formatDate(DATE, DATE_LONG)).toBe('15. Januar 2026');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('Do.');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('Donnerstag');
  });

  it('renders French month and weekday names in French', async () => {
    await i18n.changeLanguage('fr');
    expect(uiLocale()).toBe('fr');
    expect(formatDate(DATE, DATE_SHORT)).toBe('15 janv.');
    expect(formatDate(DATE, DATE_LONG)).toBe('15 janvier 2026');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('jeu.');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('jeudi');
  });

  it('renders Hungarian month and weekday names in Hungarian', async () => {
    await i18n.changeLanguage('hu');
    expect(uiLocale()).toBe('hu');
    expect(formatDate(DATE, DATE_SHORT)).toBe('jan. 15.');
    expect(formatDate(DATE, DATE_LONG)).toBe('2026. január 15.');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('Cs');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('csütörtök');
  });

  it('renders Romanian month and weekday names in Romanian', async () => {
    await i18n.changeLanguage('ro');
    expect(uiLocale()).toBe('ro');
    expect(formatDate(DATE, DATE_SHORT)).toBe('15 ian');
    expect(formatDate(DATE, DATE_LONG)).toBe('15 ianuarie 2026');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('joi');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('joi');
  });

  it('renders Simplified Chinese month and weekday names', async () => {
    await i18n.changeLanguage('zh-Hans');
    expect(uiLocale()).toBe('zh-Hans');
    expect(formatDate(DATE, DATE_SHORT)).toBe('1月15日');
    expect(formatDate(DATE, DATE_LONG)).toBe('2026年1月15日');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('周四');
    expect(formatDate(DATE, WEEKDAY_LONG)).toBe('星期四');
  });

  it('renders English names in English', async () => {
    await i18n.changeLanguage('en');
    expect(formatDate(DATE, DATE_SHORT)).toBe('Jan 15');
    expect(formatDate(DATE, DATE_LONG)).toBe('January 15, 2026');
    expect(formatDate(DATE, WEEKDAY_SHORT)).toBe('Thu');
  });

  it('resolves a region-tagged language to its base locale', async () => {
    await i18n.changeLanguage('el-GR');
    expect(uiLocale()).toBe('el');
    expect(formatDate(DATE, DATE_SHORT)).toBe('15 Ιαν');
  });
});

describe('dateLocale', () => {
  it('prepares the Simplified Chinese date locale before the UI locale lands', () => {
    expect(dateLocaleKey('zh-Hans')).toBe('zh-Hans');
    expect(dateLocaleKey('zh-CN')).toBe('zh-Hans');
    expect(dateLocaleKey('zh-TW')).toBe('zh-Hans');
    const locale = dateLocaleFor('zh-Hans');
    expect(format(DATE, 'yyyy年M月d日', { locale })).toBe('2026年1月15日');
    expect(format(DATE, 'EEEE', { locale })).toBe('星期四');
  });
});
