import { expect, test } from 'vitest';
import {
  AuthorityConfigSchema,
  DisputeQueueSchema,
  GeoImportResultSchema,
  TriageIncidentQueueSchema,
  UserAccountListSchema,
} from './operations-schemas.js';

const ID = '1f0e6a4e-2b1c-4c3d-9e8f-0a1b2c3d4e5f';
const AT = '2026-06-01T09:00:00+02:00';

test('the triage queue parses and strips fields the portal does not know', () => {
  const parsed = TriageIncidentQueueSchema.parse({
    authority_id: 'JRA',
    total: 1,
    items: [
      {
        incident_id: ID,
        reference_number: 'RF-1',
        status: 'received',
        linked_report_count: 2,
        reported_at: AT,
        longitude: 28.1,
        latitude: -26.2,
        municipality_id: 'JHB',
        settlement_area_id: 'JHB-U',
        internal: 'dropped',
      },
    ],
  });
  expect(parsed.items[0]).not.toHaveProperty('internal');
  expect(TriageIncidentQueueSchema.safeParse({ authority_id: 'JRA', total: 1, items: [{ incident_id: 'x' }] }).success).toBe(false);
});

test('optional dispute resolution fields default to null', () => {
  const queue = DisputeQueueSchema.parse({
    open_count: 1,
    items: [
      {
        dispute: {
          id: ID,
          incident_id: ID,
          disputing_authority_id: 'JRA',
          disputed_by: 'to-1',
          proposed_authority_id: 'SANRAL',
          reason: 'National road',
          road_segment_id: null,
          status: 'open',
          created_at: AT,
        },
        incident_status: 'assigned',
        severity: 'High',
        longitude: 28.1,
        latitude: -26.2,
        war_room_notified_at: null,
      },
    ],
  });
  expect(queue.items[0]?.dispute.resolution).toBeNull();
});

test('Authority configuration, users and import results parse', () => {
  const config = AuthorityConfigSchema.parse({
    authority_id: 'JRA',
    version: 3,
    configured: { acknowledgement_sla_hours: 24, review_threshold: 50 },
    effective: {
      acknowledgement_sla_hours: 24,
      repair_sla_low_hours: null,
      repair_sla_medium_hours: 720,
      repair_sla_high_hours: 168,
      repair_sla_critical_hours: 72,
      merge_distance_m: 15,
      inspection_sample_rate_pct: 10,
      warranty_period_months: 12,
      risk_weights: { severity: 40 },
      defaulted: ['merge_distance_m'],
      missing: ['repair_sla_low_hours'],
    },
    routing: { authority_id: 'JRA', blocked: true, missing: [{ field: 'repair_sla_low_hours', label: 'Low repair SLA', allowed_range: '1 to 8760 hours' }] },
    updated_at: AT,
    updated_by: 'admin-1',
  });
  expect(config.configured).toMatchObject({ acknowledgement_sla_hours: 24, merge_distance_m: null });
  expect(
    UserAccountListSchema.parse([
      { user_id: ID, subject: 'rm-1', display_name: null, is_active: true, bindings: [{ binding_id: ID, user_id: ID, role: 'roads_manager', authority_id: 'JRA', contractor_id: null }] },
    ])[0]?.bindings[0]?.role,
  ).toBe('roads_manager');
  expect(
    GeoImportResultSchema.parse({
      import_id: ID,
      applied_at: AT,
      applied_by: 'admin-1',
      road_segments: { added: 2, changed: 1, unchanged: 0 },
      boundaries: { added: 0, changed: 0, unchanged: 0 },
    }).removed_geographic_unit_ids,
  ).toEqual([]);
});
