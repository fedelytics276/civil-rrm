import 'server-only';

import {
  createServiceClient,
  type CampaignsClient,
  type CommonClient,
  type DashboardAggregationClient,
  type campaigns,
  type common,
  type dashboardAggregation,
} from '@roadfix/api-client';

import type { PortalConfig } from './config';

// Clients are created per request on the server with the user's access token, which never leaves
// the server: browser code reaches the services only through the portal's route handlers.

/** Client for the platform (common) service, authenticated with the user's access token. */
export function commonClient(config: PortalConfig, accessToken: string): CommonClient {
  return createServiceClient<common.paths>({ baseUrl: config.commonApiUrl, getAccessToken: () => accessToken });
}

/** Client for the Campaign_Manager service. */
export function campaignsClient(config: PortalConfig, accessToken: string): CampaignsClient {
  return createServiceClient<campaigns.paths>({ baseUrl: config.campaignsApiUrl, getAccessToken: () => accessToken });
}

/** Client for the dashboard aggregation service (Campaign_Metrics, CSV export, Authority_Dashboard). */
export function dashboardClient(config: PortalConfig, accessToken: string): DashboardAggregationClient {
  return createServiceClient<dashboardAggregation.paths>({
    baseUrl: config.dashboardApiUrl,
    getAccessToken: () => accessToken,
  });
}
