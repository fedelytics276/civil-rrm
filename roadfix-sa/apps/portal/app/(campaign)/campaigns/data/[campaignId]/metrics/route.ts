// GET /campaigns/data/{campaignId}/metrics?unit=&filters: the Campaign_Metrics of a drill-down
// selection for the browser (Requirements 3.2, 3.12, 3.17). Adds the user's access token on the
// server and forwards to the dashboard aggregation service; answers `{ view }` or a Failure.
import { isCampaignId, parseSelection } from '../../../../../../lib/campaign-dashboard';
import { loadCampaignMetrics } from '../../../../../../lib/campaign-metrics';
import { loadConfig } from '../../../../../../lib/config';
import { sectionSessionForApi } from '../../../../../../lib/server-session';

export const dynamic = 'force-dynamic';

const NO_STORE = { 'Cache-Control': 'no-store' };

export async function GET(request: Request, { params }: { params: Promise<{ campaignId: string }> }): Promise<Response> {
  const gate = await sectionSessionForApi('campaign');
  if ('response' in gate) {
    return gate.response;
  }
  const { campaignId } = await params;
  if (!isCampaignId(campaignId)) {
    return Response.json({ status: 404, message: 'The Campaign was not found.', fieldErrors: [] }, { status: 404, headers: NO_STORE });
  }
  const { unit, filters } = parseSelection(new URL(request.url).searchParams);
  const result = await loadCampaignMetrics(loadConfig(), gate.session.accessToken, campaignId, unit, filters);
  if (!result.ok) {
    const { status, message, fieldErrors } = result;
    return Response.json({ status, message, fieldErrors }, { status, headers: NO_STORE });
  }
  return Response.json({ view: result.view }, { headers: NO_STORE });
}
