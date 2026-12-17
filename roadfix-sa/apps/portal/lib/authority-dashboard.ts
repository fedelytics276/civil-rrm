// Authority_Dashboard selection, URL state and display rules (Requirement 15), shared by the server
// page, the route handler and the browser components. Pure functions only.
//
// The metrics, "no data" values (15.6) and access decisions (15.5) come from the dashboard
// aggregation service; this module only selects the Authority and financial year and lays out the
// response.
import type { AuthorityOption, CampaignStanding, RoleBindingView } from '@roadfix/api-client';

import type { SearchParamsLike } from './campaign-dashboard';

export interface AuthoritySelection {
  /** `null`: the default Authority of the user. */
  authorityId: string | null;
  /** Start year of the financial year; `null`: the Authority's current financial year. */
  financialYear: number | null;
}

/** Search parameter names of the page and its route handler. */
const PARAM = { authority: 'authority', year: 'year' } as const;

/** Same limits as the service: identifiers up to 100 characters, years 2000 to 2100. */
const AUTHORITY_ID = /^[^\s/?#]{1,100}$/;
export const MIN_FINANCIAL_YEAR = 2000;
export const MAX_FINANCIAL_YEAR = 2100;
/** How many financial years the selector offers: the current one and the years before it. */
export const FINANCIAL_YEAR_CHOICES = 5;

function first(params: SearchParamsLike, key: string): string | undefined {
  if (params instanceof URLSearchParams) {
    return params.get(key) ?? undefined;
  }
  const value = params[key];
  return typeof value === 'string' ? value : value?.[0];
}

export function isAuthorityId(value: string | null | undefined): value is string {
  return typeof value === 'string' && AUTHORITY_ID.test(value);
}

/** A financial year start year within the service's range, else `null`. */
export function parseFinancialYear(value: string | null | undefined): number | null {
  if (value === null || value === undefined || !/^\d{4}$/.test(value)) {
    return null;
  }
  const year = Number(value);
  return year >= MIN_FINANCIAL_YEAR && year <= MAX_FINANCIAL_YEAR ? year : null;
}

/** The selection in a URL's search parameters; invalid values are dropped. */
export function parseAuthoritySelection(params: SearchParamsLike): AuthoritySelection {
  const authority = first(params, PARAM.authority)?.trim();
  return {
    authorityId: isAuthorityId(authority) ? authority : null,
    financialYear: parseFinancialYear(first(params, PARAM.year)),
  };
}

/** The selection as page or route-handler search parameters. */
export function authoritySearchParams(selection: AuthoritySelection): URLSearchParams {
  const params = new URLSearchParams();
  if (selection.authorityId !== null) {
    params.set(PARAM.authority, selection.authorityId);
  }
  if (selection.financialYear !== null) {
    params.set(PARAM.year, String(selection.financialYear));
  }
  return params;
}

/**
 * The Authority opened when the address names none: the Authority of the user's Roads_Manager
 * role, else the first Authority offered. An Authority named in the address is always requested
 * as named, so the service can deny one outside the user's access (15.5).
 */
export function defaultAuthorityId(options: readonly AuthorityOption[], bindings: readonly RoleBindingView[]): string | null {
  const known = new Set(options.map((option) => option.authority_id));
  const own = bindings.find((binding) => binding.role === 'roads_manager' && binding.authority_id !== null && known.has(binding.authority_id));
  return own?.authority_id ?? options[0]?.authority_id ?? null;
}

/** `2025/26` for the financial year starting in 2025. */
export function financialYearLabel(startYear: number): string {
  return `${String(startYear)}/${String((startYear + 1) % 100).padStart(2, '0')}`;
}

/** Financial years offered: the current one first, then earlier years, plus `selected` if older. */
export function financialYearChoices(current: number, selected: number, count = FINANCIAL_YEAR_CHOICES): number[] {
  const years = Array.from({ length: count }, (_, index) => current - index).filter((year) => year >= MIN_FINANCIAL_YEAR);
  if (!years.includes(selected)) {
    years.push(selected);
  }
  return years.sort((a, b) => b - a);
}

/** The Authority's standing in a Campaign, as one sentence (15.3). */
export function rankText(standing: Pick<CampaignStanding, 'metrics_available' | 'rank' | 'ranked_participants' | 'participants'>): string {
  if (!standing.metrics_available) {
    return 'The Campaign_Metrics are being prepared; the rank appears once they are ready.';
  }
  const participants = `${String(standing.participants)} participating ${standing.participants === 1 ? 'Authority' : 'Authorities'}`;
  if (standing.rank === null) {
    return `Not ranked: no Campaign Incidents repaired or past their SLA yet (${participants}).`;
  }
  return `Rank ${String(standing.rank)} of ${String(standing.ranked_participants)} ranked by SLA compliance rate (${participants}).`;
}

export const AUTHORITY_TYPE_LABELS: Readonly<Record<AuthorityOption['authority_type'], string>> = {
  SANRAL: 'SANRAL',
  'provincial roads department': 'Provincial roads department',
  'metro road agency': 'Metro road agency',
  'district municipality': 'District municipality',
  'local municipality': 'Local municipality',
};
