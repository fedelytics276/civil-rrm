// Campaign_Dashboard selection, URL state and display rules (Requirement 3), shared by the server
// page, the route handlers and the browser components. Pure functions only.
//
// The metrics themselves (roll-up, non-additive recomputation, "no data", bands, jurisdiction)
// are computed by the dashboard aggregation service; this module only selects, formats and lays
// them out.
import {
  NO_DATA_VALUE,
  NO_TARGET_VALUE,
  SEVERITIES,
  type CampaignMetricsQuery,
  type CampaignMetricsView,
  type CampaignStatus,
  type CampaignTargetMeasure,
  type IncidentStatus,
  type Severity,
  type TargetResult,
  type UnitView,
} from '@roadfix/api-client';

// --- Selection and filters (3.2, 3.12) -----------------------------------------------------------

export const ROAD_CLASSES = [1, 2, 3, 4, 5] as const;

export interface DashboardFilters {
  authorities: string[];
  severities: Severity[];
  /** SAST date `YYYY-MM-DD`, inclusive. */
  reportedFrom: string | null;
  reportedTo: string | null;
  roadClasses: number[];
}

export interface DashboardSelection {
  campaignId: string | null;
  /** Selected Geographic_Unit id; `null` is the national node. */
  unit: string | null;
  filters: DashboardFilters;
}

export const EMPTY_FILTERS: DashboardFilters = {
  authorities: [],
  severities: [],
  reportedFrom: null,
  reportedTo: null,
  roadClasses: [],
};

/** Search parameter names, the same as the metrics API query. */
const PARAM = {
  campaign: 'campaign',
  unit: 'unit',
  authority: 'authority',
  severity: 'severity',
  reportedFrom: 'reported_from',
  reportedTo: 'reported_to',
  roadClass: 'road_class',
} as const;

const MAX_ID_LENGTH = 200;
const MAX_AUTHORITIES = 50;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

export type SearchParamsLike = URLSearchParams | Readonly<Record<string, string | string[] | undefined>>;

function values(params: SearchParamsLike, key: string): string[] {
  if (params instanceof URLSearchParams) {
    return params.getAll(key);
  }
  const value = params[key];
  if (value === undefined) {
    return [];
  }
  return typeof value === 'string' ? [value] : [...value];
}

function first(params: SearchParamsLike, key: string): string | undefined {
  return values(params, key)[0];
}

export function isCampaignId(value: string | null | undefined): value is string {
  return typeof value === 'string' && UUID.test(value);
}

function identifier(value: string | undefined): string | null {
  const trimmed = value?.trim() ?? '';
  return trimmed.length > 0 && trimmed.length <= MAX_ID_LENGTH ? trimmed : null;
}

/** A real calendar date in `YYYY-MM-DD` form, else `null`. */
export function isoDate(value: string | null | undefined): string | null {
  const match = ISO_DATE.exec(value ?? '');
  if (!match) {
    return null;
  }
  const [, year, month, day] = match.map(Number) as [number, number, number, number];
  const date = new Date(Date.UTC(year, month - 1, day));
  return date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day
    ? (value ?? null)
    : null;
}

function unique<T>(items: Iterable<T>): T[] {
  return [...new Set(items)];
}

/** Authority identifiers typed as a comma- or space-separated list. */
export function parseAuthorityList(text: string): string[] {
  return unique(
    text
      .split(/[\s,]+/)
      .map((part) => identifier(part))
      .filter((part): part is string => part !== null),
  ).slice(0, MAX_AUTHORITIES);
}

/** The dashboard selection in a URL's search parameters; unknown or invalid values are dropped. */
export function parseSelection(params: SearchParamsLike): DashboardSelection {
  const campaign = first(params, PARAM.campaign);
  const severities = new Set(values(params, PARAM.severity));
  const roadClasses = new Set(values(params, PARAM.roadClass).map(Number));
  return {
    campaignId: isCampaignId(campaign) ? campaign.toLowerCase() : null,
    unit: identifier(first(params, PARAM.unit)),
    filters: {
      authorities: unique(
        values(params, PARAM.authority)
          .map((value) => identifier(value))
          .filter((value): value is string => value !== null),
      ).slice(0, MAX_AUTHORITIES),
      severities: SEVERITIES.filter((severity) => severities.has(severity)),
      reportedFrom: isoDate(first(params, PARAM.reportedFrom)),
      reportedTo: isoDate(first(params, PARAM.reportedTo)),
      roadClasses: ROAD_CLASSES.filter((roadClass) => roadClasses.has(roadClass)),
    },
  };
}

