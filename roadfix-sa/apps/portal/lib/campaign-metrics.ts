import 'server-only';

import {
  ApiError,
  fetchCampaignMetrics,
  fetchCampaigns,
  type CampaignMetricsView,
} from '@roadfix/api-client';

import { campaignsClient, dashboardClient } from './api';
import { metricsQuery, type CampaignOption, type DashboardFilters } from './campaign-dashboard';
import type { PortalConfig } from './config';
import { describeFailure, type Failure } from './failures';

// Server-side reads behind the Campaign_Dashboard page and its route handlers. The user's access
// token is added here, so the browser never sees it; the services authorise every call (17.1).

export type Result<T> = ({ ok: true } & T) | ({ ok: false } & Failure);

export async function loadCampaignOptions(config: PortalConfig, accessToken: string): Promise<Result<{ campaigns: CampaignOption[] }>> {
  try {
    const campaigns = await fetchCampaigns(campaignsClient(config, accessToken));
    return {
      ok: true,
      campaigns: campaigns.map((c) => ({
        campaign_id: c.campaign_id,
        name: c.name,
        status: c.status,
        start_date: c.start_date,
        end_date: c.end_date,
        participants: c.participants.map((p) => ({ authority_id: p.authority_id, authority_name: p.authority_name })),
      })),
    };
  } catch (error) {
    return { ok: false, ...describeFailure(error, 'campaigns') };
  }
}

export async function loadCampaignMetrics(
  config: PortalConfig,
  accessToken: string,
  campaignId: string,
  unit: string | null,
  filters: DashboardFilters,
): Promise<Result<{ view: CampaignMetricsView }>> {
  try {
    const view = await fetchCampaignMetrics(dashboardClient(config, accessToken), campaignId, metricsQuery(unit, filters));
    return { ok: true, view };
  } catch (error) {
    return { ok: false, ...describeFailure(error, 'metrics') };
  }
}

const SAFE_FILENAME = /^[A-Za-z0-9._-]{1,200}$/;

/** The displayed Campaign_Metrics as CSV (3.16), with the file name the service proposes. */
export async function exportCampaignMetrics(
  config: PortalConfig,
  accessToken: string,
  campaignId: string,
  unit: string | null,
  filters: DashboardFilters,
): Promise<Result<{ csv: string; filename: string }>> {
  try {
    const { data, error, response } = await dashboardClient(config, accessToken).GET('/campaigns/{campaign_id}/metrics/export', {
      params: { path: { campaign_id: campaignId }, query: metricsQuery(unit, filters) },
      parseAs: 'text',
    });
    if (!response.ok || typeof data !== 'string') {
      throw new ApiError(response.status, errorDetail(error));
    }
    const proposed = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') ?? '')?.[1];
    const filename = proposed !== undefined && SAFE_FILENAME.test(proposed) ? proposed : `campaign-${campaignId}-metrics.csv`;
    return { ok: true, csv: data, filename };
  } catch (error) {
    return { ok: false, ...describeFailure(error, 'export') };
  }
}

/** With `parseAs: 'text'` an error body arrives as text; read the FastAPI `detail` from it. */
function errorDetail(body: unknown): unknown {
  if (typeof body !== 'string') {
    return body;
  }
  try {
    const parsed: unknown = JSON.parse(body);
    return typeof parsed === 'object' && parsed !== null && 'detail' in parsed ? parsed.detail : parsed;
  } catch {
    return body;
  }
}
