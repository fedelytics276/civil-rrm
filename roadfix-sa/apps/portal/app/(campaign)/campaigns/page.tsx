import type { Metadata } from 'next';
import { Alert } from '@roadfix/ui';

import { defaultCampaignId, parseSelection } from '../../../lib/campaign-dashboard';
import { loadCampaignMetrics, loadCampaignOptions } from '../../../lib/campaign-metrics';
import { loadConfig } from '../../../lib/config';
import { requireSection } from '../../../lib/server-session';
import { CampaignDashboard } from './_components/campaign-dashboard';

export const metadata: Metadata = { title: 'Campaign dashboard' };

/**
 * Campaign_Dashboard (Requirement 3). The first selection, from the address (`?campaign=&unit=`
 * and filters), is rendered on the server; later selections load in the browser through
 * `/campaigns/data/{campaign}/metrics`.
 */
export default async function CampaignsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { session } = await requireSection('campaign');
  const config = loadConfig();
  const requested = parseSelection(await searchParams);
  const list = await loadCampaignOptions(config, session.accessToken);

  if (!list.ok) {
    return (
      <>
        <h1>Campaign dashboard</h1>
        <Alert tone="error" title={list.message} action={<a href="/campaigns">Retry</a>} />
      </>
    );
  }
  const [latest] = list.campaigns;
  if (latest === undefined) {
    return (
      <>
        <h1>Campaign dashboard</h1>
        <Alert title="No Campaigns yet">The War_Room has not created a Campaign. Campaign_Metrics appear here once it does.</Alert>
      </>
    );
  }

  const known = list.campaigns.some((c) => c.campaign_id === requested.campaignId);
  const campaignId = known && requested.campaignId !== null ? requested.campaignId : (defaultCampaignId(list.campaigns) ?? latest.campaign_id);
  // A unit in the address belongs to the Campaign named there; open the national view otherwise.
  const selection = known
    ? { campaignId, unit: requested.unit, filters: requested.filters }
    : { campaignId, unit: null, filters: requested.filters };
  const result = await loadCampaignMetrics(config, session.accessToken, campaignId, selection.unit, selection.filters);

  return (
    <CampaignDashboard
      campaigns={list.campaigns}
      initial={{
        selection,
        view: result.ok ? result.view : null,
        failure: result.ok ? null : { status: result.status, message: result.message, fieldErrors: result.fieldErrors },
      }}
      map={config.map}
    />
  );
}
