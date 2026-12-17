import type { CampaignMetricsView, UnitMetrics, UnitView } from '@roadfix/api-client';
import { describe, expect, test } from 'vitest';

import {
  EMPTY_FILTERS,
  canDrillDown,
  defaultCampaignId,
  filterErrors,
  formatPercent,
  formatRand,
  formatSast,
  formatTargetValue,
  formatVariancePercent,
  mapEntries,
  metricsQuery,
  metricsSearchParams,
  parseAuthorityList,
  parseSelection,
  selectionSearchParams,
} from './campaign-dashboard';

const CAMPAIGN = '4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10';

describe('parseSelection', () => {
  test('reads the campaign, unit and every filter', () => {
    const selection = parseSelection(
      new URLSearchParams(
        `campaign=${CAMPAIGN.toUpperCase()}&unit=GP&authority=GP-DRT&authority=SANRAL&severity=High&severity=Low` +
          '&reported_from=2025-01-01&reported_to=2025-03-31&road_class=3&road_class=1',
      ),
    );

    expect(selection).toEqual({
      campaignId: CAMPAIGN,
      unit: 'GP',
      filters: {
        authorities: ['GP-DRT', 'SANRAL'],
        severities: ['Low', 'High'],
        reportedFrom: '2025-01-01',
        reportedTo: '2025-03-31',
        roadClasses: [1, 3],
      },
    });
  });

  test('drops invalid values instead of passing them to the service', () => {
    const selection = parseSelection({
      campaign: 'not-a-uuid',
      unit: '   ',
      authority: ['', 'x'.repeat(201)],
      severity: ['Extreme'],
      reported_from: '2025-02-30',
      road_class: ['0', '6', 'two'],
    });

    expect(selection).toEqual({ campaignId: null, unit: null, filters: EMPTY_FILTERS });
  });

  test('round-trips through the page search parameters', () => {
    const selection = {
      campaignId: CAMPAIGN,
      unit: 'GP:Urban',
      filters: { authorities: ['A1'], severities: ['Critical' as const], reportedFrom: null, reportedTo: '2025-05-01', roadClasses: [5] },
    };

    expect(parseSelection(selectionSearchParams(selection))).toEqual(selection);
  });
});

test('metricsQuery sends only the applied filters', () => {
  expect(metricsQuery(null, EMPTY_FILTERS)).toEqual({});
  expect(metricsQuery('GP', { ...EMPTY_FILTERS, severities: ['High'], roadClasses: [2] })).toEqual({
    unit: 'GP',
    severity: ['High'],
    road_class: [2],
  });
  expect(metricsSearchParams('GP', { ...EMPTY_FILTERS, authorities: ['A', 'B'] }).toString()).toBe('unit=GP&authority=A&authority=B');
});

test('parseAuthorityList splits on commas and spaces and removes repeats', () => {
  expect(parseAuthorityList(' SANRAL, GP-DRT  SANRAL,,')).toEqual(['SANRAL', 'GP-DRT']);
});

test('filterErrors rejects a reported-to date before the reported-from date', () => {
  expect(filterErrors({ ...EMPTY_FILTERS, reportedFrom: '2025-03-01', reportedTo: '2025-02-01' })).toHaveLength(1);
  expect(filterErrors({ ...EMPTY_FILTERS, reportedFrom: '2025-03-01', reportedTo: '2025-03-01' })).toEqual([]);
});

test('defaultCampaignId prefers the latest active Campaign, then the latest closed one', () => {
  const a = { campaign_id: 'a', status: 'scheduled' as const };
  const b = { campaign_id: 'b', status: 'closed' as const };
  const c = { campaign_id: 'c', status: 'active' as const };

  expect(defaultCampaignId([a, b, c])).toBe('c');
  expect(defaultCampaignId([a, b])).toBe('b');
  expect(defaultCampaignId([a])).toBeNull();
});

