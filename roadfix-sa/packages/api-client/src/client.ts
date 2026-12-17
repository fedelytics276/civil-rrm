// Thin fetch wrapper over the generated OpenAPI types.
//
// `createServiceClient` returns an openapi-fetch client typed by one service's `paths`, adding the
// caller's bearer token to every request. Responses cross into the front end only through
// `validated`, which parses them with a Zod schema and turns failures into typed errors.
import createClient, { type Client, type Middleware } from 'openapi-fetch';
import type { z } from 'zod';

import type {
  campaigns,
  common,
  dashboardAggregation,
  dedup,
  escalation,
  finance,
  geoIo,
  risk,
  routing,
  workOrders,
} from './generated/index.js';
import {
  AuthorityDashboardViewSchema,
  AuthorityOptionListSchema,
  CampaignListSchema,
  CampaignMetricsViewSchema,
  HttpErrorSchema,
  HttpValidationErrorSchema,
  PrincipalViewSchema,
  type AuthorityDashboardView,
  type AuthorityOption,
  type Campaign,
  type CampaignMetricsView,
  type CampaignStatus,
  type PrincipalView,
} from './schemas.js';

export interface ServiceClientOptions {
  /** Base URL of the service, for example `https://api.roadfix.gov.za/common`. */
  baseUrl: string;
  /** Returns the OIDC access token of the signed-in user, or `undefined` for anonymous calls. */
  getAccessToken?: () => string | undefined | Promise<string | undefined>;
  /** Fetch implementation; defaults to the global `fetch`. */
  fetch?: typeof globalThis.fetch;
}

// openapi-fetch constrains `Paths` to `{}`; any generated `paths` interface satisfies it.
// eslint-disable-next-line @typescript-eslint/no-empty-object-type
export function createServiceClient<Paths extends {}>(options: ServiceClientOptions): Client<Paths> {
  const client = createClient<Paths>({
    baseUrl: options.baseUrl,
    ...(options.fetch ? { fetch: options.fetch } : {}),
  });
  const { getAccessToken } = options;
  if (getAccessToken) {
    const bearer: Middleware = {
      async onRequest({ request }) {
        const token = await getAccessToken();
        if (token) {
          request.headers.set('Authorization', `Bearer ${token}`);
        }
        return request;
      },
    };
    client.use(bearer);
  }
  return client;
}

/** The service answered with an error status. `fieldErrors` is filled for HTTP 422 responses. */
export class ApiError extends Error {
  override readonly name = 'ApiError';

  constructor(
    readonly status: number,
    readonly detail: unknown,
    readonly fieldErrors: readonly { field: string; message: string }[] = [],
  ) {
    super(`request failed with HTTP ${String(status)}`);
  }
}

/** The service answered 2xx with a body that does not match the client's validator. */
export class ResponseValidationError extends Error {
  override readonly name = 'ResponseValidationError';

  constructor(
    readonly context: string,
    readonly issues: readonly z.core.$ZodIssue[],
  ) {
    super(`${context}: response failed validation (${issues.map((i) => `${i.path.join('.') || '<root>'}: ${i.message}`).join('; ')})`);
  }
}

/** The value returned by every openapi-fetch call. */
interface FetchResult {
  data?: unknown;
  error?: unknown;
  response: Response;
}

function apiError(status: number, body: unknown): ApiError {
  const validation = HttpValidationErrorSchema.safeParse(body);
  if (status === 422 && validation.success) {
    return new ApiError(
      status,
      body,
      validation.data.detail.map((d) => ({
        field: d.loc.filter((part) => part !== 'body').join('.'),
        message: d.msg,
      })),
    );
  }
  const error = HttpErrorSchema.safeParse(body);
  return new ApiError(status, error.success ? error.data.detail : body);
}

/**
 * Parse a successful response with `schema`, or throw.
 *
 * @throws ApiError when the service returned an error status.
 * @throws ResponseValidationError when a 2xx body does not match `schema`.
 */
export async function validated<S extends z.ZodType>(
  result: FetchResult | Promise<FetchResult>,
  schema: S,
  context: string,
): Promise<z.output<S>> {
  const { data, error, response } = await result;
  if (!response.ok) {
    throw apiError(response.status, error);
  }
  const parsed = schema.safeParse(data);
  if (!parsed.success) {
    throw new ResponseValidationError(context, parsed.error.issues);
  }
  return parsed.data;
}

export type CommonClient = Client<common.paths>;
export type CampaignsClient = Client<campaigns.paths>;
export type DashboardAggregationClient = Client<dashboardAggregation.paths>;
export type DedupClient = Client<dedup.paths>;
export type EscalationClient = Client<escalation.paths>;
export type FinanceClient = Client<finance.paths>;
export type GeoIoClient = Client<geoIo.paths>;
export type RiskClient = Client<risk.paths>;
export type RoutingClient = Client<routing.paths>;
export type WorkOrdersClient = Client<workOrders.paths>;

/** `GET /auth/me`: the caller's roles and Authorities, validated. */
export function fetchPrincipal(client: CommonClient): Promise<PrincipalView> {
  return validated(client.GET('/auth/me'), PrincipalViewSchema, 'GET /auth/me');
}

/** `GET /campaigns`: every Campaign, latest start first, optionally of one status. */
export function fetchCampaigns(client: CampaignsClient, status?: CampaignStatus): Promise<Campaign[]> {
  return validated(
    client.GET('/campaigns', status === undefined ? {} : { params: { query: { status } } }),
    CampaignListSchema,
    'GET /campaigns',
  );
}

/** Query of the Campaign_Dashboard metrics endpoints: the selected unit and the filters (3.12). */
export type CampaignMetricsQuery = NonNullable<
  dashboardAggregation.operations['campaign_metrics_campaigns__campaign_id__metrics_get']['parameters']['query']
>;

/** `GET /campaigns/{id}/metrics`: the Campaign_Metrics of a unit and its children, validated. */
export function fetchCampaignMetrics(
  client: DashboardAggregationClient,
  campaignId: string,
  query: CampaignMetricsQuery = {},
): Promise<CampaignMetricsView> {
  return validated(
    client.GET('/campaigns/{campaign_id}/metrics', { params: { path: { campaign_id: campaignId }, query } }),
    CampaignMetricsViewSchema,
    'GET /campaigns/{campaign_id}/metrics',
  );
}

/** `GET /authority-dashboard/authorities`: the Authorities whose Authority_Dashboard the caller may open. */
export function fetchDashboardAuthorities(client: DashboardAggregationClient): Promise<AuthorityOption[]> {
  return validated(
    client.GET('/authority-dashboard/authorities'),
    AuthorityOptionListSchema,
    'GET /authority-dashboard/authorities',
  );
}

/** Query of `GET /authorities/{id}/dashboard`: the financial year (start year) and the list limit. */
export type AuthorityDashboardQuery = NonNullable<
  dashboardAggregation.operations['authority_dashboard_authorities__authority_id__dashboard_get']['parameters']['query']
>;

/** `GET /authorities/{id}/dashboard`: the Authority_Dashboard for one financial year, validated. */
export function fetchAuthorityDashboard(
  client: DashboardAggregationClient,
  authorityId: string,
  query: AuthorityDashboardQuery = {},
): Promise<AuthorityDashboardView> {
  return validated(
    client.GET('/authorities/{authority_id}/dashboard', { params: { path: { authority_id: authorityId }, query } }),
    AuthorityDashboardViewSchema,
    'GET /authorities/{authority_id}/dashboard',
  );
}
