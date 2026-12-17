import { describe, expect, test } from 'vitest';
import {
  AssignRoleFormSchema,
  budgetAllocationBody,
  BudgetFormSchema,
  campaignDefinition,
  CampaignFormSchema,
  configChange,
  ConfigFormSchema,
  formValues,
  GeoExportQuerySchema,
  issueMessages,
  MergeFormSchema,
  PlanningFormSchema,
  RejectFormSchema,
  ResolveDisputeFormSchema,
  VerifyFormSchema,
} from './operations-forms';

const A = '1f0e6a4e-2b1c-4c3d-9e8f-0a1b2c3d4e5f';
const B = '2a1b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d';

function form(entries: [string, string][]): FormData {
  const data = new FormData();
  for (const [name, value] of entries) {
    data.append(name, value);
  }
  return data;
}

test('formValues collects `name[]` fields into lists and ignores files', () => {
  const data = form([
    ['incident_ids[]', A],
    ['incident_ids[]', B],
    ['intent', 'work-order'],
  ]);
  data.append('file', new Blob(['{}']), 'x.geojson');
  expect(formValues(data)).toEqual({ incident_ids: [A, B], intent: 'work-order' });
});

describe('triage forms (5.5-5.9)', () => {
  test('verification needs a Severity', () => {
    expect(VerifyFormSchema.safeParse({ incident_id: A, severity: 'High' }).success).toBe(true);
    const missing = VerifyFormSchema.safeParse({ incident_id: A, severity: '' });
    expect(missing.success || issueMessages(missing.error)).toEqual(['severity: Choose a Severity: Low, Medium, High or Critical']);
  });

  test('rejection accepts only the three Incident reasons', () => {
    expect(RejectFormSchema.safeParse({ incident_id: A, reason: 'duplicate' }).success).toBe(true);
    expect(RejectFormSchema.safeParse({ incident_id: A, reason: 'other road defect' }).success).toBe(false);
  });

  test('a merge needs two different Incidents', () => {
    const same = MergeFormSchema.safeParse({ surviving_incident_id: A, duplicate_incident_id: A });
    expect(same.success || issueMessages(same.error)).toEqual(['duplicate_incident_id: Choose two different Incidents']);
  });
});

test('reassigning a dispute needs the new Authority; confirming does not', () => {
  expect(ResolveDisputeFormSchema.safeParse({ dispute_id: A, resolution: 'confirmed', authority_id: '' }).success).toBe(true);
  const missing = ResolveDisputeFormSchema.safeParse({ dispute_id: A, resolution: 'reassigned', authority_id: ' ' });
  expect(missing.success || issueMessages(missing.error)).toEqual(['authority_id: Choose the Authority to reassign the Incident to']);
});

describe('Campaign definition (2.1, 2.4)', () => {
  const base = { name: ' Winter drive ', start_date: '2026-07-01', end_date: '2026-09-30', scope: 'GT, JHB' };

  test('builds the body from the filled target rows only', () => {
    const parsed = CampaignFormSchema.parse({
      ...base,
      target_unit: ['GT', '', 'JHB'],
      target_measure: ['incidents repaired', 'incidents repaired', 'median repair time'],
      target_severity: ['', '', 'High'],
      target_value: ['500', '', '72'],
    });
    expect(campaignDefinition(parsed)).toEqual({
      ok: true,
      body: {
        name: 'Winter drive',
        start_date: '2026-07-01',
        end_date: '2026-09-30',
        scope: ['GT', 'JHB'],
        targets: [
          { geographic_unit_id: 'GT', measure: 'incidents repaired', value: 500 },
          { geographic_unit_id: 'JHB', measure: 'median repair time', severity: 'High', value: 72 },
        ],
      },
    });
  });

  test('names a half-filled row and requires at least one target', () => {
    const half = CampaignFormSchema.parse({ ...base, target_unit: ['GT'], target_measure: ['incidents repaired'], target_severity: [''], target_value: [''] });
    expect(campaignDefinition(half)).toEqual({ ok: false, problems: ['targets[0].value: Target value is required'] });
    const none = CampaignFormSchema.parse({ ...base, target_unit: [''], target_measure: ['incidents repaired'], target_severity: [''], target_value: [''] });
    expect(campaignDefinition(none)).toEqual({ ok: false, problems: ['targets: Set at least one target'] });
  });

  test('a missing name, dates and scope are each named', () => {
    const result = CampaignFormSchema.safeParse({ name: '', start_date: '', end_date: 'soon', scope: ' ' });
    expect(result.success || issueMessages(result.error).map((m) => m.split(':')[0])).toEqual(['name', 'start_date', 'end_date', 'scope']);
  });
});

