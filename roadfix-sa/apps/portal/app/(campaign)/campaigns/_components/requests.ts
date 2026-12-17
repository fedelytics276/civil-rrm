// Browser calls to the portal's Campaign_Dashboard route handlers. The handlers add the access
// token on the server; the browser only ever talks to the portal origin.
import { CampaignMetricsViewSchema, type CampaignMetricsView } from '@roadfix/api-client';

import { metricsSearchParams, type DashboardFilters } from '../../../../lib/campaign-dashboard';
import type { Failure } from '../../../../lib/failures';

export type Outcome<T> = { ok: true; value: T } | { ok: false; failure: Failure } | { ok: false; aborted: true };

const SESSION_ENDED: Failure = {
  status: 401,
  message: 'Your session has ended. Sign in again to continue.',
  fieldErrors: [],
};

function isJson(response: Response): boolean {
  return response.headers.get('Content-Type')?.includes('application/json') ?? false;
}

/** The Failure a route handler answered with; a non-JSON answer means the sign-in redirect. */
async function failureOf(response: Response): Promise<Failure> {
  if (!isJson(response)) {
    return SESSION_ENDED;
  }
  const body: unknown = await response.json().catch(() => null);
  if (typeof body === 'object' && body !== null && 'message' in body && typeof body.message === 'string') {
    const fieldErrors = 'fieldErrors' in body && Array.isArray(body.fieldErrors) ? body.fieldErrors.filter((e): e is string => typeof e === 'string') : [];
    return { status: response.status, message: body.message, fieldErrors };
  }
  return { status: response.status, message: 'The request failed.', fieldErrors: [] };
}

function unreachable(): Failure {
  return { status: 0, message: 'The portal could not be reached. Check the network connection and retry.', fieldErrors: [] };
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

function url(campaignId: string, path: 'metrics' | 'export', unit: string | null, filters: DashboardFilters): string {
  const query = metricsSearchParams(unit, filters).toString();
  return `/campaigns/data/${encodeURIComponent(campaignId)}/${path}${query ? `?${query}` : ''}`;
}

export async function requestMetrics(
  campaignId: string,
  unit: string | null,
  filters: DashboardFilters,
  signal: AbortSignal,
): Promise<Outcome<CampaignMetricsView>> {
  try {
    const response = await fetch(url(campaignId, 'metrics', unit, filters), {
      signal,
      cache: 'no-store',
      headers: { Accept: 'application/json' },
    });
    if (!response.ok || !isJson(response)) {
      return { ok: false, failure: response.ok ? SESSION_ENDED : await failureOf(response) };
    }
    const body: unknown = await response.json();
    const view = CampaignMetricsViewSchema.safeParse(typeof body === 'object' && body !== null && 'view' in body ? body.view : undefined);
    return view.success
      ? { ok: true, value: view.data }
      : { ok: false, failure: { status: 502, message: 'The Campaign_Metrics could not be read.', fieldErrors: [] } };
  } catch (error) {
    return isAbort(error) ? { ok: false, aborted: true } : { ok: false, failure: unreachable() };
  }
}

/** Download the CSV export of the displayed selection (3.16) by saving the response as a file. */
export async function downloadExport(campaignId: string, unit: string | null, filters: DashboardFilters): Promise<Failure | null> {
  try {
    const response = await fetch(url(campaignId, 'export', unit, filters), { cache: 'no-store' });
    const type = response.headers.get('Content-Type') ?? '';
    if (!response.ok || !type.startsWith('text/csv')) {
      return response.ok ? SESSION_ENDED : await failureOf(response);
    }
    const filename = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') ?? '')?.[1] ?? 'campaign-metrics.csv';
    const href = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = href;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    // Revoking at once can cancel the download in some browsers.
    setTimeout(() => {
      URL.revokeObjectURL(href);
    }, 30_000);
    return null;
  } catch {
    return unreachable();
  }
}
