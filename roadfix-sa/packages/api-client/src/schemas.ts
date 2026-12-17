// Zod validators for responses at the client boundary.
//
// Each schema is checked against the generated OpenAPI type with `satisfies`, so a service change
// that adds, removes or retypes a field breaks `tsc` here until the validator is updated. Unknown
// keys are stripped, so the parsed value only ever carries fields the front end knows about.
import { z } from 'zod';

import type { campaigns, common, dashboardAggregation } from './generated/index.js';

type CommonSchemas = common.components['schemas'];
type CampaignSchemas = campaigns.components['schemas'];
type DashboardSchemas = dashboardAggregation.components['schemas'];

/** The 11 Platform roles (Requirements 17.1 and 28.1), in the order the services declare them. */
export const RoleSchema = z.enum([
  'public_reporter',
  'triage_officer',
  'roads_manager',
  'inspector',
  'contractor',
  'war_room_operator',
  'auditor',
  'platform_administrator',
  'drone_operator',
  'information_officer',
  'model_reviewer',
]) satisfies z.ZodType<CommonSchemas['Role']>;

export type Role = z.infer<typeof RoleSchema>;

export const ROLES: readonly Role[] = RoleSchema.options;

export const RoleBindingViewSchema = z.object({
  role: RoleSchema,
  authority_id: z.string().nullable(),
  contractor_id: z.uuid().nullable(),
}) satisfies z.ZodType<CommonSchemas['RoleBindingView']>;

export type RoleBindingView = z.infer<typeof RoleBindingViewSchema>;

/** `GET /auth/me`: the signed-in caller's roles, used by the portals only for navigation. */
export const PrincipalViewSchema = z.object({
  subject: z.string().min(1),
  roles: z.array(RoleSchema),
  bindings: z.array(RoleBindingViewSchema),
  mfa: z.boolean(),
  requires_mfa: z.boolean(),
}) satisfies z.ZodType<CommonSchemas['PrincipalView']>;

export type PrincipalView = z.infer<typeof PrincipalViewSchema>;

/** FastAPI request-validation error body (HTTP 422): one entry per failing field. */
export const HttpValidationErrorSchema = z.object({
  detail: z.array(
    z.object({
      loc: z.array(z.union([z.string(), z.number()])),
      msg: z.string(),
      type: z.string(),
    }),
  ),
});

export type HttpValidationError = z.infer<typeof HttpValidationErrorSchema>;

/** Error body raised with `HTTPException(detail=...)`: a message or a structured detail. */
export const HttpErrorSchema = z.object({ detail: z.unknown() });

// --- Campaigns and the Campaign_Dashboard metrics (Requirements 2 and 3) --------------------------

/** Text the services send in place of a ratio whose divisor is zero (Requirements 3.7, 3.8). */
export const NO_DATA_VALUE = 'no data';
/** Text the services send in place of a target and variance when no target is set (3.10). */
export const NO_TARGET_VALUE = 'no target';

/** A Pydantic `Decimal` serialised as a JSON string, for example `"1250.50"` or `"-3.2"`. */
export const DecimalStringSchema = z.string().regex(/^-?\d+(\.\d+)?([eE][+-]?\d+)?$/, 'expected a decimal number');

const decimalOr = <const T extends string>(literal: T) => z.union([z.literal(literal), DecimalStringSchema]);

export const SeveritySchema = z.enum(['Low', 'Medium', 'High', 'Critical']) satisfies z.ZodType<
  DashboardSchemas['Severity']
>;
export type Severity = z.infer<typeof SeveritySchema>;
export const SEVERITIES: readonly Severity[] = SeveritySchema.options;

export const IncidentStatusSchema = z.enum([
  'received',
  'verified',
  'assigned',
  'scheduled',
  'repaired',
  'closed',
  'rejected',
]) satisfies z.ZodType<DashboardSchemas['IncidentStatus']>;
export type IncidentStatus = z.infer<typeof IncidentStatusSchema>;