/** Unit and filter parameters, in the form the metrics API and the portal routes accept. */
export function metricsSearchParams(unit: string | null, filters: DashboardFilters): URLSearchParams {
  const params = new URLSearchParams();
  if (unit !== null) {
    params.set(PARAM.unit, unit);
  }
  filters.authorities.forEach((authority) => {
    params.append(PARAM.authority, authority);
  });
  filters.severities.forEach((severity) => {
    params.append(PARAM.severity, severity);
  });
  if (filters.reportedFrom !== null) {
    params.set(PARAM.reportedFrom, filters.reportedFrom);
  }
  if (filters.reportedTo !== null) {
    params.set(PARAM.reportedTo, filters.reportedTo);
  }
  filters.roadClasses.forEach((roadClass) => {
    params.append(PARAM.roadClass, String(roadClass));
  });
  return params;
}

/** The full selection as page search parameters, so a drill-down can be bookmarked or shared. */
export function selectionSearchParams(selection: DashboardSelection): URLSearchParams {
  const params = new URLSearchParams();
  if (selection.campaignId !== null) {
    params.set(PARAM.campaign, selection.campaignId);
  }
  for (const [key, value] of metricsSearchParams(selection.unit, selection.filters)) {
    params.append(key, value);
  }
  return params;
}

/** The query of `GET /campaigns/{id}/metrics` (and its CSV export) for a selection. */
export function metricsQuery(unit: string | null, filters: DashboardFilters): CampaignMetricsQuery {
  return {
    ...(unit === null ? {} : { unit }),
    ...(filters.authorities.length > 0 ? { authority: filters.authorities } : {}),
    ...(filters.severities.length > 0 ? { severity: filters.severities } : {}),
    ...(filters.reportedFrom === null ? {} : { reported_from: filters.reportedFrom }),
    ...(filters.reportedTo === null ? {} : { reported_to: filters.reportedTo }),
    ...(filters.roadClasses.length > 0 ? { road_class: filters.roadClasses } : {}),
  };
}

/** Problems that stop a filter change from being sent; empty when the filters are valid. */
export function filterErrors(filters: DashboardFilters): string[] {
  const errors: string[] = [];
  if (filters.reportedFrom !== null && filters.reportedTo !== null && filters.reportedTo < filters.reportedFrom) {
    errors.push('The reported-to date is before the reported-from date.');
  }
  return errors;
}

export function hasFilters(filters: DashboardFilters): boolean {
  return (
    filters.authorities.length > 0 ||
    filters.severities.length > 0 ||
    filters.reportedFrom !== null ||
    filters.reportedTo !== null ||
    filters.roadClasses.length > 0
  );
}

/** A Campaign the user can choose from, as the browser needs it. */
export interface CampaignOption {
  campaign_id: string;
  name: string;
  status: CampaignStatus;
  start_date: string;
  end_date: string;
  /** Participating Authorities, offered as Authority filter choices (3.12). */
  participants: { authority_id: string; authority_name: string }[];
}

/** The Campaign opened by default: the most recent active one, else the most recent closed one.
 * Scheduled Campaigns have no Campaign_Metrics yet (Requirement 2.1). `campaigns` is latest first. */
export function defaultCampaignId(campaigns: readonly { campaign_id: string; status: CampaignStatus }[]): string | null {
  const pick = campaigns.find((c) => c.status === 'active') ?? campaigns.find((c) => c.status === 'closed');
  return pick?.campaign_id ?? null;
}

// --- Layout (3.2-3.5) ----------------------------------------------------------------------------

/** Repair statuses shown per unit (3.5), in lifecycle order. */
export const DISPLAYED_STATUSES: readonly IncidentStatus[] = ['received', 'verified', 'assigned', 'scheduled', 'repaired', 'closed'];

export const NOT_GRADED = 'not graded';

/** Severity mix columns (3.6): each Severity, then open Incidents not yet graded. */
export const SEVERITY_MIX_KEYS: readonly string[] = [...SEVERITIES, NOT_GRADED];

const GROUP_LABELS: Readonly<Record<string, string>> = {
  Province: 'Provinces',
  Metro: 'Metropolitan municipalities',
  District: 'District municipalities and their Local municipalities',
  Local: 'Local municipalities',
  Settlement_Area: 'Urban and Rural areas',
};

export function groupLabel(name: string): string {
  return GROUP_LABELS[name] ?? name;
}

