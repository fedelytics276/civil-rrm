import type { Metadata } from 'next';
import Link from 'next/link';
import { CampaignTargetMeasureSchema, fetchCampaigns, SEVERITIES } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { LoadFailure, OperationsHeader, TextField } from '../../../../components/operations';
import { campaignsClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { formatDate } from '../../../../lib/format';
import { boundAuthorities, load } from '../../../../lib/operations-data';
import { requireOperationsPage } from '../../../../lib/server-session';
import { confirmParticipation, createCampaign } from '../_actions/campaigns';

export const metadata: Metadata = { title: 'Campaigns' };

const TARGET_ROWS = 4;

/**
 * Campaign set-up. War_Room_Operators create Campaigns (2.1, 2.4); Roads_Managers confirm their
 * Authority's participation in scheduled and active Campaigns (2.6, 2.10).
 */
export default async function CampaignsAdminPage() {
  const { session } = await requireOperationsPage('campaigns');
  const config = loadConfig();
  const campaigns = await load('the Campaign list', () => fetchCampaigns(campaignsClient(config, session.accessToken)));
  const canCreate = session.roles.includes('war_room_operator');
  const managed = boundAuthorities(session, 'roads_manager');
  return (
    <>
      <OperationsHeader title="Campaigns" />
      {canCreate ? (
        <section className="dashboard-section form-panel" aria-labelledby="new-campaign">
          <h2 id="new-campaign">Create a Campaign</h2>
          <ActionForm action={createCampaign} submitLabel="Create Campaign" label="Create a Campaign" resetOnSuccess>
            <div className="form-grid">
              <TextField name="name" label="Name" required maxLength={100} />
              <TextField name="start_date" label="Start date" type="date" required />
              <TextField name="end_date" label="End date" type="date" required />
              <TextField
                name="scope"
                label="Geographic scope"
                required
                hint="The nation (ZA), Province ids or Municipality ids, separated by commas."
              />
            </div>
            <fieldset className="metric-set">
              <legend>Targets (at least one)</legend>
              <p className="note">
                Incidents repaired: 1 to 1,000,000. Median repair time per Severity: 1 to 8,760 hours. SLA compliance rate: 0 to
                100%, one decimal place. Leave unused rows empty.
              </p>
              <table className="data-table form-table">
                <thead>
                  <tr>
                    <th scope="col">Geographic_Unit</th>
                    <th scope="col">Measure</th>
                    <th scope="col">Severity (median repair time)</th>
                    <th scope="col">Value</th>
                  </tr>
                </thead>
                <tbody>
                  {Array.from({ length: TARGET_ROWS }, (_, index) => (
                    <tr key={index}>
                      <td>
                        <input name="target_unit[]" aria-label={`Target ${String(index + 1)} Geographic_Unit`} maxLength={100} />
                      </td>
                      <td>
                        <select name="target_measure[]" aria-label={`Target ${String(index + 1)} measure`} defaultValue="incidents repaired">
                          {CampaignTargetMeasureSchema.options.map((measure) => (
                            <option key={measure}>{measure}</option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <select name="target_severity[]" aria-label={`Target ${String(index + 1)} Severity`} defaultValue="">
                          <option value="">—</option>
                          {SEVERITIES.map((severity) => (
                            <option key={severity}>{severity}</option>
                          ))}
                        </select>
                      </td>
                      <td>
                        <input name="target_value[]" type="number" step="any" aria-label={`Target ${String(index + 1)} value`} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </fieldset>
          </ActionForm>
        </section>
      ) : null}

      <section className="dashboard-section" aria-labelledby="campaign-list">
        <h2 id="campaign-list">Campaigns</h2>
        {!campaigns.ok ? (
          <LoadFailure failure={campaigns.failure} retryHref="/operations/campaigns" />
        ) : campaigns.value.length === 0 ? (
          <Alert title="No Campaigns yet." />
        ) : (
          <div className="table-scroll">
            <table className="data-table operations-table">
              <thead>
                <tr>
                  <th scope="col">Campaign</th>
                  <th scope="col">Status</th>
                  <th scope="col">Dates</th>
                  <th scope="col">Scope</th>
                  <th scope="col">Participants</th>
                  {managed.length > 0 ? <th scope="col">Participation</th> : null}
                </tr>
              </thead>
              <tbody>
                {campaigns.value.map((campaign) => {
                  const joined = new Set(campaign.participants.map((p) => p.authority_id));
                  const open = campaign.status !== 'closed';
                  return (
                    <tr key={campaign.campaign_id}>
                      <th scope="row">
                        <Link href={`/campaigns?campaign=${campaign.campaign_id}`}>{campaign.name}</Link>
                      </th>
                      <td>
                        <span className={`badge badge--${campaign.status}`}>{campaign.status}</span>
                      </td>
                      <td>
                        {formatDate(campaign.start_date)} to {formatDate(campaign.end_date)}
                      </td>
                      <td className="text-cell">{campaign.scope.map((unit) => unit.name).join(', ')}</td>
                      <td className="text-cell">
                        {campaign.participants.length === 0 ? 'None yet' : campaign.participants.map((p) => p.authority_name).join(', ')}
                      </td>
                      {managed.length > 0 ? (
                        <td>
                          {managed.map((authority) =>
                            joined.has(authority) ? (
                              <p key={authority}>{authority} participates</p>
                            ) : open ? (
                              <ActionForm
                                key={authority}
                                action={confirmParticipation}
                                submitLabel={`Confirm for ${authority}`}
                                label={`Confirm participation of ${authority} in ${campaign.name}`}
                              >
                                <input type="hidden" name="campaign_id" value={campaign.campaign_id} />
                                <input type="hidden" name="authority_id" value={authority} />
                              </ActionForm>
                            ) : (
                              <p key={authority}>Closed</p>
                            ),
                          )}
                        </td>
                      ) : null}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