describe('planning (9.6, 10.1)', () => {
  test('the submit intent decides which values are required', () => {
    expect(PlanningFormSchema.safeParse({ intent: 'work-package', incident_ids: [A, B], distance_m: '500', contractor_id: '' }).success).toBe(true);
    const tooFew = PlanningFormSchema.safeParse({ intent: 'work-package', incident_ids: A, distance_m: '20' });
    expect(tooFew.success || issueMessages(tooFew.error)).toEqual([
      'incident_ids: Select from 2 to 200 Incidents',
      'distance_m: Distance must be from 50 to 5000',
    ]);
    const order = PlanningFormSchema.safeParse({ intent: 'work-order', incident_ids: [A], contractor_id: B, distance_m: '' });
    expect(order.success && order.data).toEqual({ intent: 'work-order', authority_id: null, incident_ids: [A], contractor_id: B });
    expect(PlanningFormSchema.safeParse({ intent: 'work-order-package', work_package_id: A, contractor_id: 'x' }).success).toBe(false);
  });
});

describe('Budget_Allocation (12.1-12.3)', () => {
  test('keeps filled split rows and accepts Rand amounts with separators', () => {
    const parsed = BudgetFormSchema.parse({
      authority_id: 'JRA',
      financial_year: '2026',
      amount: '1 000 000.50',
      split_unit: ['JHB-U', ''],
      split_amount: ['250,000', ''],
    });
    expect(parsed.amount).toBe('1000000.50');
    expect(budgetAllocationBody(parsed)).toEqual({ ok: true, body: { amount: '1000000.50', splits: [{ geographic_unit_id: 'JHB-U', amount: '250000' }] } });
  });

  test('refuses more than 2 decimal places and half-filled splits', () => {
    expect(BudgetFormSchema.safeParse({ authority_id: 'JRA', financial_year: '2026', amount: '1.005' }).success).toBe(false);
    const parsed = BudgetFormSchema.parse({ authority_id: 'JRA', financial_year: '2026', amount: '10', split_unit: [''], split_amount: ['5'] });
    expect(budgetAllocationBody(parsed)).toEqual({ ok: false, problems: ['splits[0].geographic_unit_id: Geographic_Unit is required'] });
  });
});

describe('configuration (18.1, 18.3, 18.6)', () => {
  test('blank values clear to the Platform default and weights are sent together', () => {
    const parsed = ConfigFormSchema.parse({
      authority_id: 'JRA',
      acknowledgement_sla_hours: '24',
      repair_sla_low_hours: '',
      inspection_sample_rate_pct: '12.5',
      risk_weight_severity: '40',
    });
    const change = configChange(parsed);
    expect(change).toMatchObject({ acknowledgement_sla_hours: 24, repair_sla_low_hours: null, inspection_sample_rate_pct: 12.5, merge_distance_m: null });
    expect(change.risk_weights).toMatchObject({ severity: 40, traffic_volume: 0 });
    expect(configChange(ConfigFormSchema.parse({ authority_id: 'JRA' })).risk_weights).toBeNull();
  });

  test('names each value outside its allowed range', () => {
    const result = ConfigFormSchema.safeParse({ authority_id: 'JRA', acknowledgement_sla_hours: '721', merge_distance_m: '0', risk_weight_road_class: '101' });
    expect(result.success || issueMessages(result.error)).toEqual([
      'acknowledgement_sla_hours: Acknowledgement SLA (hours) must be from 1 to 720',
      'merge_distance_m: Merge distance (m) must be from 1 to 100',
      'risk_weight_road_class: Road class weight must be from 0 to 100',
    ]);
  });
});

test('role assignments carry an optional Authority and Contractor', () => {
  expect(AssignRoleFormSchema.parse({ user_id: A, role: 'roads_manager', authority_id: 'JRA', contractor_id: '' })).toEqual({
    user_id: A,
    role: 'roads_manager',
    authority_id: 'JRA',
    contractor_id: null,
  });
  expect(AssignRoleFormSchema.safeParse({ user_id: A, role: 'mayor' }).success).toBe(false);
});

test('a GeoJSON export names the nation, one Geographic_Unit or one Authority', () => {
  expect(GeoExportQuerySchema.parse({ kind: 'boundaries', geographic_unit_id: '', authority_id: '' })).toEqual({
    kind: 'boundaries',
    geographic_unit_id: null,
    authority_id: null,
  });
  expect(GeoExportQuerySchema.safeParse({ kind: 'road_segments', geographic_unit_id: 'GT', authority_id: 'JRA' }).success).toBe(false);
});