// The campaigns and dashboard services share one CampaignStatus enum.
export const CampaignStatusSchema = z.enum(['scheduled', 'active', 'closed']) satisfies z.ZodType<
  CampaignSchemas['CampaignStatus']
>;
export type CampaignStatus = z.infer<typeof CampaignStatusSchema>;

export const GeographicLevelSchema = z.enum(['National', 'Province', 'Municipality', 'Settlement_Area']) satisfies z.ZodType<
  DashboardSchemas['GeographicLevel']
>;
export type GeographicLevel = z.infer<typeof GeographicLevelSchema>;

export const MunicipalityTypeSchema = z.enum(['Metro', 'District', 'Local']) satisfies z.ZodType<
  DashboardSchemas['MunicipalityType']
>;
export type MunicipalityType = z.infer<typeof MunicipalityTypeSchema>;

export const SettlementAreaSchema = z.enum(['Urban', 'Rural']) satisfies z.ZodType<DashboardSchemas['SettlementArea']>;
export type SettlementArea = z.infer<typeof SettlementAreaSchema>;

export const CampaignTargetMeasureSchema = z.enum([
  'incidents repaired',
  'median repair time',
  'SLA compliance rate',
]) satisfies z.ZodType<DashboardSchemas['CampaignTargetMeasure']>;
export type CampaignTargetMeasure = z.infer<typeof CampaignTargetMeasureSchema>;

export const CampaignScopeUnitSchema = z.object({
  geographic_unit_id: z.string(),
  name: z.string(),
  level: GeographicLevelSchema,
}) satisfies z.ZodType<CampaignSchemas['CampaignScopeUnit']>;

export const CampaignTargetSchema = z.object({
  geographic_unit_id: z.string(),
  name: z.string(),
  level: GeographicLevelSchema,
  measure: CampaignTargetMeasureSchema,
  severity: SeveritySchema.nullable().default(null),
  value: DecimalStringSchema,
}) satisfies z.ZodType<CampaignSchemas['CampaignTarget']>;

export const CampaignParticipantSchema = z.object({
  campaign_id: z.uuid(),
  authority_id: z.string(),
  authority_name: z.string(),
  confirmed_on: z.iso.date(),
  confirmed_at: z.iso.datetime({ offset: true }),
  confirmed_by: z.string(),
}) satisfies z.ZodType<CampaignSchemas['CampaignParticipant']>;

/** `GET /campaigns` and `GET /campaigns/{id}` (campaigns service). */
export const CampaignSchema = z.object({
  campaign_id: z.uuid(),
  name: z.string(),
  status: CampaignStatusSchema,
  scope_level: GeographicLevelSchema,
  scope: z.array(CampaignScopeUnitSchema),
  start_date: z.iso.date(),
  end_date: z.iso.date(),
  starts_at: z.iso.datetime({ offset: true }),
  ends_at: z.iso.datetime({ offset: true }),
  targets: z.array(CampaignTargetSchema),
  participants: z.array(CampaignParticipantSchema).default([]),
  notified_authorities: z.array(z.string()).default([]),
  created_at: z.iso.datetime({ offset: true }),
  created_by: z.string(),
  activated_at: z.iso.datetime({ offset: true }).nullable().default(null),
  closed_at: z.iso.datetime({ offset: true }).nullable().default(null),
  metrics_frozen_at: z.iso.datetime({ offset: true }).nullable().default(null),
}) satisfies z.ZodType<CampaignSchemas['Campaign']>;
export type Campaign = z.infer<typeof CampaignSchema>;

export const CampaignListSchema = z.array(CampaignSchema);

export const BacklogBandSchema = z.object({
  band: z.number().int().positive(),
  lower: DecimalStringSchema,
  upper: DecimalStringSchema.nullable(),
  label: z.string(),
}) satisfies z.ZodType<DashboardSchemas['BacklogBand']>;
export type BacklogBand = z.infer<typeof BacklogBandSchema>;

