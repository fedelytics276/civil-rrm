// Zod validators for the operations portal pages: War_Room queues, triage, planning, Work_Orders,
// budgets and platform administration (task 13.4).
//
// Like schemas.ts, every schema is checked against its generated OpenAPI type with `satisfies`.
// Mutation outcomes the pages only confirm are checked against a `Pick` of the generated type, so
// a renamed or retyped field still fails `tsc` while unused fields are not carried.
import { z } from 'zod';
import type { common, dedup, escalation, finance, geoIo, risk, routing, workOrders } from './generated/index.js';
import { GeographicLevelSchema, IncidentStatusSchema, RoleSchema, SeveritySchema } from './schemas.js';

type DedupSchemas = dedup.components['schemas'];
type RoutingSchemas = routing.components['schemas'];
type GeoSchemas = geoIo.components['schemas'];
type EscalationSchemas = escalation.components['schemas'];
type RiskSchemas = risk.components['schemas'];
type WorkOrderSchemas = workOrders.components['schemas'];
type FinanceSchemas = finance.components['schemas'];
type CommonSchemas = common.components['schemas'];

const timestamp = z.iso.datetime({ offset: true });
const decimal = z.string().regex(/^-?\d+(\.\d+)?$/, 'expected a decimal number');

// --- Triage_Officer (Requirements 5.5-5.7) --------------------------------------------------------

/** The rejection reasons a Triage_Officer may give for an Incident (5.5, 5.8). */
export const INCIDENT_REJECTION_REASONS = ['not a pothole', 'duplicate', 'private property'] as const;
export type IncidentRejectionReason = (typeof INCIDENT_REJECTION_REASONS)[number];
INCIDENT_REJECTION_REASONS satisfies readonly DedupSchemas['RejectionReason'][];

export const TriageQueueItemSchema = z.object({
  incident_id: z.uuid(),
  reference_number: z.string(),
  status: IncidentStatusSchema,
  linked_report_count: z.number().int().nonnegative(),
  reported_at: timestamp,
  longitude: z.number(),
  latitude: z.number(),
  municipality_id: z.string().nullable(),
  settlement_area_id: z.string().nullable(),
}) satisfies z.ZodType<DedupSchemas['TriageQueueItem']>;
export type TriageQueueItem = z.infer<typeof TriageQueueItemSchema>;

/** `GET /triage/incidents` (dedup service). */
export const TriageIncidentQueueSchema = z.object({
  authority_id: z.string(),
  total: z.number().int().nonnegative(),
  items: z.array(TriageQueueItemSchema),
}) satisfies z.ZodType<DedupSchemas['TriageIncidentQueue']>;
export type TriageIncidentQueue = z.infer<typeof TriageIncidentQueueSchema>;

export const IncidentTriageOutcomeSchema = z.object({
  incident_id: z.uuid(),
  status: IncidentStatusSchema,
  linked_report_count: z.number().int().nonnegative(),
}) satisfies z.ZodType<Pick<DedupSchemas['IncidentTriageOutcome'], 'incident_id' | 'status' | 'linked_report_count'>>;

export const IncidentMergeOutcomeSchema = z.object({
  surviving_incident_id: z.uuid(),
  duplicate_incident_id: z.uuid(),
  linked_report_count: z.number().int().nonnegative(),
}) satisfies z.ZodType<
  Pick<DedupSchemas['IncidentMergeOutcome'], 'surviving_incident_id' | 'duplicate_incident_id' | 'linked_report_count'>
>;

// --- War_Room triage queue, escalations and disputes (1.7, 6.5, 6.8, 6.9, 8.4) ----------------------

export const TriageReasonSchema = z.enum([
  'unlocated',
  'ambiguous ownership',
  'no road match',
  'routing blocked',
]) satisfies z.ZodType<RoutingSchemas['TriageReason']>;
export type TriageReason = z.infer<typeof TriageReasonSchema>;

export const RoutingTriageItemSchema = z.object({
  incident_id: z.uuid(),
  reason: TriageReasonSchema,
  status: IncidentStatusSchema,
  severity: SeveritySchema.nullable(),
  longitude: z.number(),
  latitude: z.number(),
  verified_at: timestamp.nullable(),
  queued_at: timestamp,
  detail: z.record(z.string(), z.unknown()),
}) satisfies z.ZodType<RoutingSchemas['RoutingTriageItem']>;
export type RoutingTriageItem = z.infer<typeof RoutingTriageItemSchema>;

/** `GET /triage/routing` (routing service). */
export const RoutingTriageQueueSchema = z.object({
  counts: z.record(z.string(), z.number().int().nonnegative()),
  items: z.array(RoutingTriageItemSchema),
}) satisfies z.ZodType<RoutingSchemas['RoutingTriageQueue']>;
export type RoutingTriageQueue = z.infer<typeof RoutingTriageQueueSchema>;

