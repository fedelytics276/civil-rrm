import type { Metadata } from 'next';
import { DisputeQueueSchema, validated } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { AuthoritySelect, LoadFailure, Location, OperationsHeader, SeverityText, StatusText } from '../../../../components/operations';
import { routingClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { formatCount, formatSast } from '../../../../lib/format';
import { load, loadAuthorities } from '../../../../lib/operations-data';
import { requireOperationsPage } from '../../../../lib/server-session';
import { resolveDispute } from '../_actions/war-room';

export const metadata: Metadata = { title: 'Ownership disputes' };

/**
 * War_Room_Operator resolution of open ownership disputes: reassign the Incident to another
 * Authority, which also updates the matched Road_Segment's owner (6.8), or confirm the current
 * Authority (6.9).
 */
export default async function DisputesPage() {
  const { session } = await requireOperationsPage('disputes');
  const config = loadConfig();
  const [queue, authorities] = await Promise.all([
    load('the ownership dispute queue', () =>
      validated(
        routingClient(config, session.accessToken).GET('/triage/ownership-disputes', { params: { query: { limit: 200 } } }),
        DisputeQueueSchema,
        'GET /triage/ownership-disputes',
      ),
    ),
    loadAuthorities(config, session),
  ]);
  const authorityList = authorities.ok ? authorities.value : [];
  return (
    <>
      <OperationsHeader title="Ownership disputes" />
      {authorities.ok ? null : <LoadFailure failure={authorities.failure} retryHref="/operations/disputes" />}
      {!queue.ok ? (
        <LoadFailure failure={queue.failure} retryHref="/operations/disputes" />
      ) : queue.value.items.length === 0 ? (
        <Alert title="No open ownership disputes." />
      ) : (
        <section className="dashboard-section" aria-labelledby="disputes">
          <h2 id="disputes">Open disputes ({formatCount(queue.value.open_count)})</h2>
          <div className="table-scroll">
            <table className="data-table operations-table">
              <thead>
                <tr>
                  <th scope="col">Incident</th>
                  <th scope="col">Disputed by</th>
                  <th scope="col">Proposed owner</th>
                  <th scope="col">Reason</th>
                  <th scope="col">Resolve</th>
                </tr>
              </thead>
              <tbody>
                {queue.value.items.map(({ dispute, incident_status, severity, longitude, latitude }) => (
                  <tr key={dispute.id}>
                    <th scope="row">
                      <code>{dispute.incident_id}</code>
                      <span className="unit-level">
                        <StatusText status={incident_status} /> <SeverityText severity={severity} /> ·{' '}
                        <Location longitude={longitude} latitude={latitude} />
                      </span>
                    </th>
                    <td>
                      {dispute.disputing_authority_id}
                      <span className="unit-level">{formatSast(dispute.created_at)}</span>
                    </td>
                    <td>{dispute.proposed_authority_id}</td>
                    <td className="text-cell">{dispute.reason}</td>
                    <td>
                      <ActionForm action={resolveDispute} submitLabel="Resolve" label={`Resolve the dispute on ${dispute.incident_id}`}>
                        <input type="hidden" name="dispute_id" value={dispute.id} />
                        <fieldset className="choice">
                          <legend>Decision</legend>
                          <label className="check">
                            <input type="radio" name="resolution" value="reassigned" defaultChecked /> Reassign to
                          </label>
                          <label className="check">
                            <input type="radio" name="resolution" value="confirmed" /> Keep {dispute.disputing_authority_id}
                          </label>
                        </fieldset>
                        <AuthoritySelect
                          name="authority_id"
                          label="New Authority (when reassigning)"
                          authorities={authorityList}
                          defaultValue={dispute.proposed_authority_id}
                          required={false}
                        />
                      </ActionForm>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