export const MapLegendSchema = z.object({
  unit: z.string(),
  bands: z.array(BacklogBandSchema).min(5),
  no_data: z.string(),
}) satisfies z.ZodType<DashboardSchemas['MapLegend']>;
export type MapLegend = z.infer<typeof MapLegendSchema>;

export const MetricsFiltersSchema = z.object({
  authorities: z.array(z.string()).default([]),
  severities: z.array(SeveritySchema).default([]),
  reported_from: z.iso.date().nullable().default(null),
  reported_to: z.iso.date().nullable().default(null),
  road_classes: z.array(z.number().int().min(1).max(5)).default([]),
}) satisfies z.ZodType<DashboardSchemas['MetricsFilters']>;
export type MetricsFilters = z.infer<typeof MetricsFiltersSchema>;

const countsSchema = z.record(z.string(), z.number().int().nonnegative());

export const UnitMetricsSchema = z.object({
  incidents: z.number().int().nonnegative(),
  open_backlog: z.number().int().nonnegative(),
  status_counts: countsSchema,
  severity_mix: countsSchema,
  repaired: z.number().int().nonnegative(),
  repaired_within_sla: z.number().int().nonnegative(),
  sla_divisor: z.number().int().nonnegative(),
  sla_compliance_rate: decimalOr(NO_DATA_VALUE),
  sla_breaches: z.number().int().nonnegative(),
  sla_breaches_open: z.number().int().nonnegative(),
  verified: z.number().int().nonnegative(),
  remotely_detected: z.number().int().nonnegative(),
  budget_allocation: DecimalStringSchema,
  budget_allocation_unsplit: DecimalStringSchema,
  spend: DecimalStringSchema,
  spend_percent_of_budget: decimalOr(NO_DATA_VALUE),
  cost_per_repair: decimalOr(NO_DATA_VALUE),
  paved_road_km: DecimalStringSchema.nullable(),
  backlog_per_100km: decimalOr(NO_DATA_VALUE),
  backlog_band: z.union([z.literal(NO_DATA_VALUE), z.number().int().positive()]),
}) satisfies z.ZodType<DashboardSchemas['UnitMetrics']>;
export type UnitMetrics = z.infer<typeof UnitMetricsSchema>;

export const TargetResultSchema = z.object({
  measure: CampaignTargetMeasureSchema,
  severity: SeveritySchema.nullable(),
  target: decimalOr(NO_TARGET_VALUE),
  actual: decimalOr(NO_DATA_VALUE),
  variance: z.union([z.literal(NO_TARGET_VALUE), z.literal(NO_DATA_VALUE), DecimalStringSchema]),
  variance_percent: z.union([z.literal(NO_TARGET_VALUE), z.literal(NO_DATA_VALUE), DecimalStringSchema]),
}) satisfies z.ZodType<DashboardSchemas['TargetResult']>;
export type TargetResult = z.infer<typeof TargetResultSchema>;

/** One displayed unit. Recursive: a District lists its Local Municipalities as `children` (3.3). */
export interface UnitView {
  key: string;
  geographic_unit_id: string | null;
  name: string;
  level: GeographicLevel | null;
  municipality_type: MunicipalityType | null;
  settlement_area: SettlementArea | null;
  parent_id: string | null;
  parent_name: string | null;
  access_limited: boolean;
  metrics: UnitMetrics | null;
  targets: TargetResult[];
  children: UnitView[];
}

export const UnitViewSchema: z.ZodType<UnitView> = z.object({
  key: z.string().min(1),
  geographic_unit_id: z.string().nullable(),
  name: z.string(),
  level: GeographicLevelSchema.nullable(),
  municipality_type: MunicipalityTypeSchema.nullable().default(null),
  settlement_area: SettlementAreaSchema.nullable().default(null),
  parent_id: z.string().nullable().default(null),
  parent_name: z.string().nullable().default(null),
  access_limited: z.boolean().default(false),
  metrics: UnitMetricsSchema.nullable().default(null),
  targets: z.array(TargetResultSchema).default([]),
  get children() {
    return z.array(UnitViewSchema).default([]);
  },
});
// The recursive schema is annotated with `UnitView`; check that type against the generated one.
UnitViewSchema satisfies z.ZodType<DashboardSchemas['UnitView']>;

