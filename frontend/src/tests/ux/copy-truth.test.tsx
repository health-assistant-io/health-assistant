import { describe, expect, it } from 'vitest';
import { formatDoctorName } from '../../utils/doctorName';
import { classifyDiagnosis, diagnosisChipClass } from '../../utils/diagnosisChips';
import { userSettingsNav } from '../../config/settingsNav';
import en from '../../locales/en.json';
import { localToday } from '../../utils/localToday';
import { catalogAllergyFacets, catalogMedicationFacets, catalogVaccineFacets } from '../../components/catalog/catalogFacets';

describe('copy and navigation truth', () => {
  it('never duplicates a doctor title', () => {
    expect(formatDoctorName('Maria Papadopoulou', 'Dr.')).toBe('Dr. Maria Papadopoulou');
    expect(formatDoctorName('Dr. Maria Papadopoulou', 'Dr.')).toBe('Dr. Maria Papadopoulou');
    expect(formatDoctorName('Dr. Dr. Maria', 'Dr.')).toBe('Dr. Dr. Maria');
    expect(formatDoctorName('  ', 'Dr.')).toBe('');
  });

  it('labels the notification-preferences nav entry distinctly from Settings', () => {
    const entry = userSettingsNav.find((item) => item.to === '/settings/notifications');
    expect(entry).toBeDefined();
    expect(entry!.labelKey).toBe('settings.nav_notifications');
    expect((en as any).settings.nav_notifications).toBe('Notifications');
  });

  it('keeps healthy and resolved diagnoses out of the danger palette', () => {
    expect(classifyDiagnosis('Healthy patient')).toBe('healthy');
    expect(classifyDiagnosis('Fatigue (resolved)')).toBe('resolved');
    expect(diagnosisChipClass('Healthy patient')).not.toMatch(/red/);
    expect(diagnosisChipClass('Fatigue (resolved)')).toMatch(/gray/);
  });

  it('standardizes catalog and record action vocabulary', () => {
    const dict = en as any;
    expect(dict.medications.add_drug).toBe('Record Medication');
    expect(dict.vaccinations.add_vaccine).toBe('Record Vaccination');
    expect(dict.allergies.add_allergy).toBe('Record Allergy');
    expect(dict.medications.open_catalog).toBe('Manage in Catalogs');
    expect(dict.vaccinations.open_catalog).toBe('Manage in Catalogs');
    expect(dict.events.connected_visits).toBe(dict.events.related_visits);
  });
});


describe('interaction copy and catalog domain facets', () => {
  it('uses the local calendar date for default form dates', () => {
    expect(localToday(new Date(2026, 11, 23, 23, 59))).toBe('2026-12-23');
    expect(localToday(new Date(2026, 0, 1, 0, 1))).toBe('2026-01-01');
  });

  it('adds a class facet for medications, vaccines and allergies', () => {
    for (const facets of [catalogAllergyFacets, catalogVaccineFacets, catalogMedicationFacets]) {
      const classFacet = facets.find((facet) => facet.id === 'class');
      expect(classFacet).toBeDefined();
      expect(classFacet!.kind).toBe('multi');
      const item = { class_concept_name: 'Beta blocker', name: 'Bisoprolol' };
      expect(classFacet!.predicate!(item, { kind: 'multi', values: ['Beta blocker'] })).toBe(true);
      expect(classFacet!.predicate!(item, { kind: 'multi', values: ['Statin'] })).toBe(false);
      expect(classFacet!.predicate!({ class_concept_slug: 'statin' }, { kind: 'multi', values: ['statin'] })).toBe(true);
    }
  });
});