describe('formatting', () => {
  test('shows "no data" values as null so the shared indicator is rendered', () => {
    expect(formatPercent('no data')).toBeNull();
    expect(formatRand('no data')).toBeNull();
  });

  test('formats percentages to one decimal place and Rand amounts with cents', () => {
    expect(formatPercent('80')).toMatch(/^80[.,]0%$/);
    expect(formatRand('1250.5')).toMatch(/^R\s?1\s?250[.,]50$/u);
  });

  test('shows times in SAST', () => {
    expect(formatSast('2025-06-01T08:15:00Z')).toMatch(/10:15 SAST$/);
  });

  test('formats targets in their measure, signing variances and passing "no target" through', () => {
    expect(formatTargetValue('incidents repaired', 'no target')).toBe('no target');
    expect(formatTargetValue('median repair time', '36.25')).toMatch(/^36[.,]3 h$/);
    expect(formatTargetValue('SLA compliance rate', '2.5', true)).toMatch(/^\+2[.,]5 pp$/);
    expect(formatTargetValue('incidents repaired', '-12', true)).toBe('-12');
    expect(formatVariancePercent('no data')).toBe('no data');
    expect(formatVariancePercent('4')).toMatch(/^\+4[.,]0%$/);
  });
});

// --- Layout ---------------------------------------------------------------------------------

const METRICS: UnitMetrics = {
  incidents: 1,
  open_backlog: 1,
  status_counts: {},
  severity_mix: {},
  repaired: 0,
  repaired_within_sla: 0,
  sla_divisor: 0,
  sla_compliance_rate: 'no data',
  sla_breaches: 0,
  sla_breaches_open: 0,
  verified: 1,
  remotely_detected: 0,
  budget_allocation: '0.00',
  budget_allocation_unsplit: '0.00',
  spend: '0.00',
  spend_percent_of_budget: 'no data',
  cost_per_repair: 'no data',
  paved_road_km: '10.0',
  backlog_per_100km: '10.0',
  backlog_band: 2,
};

function unit(id: string, extra: Partial<UnitView> = {}): UnitView {
  return {
    key: id,
    geographic_unit_id: id,
    name: id,
    level: 'Municipality',
    municipality_type: null,
    settlement_area: null,
    parent_id: null,
    parent_name: null,
    access_limited: false,
    metrics: METRICS,
    targets: [],
    children: [],
    ...extra,
  };
}

function view(selected: UnitView, groups: CampaignMetricsView['groups']): CampaignMetricsView {
  return {
    campaign_id: CAMPAIGN,
    campaign_name: 'Drive',
    campaign_status: 'active',
    last_updated: '2025-06-01T10:00:00+02:00',
    filters: { authorities: [], severities: [], reported_from: null, reported_to: null, road_classes: [] },
    filters_applied: 'none',
    unit: selected,
    path: [],
    groups,
    unlocated: null,
    legend: { unit: 'per 100 km', bands: [], no_data: 'unknown' },
    access_message: null,
  };
}

test('mapEntries draws a Province as its Metros and Locals, never District and Local together', () => {
  const province = unit('GP', { level: 'Province' });
  const metro = unit('JHB', { municipality_type: 'Metro' });
  const local = unit('L1', { municipality_type: 'Local', metrics: { ...METRICS, backlog_band: 'no data' } });
  const district = unit('D1', { municipality_type: 'District', children: [local] });
  const limited = unit('L2', { municipality_type: 'Local', access_limited: true, metrics: null });
  const otherDistrict = unit('D2', { municipality_type: 'District', children: [limited] });

  expect(
    mapEntries(
      view(province, [
        { name: 'Metro', units: [metro] },
        { name: 'District', units: [district, otherDistrict] },
      ]),
    ),
  ).toEqual([
    { id: 'JHB', band: 2 },
    { id: 'L1', band: 'no data' },
  ]);
});

test('mapEntries leaves out District Urban/Rural totals and falls back to the selected unit', () => {
  const district = unit('D1', { municipality_type: 'District' });
  const urbanTotal = unit('D1:Urban', { geographic_unit_id: null, level: 'Settlement_Area', settlement_area: 'Urban' });

  expect(mapEntries(view(district, [{ name: 'Settlement_Area', units: [urbanTotal] }]))).toEqual([{ id: 'D1', band: 2 }]);
});

test('canDrillDown allows Geographic_Units above Settlement_Area that the user may view', () => {
  expect(canDrillDown(unit('GP', { level: 'Province' }))).toBe(true);
  expect(canDrillDown(unit('JHB', { municipality_type: 'Metro' }))).toBe(true);
  expect(canDrillDown(unit('JHB-U', { level: 'Settlement_Area', settlement_area: 'Urban' }))).toBe(false);
  expect(canDrillDown(unit('D1:Rural', { geographic_unit_id: null, level: 'Settlement_Area' }))).toBe(false);
  expect(canDrillDown(unit('L2', { access_limited: true, metrics: null }))).toBe(false);
});