export const UnitGroupSchema = z.object({
  name: z.string(),
  units: z.array(UnitViewSchema),
}) satisfies z.ZodType<DashboardSchemas['UnitGroup']>;
export type UnitGroup = z.infer<typeof UnitGroupSchema>;

/** `GET /campaigns/{id}/metrics` (dashboard aggregation service). */
export const CampaignMetricsViewSchema = z.object({
  campaign_id: z.uuid(),
  campaign_name: z.string(),
  campaign_status: CampaignStatusSchema,
  last_updated: z.iso.datetime({ offset: true }),
  filters: MetricsFiltersSchema,
  filters_applied: z.string(),
  unit: UnitViewSchema,
  path: z.array(UnitViewSchema),
  groups: z.array(UnitGroupSchema),
  unlocated: UnitViewSchema.nullable().default(null),
  legend: MapLegendSchema,
  access_message: z.string().nullable().default(null),
}) satisfies z.ZodType<DashboardSchemas['CampaignMetricsView']>;
export type CampaignMetricsView = z.infer<typeof CampaignMetricsViewSchema>;

// --- Authority_Dashboard (Requirements 8.6, 11.6, 15) ----------------------------------------------

export const AuthorityTypeSchema = z.enum([
  'SANRAL',
  'provincial roads department',
  'metro road agency',
  'district municipality',
  'local municipality',
]) satisfies z.ZodType<DashboardSchemas['AuthorityType']>;
export type AuthorityType = z.infer<typeof AuthorityTypeSchema>;

const countOrNoData = z.union([z.literal(NO_DATA_VALUE), z.number().int().nonnegative()]);

/** `GET /authority-dashboard/authorities`: the Authorities whose dashboard the caller may open. */
export const AuthorityOptionSchema = z.object({
  authority_id: z.string().min(1),
  name: z.string(),
  authority_type: AuthorityTypeSchema,
}) satisfies z.ZodType<DashboardSchemas['AuthorityOption']>;
export type AuthorityOption = z.infer<typeof AuthorityOptionSchema>;
export const AuthorityOptionListSchema = z.array(AuthorityOptionSchema);

export const FinancialYearViewSchema = z.object({
  start_year: z.number().int(),
  label: z.string(),
  starts_on: z.iso.date(),
  ends_on: z.iso.date(),
}) satisfies z.ZodType<DashboardSchemas['FinancialYearView']>;
export type FinancialYearView = z.infer<typeof FinancialYearViewSchema>;

export const ContractorPerformanceSchema = z.object({
  contractor_id: z.uuid(),
  name: z.string(),
  is_in_house: z.boolean(),
  work_orders_received: z.number().int().positive(),
  repairs: countOrNoData,
  median_repair_hours: decimalOr(NO_DATA_VALUE),
  warranty_failure_rate: decimalOr(NO_DATA_VALUE),
  spend: decimalOr(NO_DATA_VALUE),
  cost_per_repair: decimalOr(NO_DATA_VALUE),
}) satisfies z.ZodType<DashboardSchemas['ContractorPerformance']>;
export type ContractorPerformance = z.infer<typeof ContractorPerformanceSchema>;

export const AuthorityTargetSchema = z.object({
  geographic_unit_id: z.string(),
  geographic_unit_name: z.string(),
  level: GeographicLevelSchema,
  measure: CampaignTargetMeasureSchema,
  severity: SeveritySchema.nullable(),
  target: decimalOr(NO_TARGET_VALUE),
  actual: decimalOr(NO_DATA_VALUE),
  variance: z.union([z.literal(NO_TARGET_VALUE), z.literal(NO_DATA_VALUE), DecimalStringSchema]),
  variance_percent: z.union([z.literal(NO_TARGET_VALUE), z.literal(NO_DATA_VALUE), DecimalStringSchema]),
}) satisfies z.ZodType<DashboardSchemas['AuthorityTarget']>;
export type AuthorityTarget = z.infer<typeof AuthorityTargetSchema>;