export const UnlocatedQueueItemSchema = z.object({
  incident_id: z.uuid(),
  status: IncidentStatusSchema,
  longitude: z.number(),
  latitude: z.number(),
  created_at: timestamp,
  queued_at: timestamp,
  cause: z.string().nullable().default(null),
  candidate_municipality_ids: z.array(z.string()),
}) satisfies z.ZodType<GeoSchemas['UnlocatedQueueItem']>;
export type UnlocatedQueueItem = z.infer<typeof UnlocatedQueueItemSchema>;

/** `GET /triage/unlocated` (geo-io service). */
export const UnlocatedQueueSchema = z.object({
  unlocated_count: z.number().int().nonnegative(),
  items: z.array(UnlocatedQueueItemSchema),
}) satisfies z.ZodType<GeoSchemas['UnlocatedQueue']>;
export type UnlocatedQueue = z.infer<typeof UnlocatedQueueSchema>;

export const IncidentGeographySchema = z.object({
  incident_id: z.uuid(),
  province_id: z.string().nullable(),
  municipality_id: z.string().nullable(),
  settlement_area_id: z.string().nullable(),
  is_unlocated: z.boolean(),
}) satisfies z.ZodType<GeoSchemas['IncidentGeography']>;

export const AuthorityAssignmentSchema = z.object({
  incident_id: z.uuid(),
  authority_id: z.string(),
  status: IncidentStatusSchema,
}) satisfies z.ZodType<Pick<RoutingSchemas['AuthorityAssignment'], 'incident_id' | 'authority_id' | 'status'>>;

export const WarRoomEscalationItemSchema = z.object({
  incident_id: z.uuid(),
  authority_id: z.string(),
  severity: SeveritySchema.nullable(),
  assigned_at: timestamp,
  acknowledgement_sla_hours: z.number().int().positive(),
  escalated_at: timestamp,
  due_at: timestamp,
}) satisfies z.ZodType<EscalationSchemas['WarRoomEscalationItem']>;
export type WarRoomEscalationItem = z.infer<typeof WarRoomEscalationItemSchema>;

/** `GET /escalations/war-room` (escalation service). */
export const WarRoomEscalationQueueSchema = z.object({
  total: z.number().int().nonnegative(),
  items: z.array(WarRoomEscalationItemSchema),
}) satisfies z.ZodType<EscalationSchemas['WarRoomEscalationQueue']>;
export type WarRoomEscalationQueue = z.infer<typeof WarRoomEscalationQueueSchema>;

export const OwnershipDisputeSchema = z.object({
  id: z.uuid(),
  incident_id: z.uuid(),
  disputing_authority_id: z.string(),
  disputed_by: z.string(),
  proposed_authority_id: z.string(),
  reason: z.string(),
  road_segment_id: z.string().nullable(),
  status: z.enum(['open', 'resolved']),
  created_at: timestamp,
  resolution: z.enum(['reassigned', 'confirmed']).nullable().default(null),
  resolved_authority_id: z.string().nullable().default(null),
  resolved_at: timestamp.nullable().default(null),
  resolved_by: z.string().nullable().default(null),
}) satisfies z.ZodType<RoutingSchemas['OwnershipDispute']>;
export type OwnershipDispute = z.infer<typeof OwnershipDisputeSchema>;

export const DisputeQueueItemSchema = z.object({
  dispute: OwnershipDisputeSchema,
  incident_status: IncidentStatusSchema,
  severity: SeveritySchema.nullable(),
  longitude: z.number(),
  latitude: z.number(),
  war_room_notified_at: timestamp.nullable(),
}) satisfies z.ZodType<RoutingSchemas['DisputeQueueItem']>;
export type DisputeQueueItem = z.infer<typeof DisputeQueueItemSchema>;

/** `GET /triage/ownership-disputes` (routing service). */
export const DisputeQueueSchema = z.object({
  open_count: z.number().int().nonnegative(),
  items: z.array(DisputeQueueItemSchema),
}) satisfies z.ZodType<RoutingSchemas['DisputeQueue']>;
export type DisputeQueue = z.infer<typeof DisputeQueueSchema>;

export const DisputeResolutionResultSchema = z.object({
  incident_authority_id: z.string(),
  road_ownership_map_updated: z.boolean(),
}) satisfies z.ZodType<
  Pick<RoutingSchemas['DisputeResolutionResult'], 'incident_authority_id' | 'road_ownership_map_updated'>
>;

// --- Roads_Manager planning, Work_Orders and budgets (9.5, 9.6, 10.1, 12.1) -----------------------