/** Short description of a unit's level, for example "Local municipality" or "Urban area". */
export function unitLevelLabel(unit: Pick<UnitView, 'level' | 'municipality_type' | 'settlement_area'>): string {
  if (unit.level === null) {
    return 'Unlocated';
  }
  if (unit.municipality_type !== null) {
    return `${unit.municipality_type} municipality`;
  }
  if (unit.settlement_area !== null) {
    return `${unit.settlement_area} area`;
  }
  return unit.level === 'Settlement_Area' ? 'Settlement area' : unit.level;
}

/** A unit can be opened when it is a Geographic_Unit with children the user may view. Settlement
 * Areas are the lowest level; the Urban and Rural totals of a District are not units of their own. */
export function canDrillDown(unit: UnitView): boolean {
  return (
    unit.geographic_unit_id !== null &&
    !unit.access_limited &&
    (unit.level === 'National' || unit.level === 'Province' || unit.level === 'Municipality')
  );
}

/** Every displayed child unit, with the Local municipalities listed under their District. */
export function displayedChildren(view: CampaignMetricsView): UnitView[] {
  return view.groups.flatMap((group) => group.units.flatMap((unit) => [unit, ...unit.children]));
}

/** Units drawn on the map. A District is drawn as its Local municipalities so no area is painted
 * twice (Province = Metros + Locals, Requirement 3.9). Without drawable children the selected unit
 * itself is drawn. */
export function mapEntries(view: CampaignMetricsView): { id: string; band: number | 'no data' }[] {
  const drawn = view.groups.flatMap((group) =>
    group.units.flatMap((unit) => (unit.municipality_type === 'District' && unit.children.length > 0 ? unit.children : [unit])),
  );
  const entry = (unit: UnitView) =>
    unit.geographic_unit_id === null || unit.metrics === null
      ? []
      : [{ id: unit.geographic_unit_id, band: unit.metrics.backlog_band }];
  const entries = drawn.flatMap(entry);
  return entries.length > 0 ? entries : entry(view.unit);
}

// --- Formatting -------------------------------------------------------------------------------

const LOCALE = 'en-ZA';
const SAST = 'Africa/Johannesburg';

const counts = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const rands = new Intl.NumberFormat(LOCALE, { style: 'currency', currency: 'ZAR', minimumFractionDigits: 2 });
const oneDecimal = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const timestamps = new Intl.DateTimeFormat(LOCALE, { timeZone: SAST, dateStyle: 'medium', timeStyle: 'short' });

/** `null` stands for a "no data" value, rendered with the shared indicator. */
export type Formatted = string | null;

export function formatCount(value: number): string {
  return counts.format(value);
}

export function formatRand(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : rands.format(Number(value));
}

export function formatPercent(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : `${oneDecimal.format(Number(value))}%`;
}

export function formatOneDecimal(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : oneDecimal.format(Number(value));
}

/** An ISO timestamp as SAST date and time, for example "1 Jun 2025, 10:15 SAST". */
export function formatSast(iso: string): string {
  return `${timestamps.format(new Date(iso))} SAST`;
}

export function targetLabel(target: Pick<TargetResult, 'measure' | 'severity'>): string {
  const names: Record<CampaignTargetMeasure, string> = {
    'incidents repaired': 'Incidents repaired',
    'median repair time': 'Median repair time (hours)',
    'SLA compliance rate': 'SLA compliance rate',
  };
  return target.severity === null ? names[target.measure] : `${names[target.measure]}, ${target.severity}`;
}

function signed(text: string, value: number): string {
  return value > 0 ? `+${text}` : text;
}

/** A target, actual or variance value in the unit of its measure; "no target" and "no data" pass through. */
export function formatTargetValue(measure: CampaignTargetMeasure, value: string, variance = false): string {
  if (value === NO_TARGET_VALUE || value === NO_DATA_VALUE) {
    return value;
  }
  const number = Number(value);
  let text: string;
  switch (measure) {
    case 'incidents repaired':
      text = counts.format(number);
      break;
    case 'median repair time':
      text = `${oneDecimal.format(number)} h`;
      break;
    case 'SLA compliance rate':
      text = variance ? `${oneDecimal.format(number)} pp` : `${oneDecimal.format(number)}%`;
      break;
  }
  return variance ? signed(text, number) : text;
}

/** Variance as a percentage of the target; "no target" and "no data" pass through. */
export function formatVariancePercent(value: string): string {
  if (value === NO_TARGET_VALUE || value === NO_DATA_VALUE) {
    return value;
  }
  const number = Number(value);
  return signed(`${oneDecimal.format(number)}%`, number);
}