export const CampaignStandingSchema = z.object({
  campaign_id: z.uuid(),
  campaign_name: z.string(),
  start_date: z.iso.date(),
  end_date: z.iso.date(),
  metrics_available: z.boolean(),
  last_updated: z.iso.datetime({ offset: true }).nullable(),
  sla_compliance_rate: decimalOr(NO_DATA_VALUE),
  rank: z.number().int().positive().nullable(),
  ranked_participants: z.number().int().nonnegative(),
  participants: z.number().int().nonnegative(),
  targets: z.array(AuthorityTargetSchema).default([]),
}) satisfies z.ZodType<DashboardSchemas['CampaignStanding']>;
export type CampaignStanding = z.infer<typeof CampaignStandingSchema>;

export const AuthoritySlaBreachSchema = z.object({
  incident_id: z.uuid(),
  reference_number: z.string(),
  authority_id: z.string(),
  authority_name: z.string(),
  severity: SeveritySchema.nullable(),
  settlement_area_id: z.string().nullable(),
  settlement_area_name: z.string().nullable(),
  municipality_id: z.string().nullable(),
  municipality_name: z.string().nullable(),
  repair_due_at: z.iso.datetime({ offset: true }),
  hours_beyond_sla: DecimalStringSchema,
}) satisfies z.ZodType<DashboardSchemas['AuthoritySlaBreach']>;
export type AuthoritySlaBreach = z.infer<typeof AuthoritySlaBreachSchema>;

export const OverdueInspectionSchema = z.object({
  inspection_id: z.uuid(),
  incident_id: z.uuid(),
  reference_number: z.string(),
  work_order_id: z.uuid(),
  contractor_id: z.uuid(),
  contractor_name: z.string(),
  severity: SeveritySchema.nullable(),
  work_order_closed_at: z.iso.datetime({ offset: true }),
  due_at: z.iso.datetime({ offset: true }),
  overdue_marked_at: z.iso.datetime({ offset: true }),
}) satisfies z.ZodType<DashboardSchemas['OverdueInspection']>;
export type OverdueInspection = z.infer<typeof OverdueInspectionSchema>;

/** `GET /authorities/{id}/dashboard` (dashboard aggregation service). */
export const AuthorityDashboardViewSchema = z.object({
  authority_id: z.string(),
  authority_name: z.string(),
  authority_type: AuthorityTypeSchema,
  financial_year: FinancialYearViewSchema,
  current_financial_year: z.number().int(),
  last_updated: z.iso.datetime({ offset: true }),
  open_incidents: z.record(SeveritySchema, countOrNoData),
  open_incidents_total: z.number().int().nonnegative(),
  repairs: countOrNoData,
  median_repair_hours: z.record(SeveritySchema, decimalOr(NO_DATA_VALUE)),
  repairs_within_sla: z.number().int().nonnegative(),
  sla_compliance_rate: decimalOr(NO_DATA_VALUE),
  budget_allocation: decimalOr(NO_DATA_VALUE),
  spend: decimalOr(NO_DATA_VALUE),
  spend_percent_of_budget: decimalOr(NO_DATA_VALUE),
  cost_per_repair: decimalOr(NO_DATA_VALUE),
  contractors: z.array(ContractorPerformanceSchema),
  campaigns: z.array(CampaignStandingSchema),
  sla_breaches: z.array(AuthoritySlaBreachSchema),
  sla_breach_count: z.number().int().nonnegative(),
  inspections_overdue: z.array(OverdueInspectionSchema),
  inspections_overdue_count: z.number().int().nonnegative(),
}) satisfies z.ZodType<DashboardSchemas['AuthorityDashboardView']>;
export type AuthorityDashboardView = z.infer<typeof AuthorityDashboardViewSchema>;