export const RiskFactorSchema = z.enum([
  'severity',
  'traffic_volume',
  'road_class',
  'speed_limit',
  'proximity_schools',
  'proximity_clinics',
  'proximity_freight_routes',
  'damage_reports',
]) satisfies z.ZodType<RiskSchemas['RiskFactor']>;
export type RiskFactor = z.infer<typeof RiskFactorSchema>;

export const RankedIncidentSchema = z.object({
  rank: z.number().int().positive(),
  incident_id: z.uuid(),
  status: IncidentStatusSchema,
  severity: SeveritySchema.nullable(),
  risk_score: z.number().int().min(0).max(100).nullable(),
  risk_partial: z.boolean(),
  risk_missing_factors: z.array(RiskFactorSchema),
  risk_calculated_at: timestamp.nullable(),
  risk_recalculation_pending: z.boolean(),
  reported_at: timestamp,
  longitude: z.number(),
  latitude: z.number(),
  work_package_id: z.uuid().nullable(),
}) satisfies z.ZodType<RiskSchemas['RankedIncident']>;
export type RankedIncident = z.infer<typeof RankedIncidentSchema>;

/** `GET /planning/ranked-incidents` (risk service). */
export const RankedIncidentListSchema = z.object({
  authority_id: z.string(),
  total: z.number().int().nonnegative(),
  items: z.array(RankedIncidentSchema),
}) satisfies z.ZodType<RiskSchemas['RankedIncidentList']>;
export type RankedIncidentList = z.infer<typeof RankedIncidentListSchema>;

export const WorkPackageSchema = z.object({
  work_package_id: z.uuid(),
  authority_id: z.string(),
  distance_m: z.number().int(),
  incident_ids: z.array(z.uuid()),
}) satisfies z.ZodType<Pick<RiskSchemas['WorkPackage'], 'work_package_id' | 'authority_id' | 'distance_m' | 'incident_ids'>>;
export type WorkPackage = z.infer<typeof WorkPackageSchema>;

export const WorkOrderSchema = z.object({
  work_order_id: z.uuid(),
  authority_id: z.string(),
  contractor_id: z.uuid(),
  incident_ids: z.array(z.uuid()),
}) satisfies z.ZodType<Pick<WorkOrderSchemas['WorkOrder'], 'work_order_id' | 'authority_id' | 'contractor_id' | 'incident_ids'>>;
export type WorkOrder = z.infer<typeof WorkOrderSchema>;

export const BudgetSplitSchema = z.object({
  geographic_unit_id: z.string(),
  name: z.string(),
  level: GeographicLevelSchema,
  amount: decimal,
}) satisfies z.ZodType<FinanceSchemas['BudgetSplit']>;
export type BudgetSplit = z.infer<typeof BudgetSplitSchema>;

/** `GET` and `PUT /authorities/{id}/budget-allocations/{year}` (finance service). */
export const BudgetAllocationSchema = z.object({
  authority_id: z.string(),
  financial_year: z.object({
    start_year: z.number().int(),
    start_month: z.number().int(),
    starts_on: z.iso.date(),
    ends_on: z.iso.date(),
    label: z.string(),
  }),
  amount: decimal,
  splits: z.array(BudgetSplitSchema).default([]),
  recorded_at: timestamp,
  recorded_by: z.string(),
  updated_at: timestamp,
  updated_by: z.string(),
  unsplit_amount: decimal,
}) satisfies z.ZodType<FinanceSchemas['BudgetAllocation']>;
export type BudgetAllocation = z.infer<typeof BudgetAllocationSchema>;

/** `GET /authorities/{id}/finance` (finance service): the financial year, Budget_Allocation and Spend. */
export const FinanceSummarySchema = z.object({
  authority_id: z.string(),
  authority_name: z.string(),
  financial_year: BudgetAllocationSchema.shape.financial_year,
  budget_allocation: decimal.nullable(),
  spend: decimal,
  percentage_used_display: z.string(),
  no_budget_recorded: z.boolean(),
}) satisfies z.ZodType<
  Pick<
    FinanceSchemas['FinanceSummary'],
    'authority_id' | 'authority_name' | 'financial_year' | 'budget_allocation' | 'spend' | 'percentage_used_display' | 'no_budget_recorded'
  >
>;
export type FinanceSummary = z.infer<typeof FinanceSummarySchema>;

// --- Platform_Administrator (7.9, 17.9, 18.1) ------------------------------------------------------

const optionalNumber = z.number().nullable().default(null);

export const AuthorityConfigValuesSchema = z.object({
  acknowledgement_sla_hours: optionalNumber,
  repair_sla_low_hours: optionalNumber,
  repair_sla_medium_hours: optionalNumber,
  repair_sla_high_hours: optionalNumber,
  repair_sla_critical_hours: optionalNumber,
  merge_distance_m: optionalNumber,
  inspection_sample_rate_pct: optionalNumber,
  warranty_period_months: optionalNumber,
  risk_weights: z.record(z.string(), z.number()).nullable().default(null),
}) satisfies z.ZodType<
  Pick<
    CommonSchemas['AuthorityConfigValues'],
    | 'acknowledgement_sla_hours'
    | 'repair_sla_low_hours'
    | 'repair_sla_medium_hours'
    | 'repair_sla_high_hours'
    | 'repair_sla_critical_hours'
    | 'merge_distance_m'
    | 'inspection_sample_rate_pct'
    | 'warranty_period_months'
    | 'risk_weights'
  >
