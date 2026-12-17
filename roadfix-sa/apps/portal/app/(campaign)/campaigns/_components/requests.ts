// Browser calls to the portal's Campaign_Dashboard route handlers. The handlers add the access
// token on the server; the browser only ever talks to the portal origin.
import { CampaignMetricsViewSchema, type CampaignMetricsView } from '@roadfix/api-client';

import { downloadFile, requestView, type Outcome } from '../../../../lib/browser-requests';
import { metricsSearchParams, type DashboardFilters } from '../../../../lib/campaign-dashboard';
import type { Failure } from '../../../../lib/failures';

export type { Outcome };

function url(campaignId: string, path: 'metrics' | 'export', unit: string | null, filters: DashboardFilters): string {
  const query = metricsSearchParams(unit, filters).toString();
  return `/campaigns/data/${encodeURIComponent(campaignId)}/${path}${query ? `?${query}` : ''}`;
}

export function requestMetrics(
  campaignId: string,
  unit: string | null,
  filters: DashboardFilters,
  signal: AbortSignal,
): Promise<Outcome<CampaignMetricsView>> {
  return requestView(url(campaignId, 'metrics', unit, filters), CampaignMetricsViewSchema, signal, 'The Campaign_Metrics could not be read.');
}

/** Download the CSV export of the displayed selection (3.16) by saving the response as a file. */
export function downloadExport(campaignId: string, unit: string | null, filters: DashboardFilters): Promise<Failure | null> {
  return downloadFile(url(campaignId, 'export', unit, filters), 'text/csv', 'campaign-metrics.csv');
}
