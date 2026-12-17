// GET /campaigns/data/{campaignId}/export?unit=&filters: the displayed Campaign_Metrics as CSV
// (Requirement 3.16). The dashboard aggregation service limits the rows to the units the user may
// view; this handler only adds the access token and passes the file through.
import { isCampaignId, parseSelection } from '../../../../../../lib/campaign-dashboard';
import { exportCampaignMetrics } from '../../../../../../lib/campaign-metrics';
import { loadConfig } from '../../../../../../lib/config';
import { sectionSessionForApi } from '../../../../../../lib/server-session';

export const dynamic = 'force-dynamic';

export async function GET(request: Request, { params }: { params: Promise<{ campaignId: string }> }): Promise<Response> {
  const gate = await sectionSessionForApi('campaign');
  if ('response' in gate) {
    return gate.response;
  }
  const { campaignId } = await params;
  if (!isCampaignId(campaignId)) {
    return Response.json({ status: 404, message: 'The Campaign was not found.', fieldErrors: [] }, { status: 404 });
  }
  const { unit, filters } = parseSelection(new URL(request.url).searchParams);
  const result = await exportCampaignMetrics(loadConfig(), gate.session.accessToken, campaignId, unit, filters);
  if (!result.ok) {
    const { status, message, fieldErrors } = result;
    return Response.json({ status, message, fieldErrors }, { status, headers: { 'Cache-Control': 'no-store' } });
  }
  return new Response(result.csv, {
    headers: {
      'Content-Type': 'text/csv; charset=utf-8',
      'Content-Disposition': `attachment; filename="${result.filename}"`,
      'Cache-Control': 'no-store',
    },
  });
}
