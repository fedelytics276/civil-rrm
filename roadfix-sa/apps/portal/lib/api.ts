import 'server-only';
import {
  createServiceClient,
  type CampaignsClient,
  type CommonClient,
  type DashboardAggregationClient,
  type DedupClient,
  type EscalationClient,
  type FinanceClient,
  type GeoIoClient,
  type RiskClient,
  type RoutingClient,
  type WorkOrdersClient,
  type campaigns,
  type common,
  type dashboardAggregation,
  type dedup,
  type escalation,
  type finance,
  type geoIo,
  type risk,
  type routing,
  type workOrders,
} from '@roadfix/api-client';
import type { PortalConfig } from './config';

// Clients are created per request on the server with the user's access token, which never leaves
// the server: browser code reaches the services only through the portal's route handlers and
// Server Actions.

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

/** Client for the Dedup_Service triage endpoints. */
export function dedupClient(config: PortalConfig, accessToken: string): DedupClient {
  return createServiceClient<dedup.paths>({ baseUrl: config.operations.dedup, getAccessToken: () => accessToken });
}

/** Client for the Routing_Engine and ownership disputes. */
export function routingClient(config: PortalConfig, accessToken: string): RoutingClient {
  return createServiceClient<routing.paths>({ baseUrl: config.operations.routing, getAccessToken: () => accessToken });
}

/** Client for GeoJSON exchange and geographic assignment. */
export function geoIoClient(config: PortalConfig, accessToken: string): GeoIoClient {
  return createServiceClient<geoIo.paths>({ baseUrl: config.operations.geoIo, getAccessToken: () => accessToken });
}

/** Client for the Escalation_Service. */
export function escalationClient(config: PortalConfig, accessToken: string): EscalationClient {
  return createServiceClient<escalation.paths>({ baseUrl: config.operations.escalation, getAccessToken: () => accessToken });
}

/** Client for the Risk_Engine planning endpoints. */
export function riskClient(config: PortalConfig, accessToken: string): RiskClient {
  return createServiceClient<risk.paths>({ baseUrl: config.operations.risk, getAccessToken: () => accessToken });
}

/** Client for the Work_Order_Service. */
export function workOrdersClient(config: PortalConfig, accessToken: string): WorkOrdersClient {
  return createServiceClient<workOrders.paths>({ baseUrl: config.operations.workOrders, getAccessToken: () => accessToken });
}

/** Client for the Finance_Module. */
export function financeClient(config: PortalConfig, accessToken: string): FinanceClient {
  return createServiceClient<finance.paths>({ baseUrl: config.operations.finance, getAccessToken: () => accessToken });
}