>;
export type AuthorityConfigValues = z.infer<typeof AuthorityConfigValuesSchema>;

export const MissingValueSchema = z.object({
  field: z.string(),
  label: z.string(),
  allowed_range: z.string(),
}) satisfies z.ZodType<CommonSchemas['MissingValueOut']>;

export const RoutingStatusSchema = z.object({
  authority_id: z.string(),
  blocked: z.boolean(),
  missing: z.array(MissingValueSchema),
}) satisfies z.ZodType<CommonSchemas['RoutingStatusOut']>;
export type RoutingStatus = z.infer<typeof RoutingStatusSchema>;
export const RoutingStatusListSchema = z.array(RoutingStatusSchema);

/** `GET` and `PUT /authorities/{id}/config` (common service), limited to the values 18.1 names. */
export const AuthorityConfigSchema = z.object({
  authority_id: z.string(),
  version: z.number().int(),
  configured: AuthorityConfigValuesSchema,
  effective: z.object({
    acknowledgement_sla_hours: z.number().nullable(),
    repair_sla_low_hours: z.number().nullable(),
    repair_sla_medium_hours: z.number(),
    repair_sla_high_hours: z.number(),
    repair_sla_critical_hours: z.number(),
    merge_distance_m: z.number(),
    inspection_sample_rate_pct: z.number(),
    warranty_period_months: z.number(),
    risk_weights: z.record(z.string(), z.number()),
    defaulted: z.array(z.string()),
  }),
  routing: RoutingStatusSchema,
  updated_at: timestamp.nullable(),
  updated_by: z.string().nullable(),
}) satisfies z.ZodType<
  Omit<CommonSchemas['AuthorityConfigOut'], 'configured' | 'effective'> & {
    configured: Pick<CommonSchemas['AuthorityConfigValues'], keyof AuthorityConfigValues>;
    effective: Pick<
      CommonSchemas['EffectiveConfig'],
      | 'acknowledgement_sla_hours'
      | 'repair_sla_low_hours'
      | 'repair_sla_medium_hours'
      | 'repair_sla_high_hours'
      | 'repair_sla_critical_hours'
      | 'merge_distance_m'
      | 'inspection_sample_rate_pct'
      | 'warranty_period_months'
      | 'risk_weights'
      | 'defaulted'
    >;
  }
>;
export type AuthorityConfig = z.infer<typeof AuthorityConfigSchema>;

export const StoredRoleBindingSchema = z.object({
  binding_id: z.uuid(),
  user_id: z.uuid(),
  role: RoleSchema,
  authority_id: z.string().nullable(),
  contractor_id: z.uuid().nullable(),
}) satisfies z.ZodType<CommonSchemas['StoredRoleBindingView']>;
export type StoredRoleBinding = z.infer<typeof StoredRoleBindingSchema>;

export const UserAccountSchema = z.object({
  user_id: z.uuid(),
  subject: z.string(),
  display_name: z.string().nullable(),
  is_active: z.boolean(),
  bindings: z.array(StoredRoleBindingSchema),
}) satisfies z.ZodType<CommonSchemas['UserAccountView']>;
export type UserAccount = z.infer<typeof UserAccountSchema>;
/** `GET /admin/users` (common service). */
export const UserAccountListSchema = z.array(UserAccountSchema);

export const RecordCountsSchema = z.object({
  added: z.number().int().nonnegative(),
  changed: z.number().int().nonnegative(),
  unchanged: z.number().int().nonnegative(),
}) satisfies z.ZodType<GeoSchemas['RecordCounts']>;

/** `POST /geo/import` (geo-io service): the counts shown after an import (7.9). */
export const GeoImportResultSchema = z.object({
  import_id: z.uuid(),
  applied_at: timestamp,
  applied_by: z.string(),
  road_segments: RecordCountsSchema,
  boundaries: RecordCountsSchema,
  removed_geographic_unit_ids: z.array(z.string()).default([]),
}) satisfies z.ZodType<GeoSchemas['GeoImportResult']>;
export type GeoImportResult = z.infer<typeof GeoImportResultSchema>;

export const GEO_EXPORT_KINDS = ['road_segments', 'boundaries'] as const satisfies readonly GeoSchemas['ExportKind'][];
export type GeoExportKind = (typeof GEO_EXPORT_KINDS)[number];
