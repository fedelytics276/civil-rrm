// Typed client for the RoadFix SA services.
//
// `src/generated` is produced from the services' OpenAPI documents by scripts/generate.mjs; CI
// regenerates it with scripts/check-api-client.sh and fails on uncommitted drift.
export * from './generated/index.js';
export * from './schemas.js';
export * from './operations-schemas.js';
export {
  ApiError,
  ResponseValidationError,
  createServiceClient,
  fetchAuthorityDashboard,
  fetchCampaignMetrics,
  fetchCampaigns,
  fetchDashboardAuthorities,
  fetchPrincipal,
  validated,
  type AuthorityDashboardQuery,
  type CampaignMetricsQuery,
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
  type ServiceClientOptions,
} from './client.js';
