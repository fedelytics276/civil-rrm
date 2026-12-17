import { describe, expect, test } from 'vitest';

import { SERVICE_NAMES } from './generated/index.js';
import { CampaignMetricsViewSchema, CampaignSchema, PrincipalViewSchema, ROLES } from './schemas.js';

const METRICS = {
  incidents: 12,
  open_backlog: 7,
  status_counts: { received: 1, verified: 2, assigned: 2, scheduled: 2, repaired: 3, closed: 2 },
  severity_mix: { Low: 1, Medium: 2, High: 2, Critical: 1, 'not graded': 1 },
  repaired: 5,
  repaired_within_sla: 4,
  sla_divisor: 5,
  sla_compliance_rate: '80.0',
  sla_breaches: 1,
  sla_breaches_open: 0,
  verified: 11,
  remotely_detected: 0,
  budget_allocation: '0.00',
  budget_allocation_unsplit: '0.00',
  spend: '1250.50',
  spend_percent_of_budget: 'no data',
  cost_per_repair: '250.10',
  paved_road_km: null,
  backlog_per_100km: 'no data',
  backlog_band: 'no data',
};

function unit(key: string, extra: Record<string, unknown> = {}) {
  return { key, geographic_unit_id: key, name: key, level: 'Province', metrics: METRICS, ...extra };
}

describe('CampaignMetricsViewSchema', () => {
  const view = {
    campaign_id: '4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10',
    campaign_name: 'Vala Zonke winter drive',
    campaign_status: 'active',
    last_updated: '2025-06-01T10:15:00+02:00',
    filters: { authorities: [], severities: ['High'], reported_from: null, reported_to: null, road_classes: [] },
    filters_applied: 'Severity: High',
    unit: unit('ZA', { level: 'National' }),
    path: [],
    groups: [
      {
        name: 'Province',
        units: [unit('GP', { children: [unit('GP-1', { access_limited: true, metrics: null })] })],
      },
    ],
    unlocated: unit('unlocated', { geographic_unit_id: null, level: null }),
    legend: {
      unit: 'open Campaign Incidents per 100 km of paved road',
      bands: [1, 2, 3, 4, 5].map((band) => ({ band, lower: String(band * 10), upper: null, label: `band ${String(band)}` })),
      no_data: 'paved road length zero or unknown',
    },
  };

  test('parses a nested view and fills optional fields with their defaults', () => {
    const parsed = CampaignMetricsViewSchema.parse(view);

    const province = parsed.groups[0]?.units[0];
    expect(province?.children[0]?.access_limited).toBe(true);
    expect(province?.children[0]?.metrics).toBeNull();
    expect(province?.municipality_type).toBeNull();
    expect(parsed.access_message).toBeNull();
    expect(parsed.unit.metrics?.backlog_band).toBe('no data');
  });

  test('rejects a legend with fewer than 5 bands and a non-decimal amount', () => {
    const result = CampaignMetricsViewSchema.safeParse({
      ...view,
      unit: unit('ZA', { metrics: { ...METRICS, spend: 'R1 250' } }),
      legend: { ...view.legend, bands: view.legend.bands.slice(0, 4) },
    });

    expect(result.success).toBe(false);
    const paths = result.error?.issues.map((issue) => issue.path.join('.'));
    expect(paths).toEqual(expect.arrayContaining(['unit.metrics.spend', 'legend.bands']));
  });
});

test('CampaignSchema parses a Campaign without participants', () => {
  const parsed = CampaignSchema.parse({
    campaign_id: '4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10',
    name: 'Winter drive',
    status: 'scheduled',
    scope_level: 'National',
    scope: [{ geographic_unit_id: 'ZA', name: 'South Africa', level: 'National' }],
    start_date: '2025-07-01',
    end_date: '2025-09-30',
    starts_at: '2025-07-01T00:00:00+02:00',
    ends_at: '2025-09-30T23:59:59+02:00',
    targets: [{ geographic_unit_id: 'ZA', name: 'South Africa', level: 'National', measure: 'incidents repaired', value: '5000' }],
    created_at: '2025-06-01T09:00:00+02:00',
    created_by: 'war-room-1',
  });

  expect(parsed.participants).toEqual([]);
  expect(parsed.targets[0]?.severity).toBeNull();
});

describe('PrincipalViewSchema', () => {
  test('accepts a contractor binding with a UUID and no Authority', () => {
    const parsed = PrincipalViewSchema.parse({
      subject: 'crew-7',
      roles: ['contractor'],
      bindings: [{ role: 'contractor', authority_id: null, contractor_id: '4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10' }],
      mfa: true,
      requires_mfa: true,
    });

    expect(parsed.bindings[0]?.contractor_id).toBe('4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10');
  });

  test('rejects a missing MFA flag and an unknown role', () => {
    const result = PrincipalViewSchema.safeParse({
      subject: 'x',
      roles: ['mayor'],
      bindings: [],
      requires_mfa: true,
    });

    expect(result.success).toBe(false);
    const paths = result.error?.issues.map((issue) => issue.path.join('.'));
    expect(paths).toEqual(expect.arrayContaining(['roles.0', 'mfa']));
  });
});

test('the client knows all 11 Platform roles', () => {
  expect(ROLES).toHaveLength(11);
});

test('a client is generated for every exported service', () => {
  expect(SERVICE_NAMES).toEqual([
    'campaigns',
    'common',
    'dashboard-aggregation',
    'dedup',
    'escalation',
    'finance',
    'geo-io',
    'qa',
    'reporting',
    'risk',
    'routing',
    'work-orders',
  ]);
});
