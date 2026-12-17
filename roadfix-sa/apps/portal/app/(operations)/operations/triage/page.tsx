import type { Metadata } from 'next';
import { INCIDENT_REJECTION_REASONS, SEVERITIES, TriageIncidentQueueSchema, validated } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { LoadFailure, Location, OperationsHeader, AuthoritySwitch } from '../../../../components/operations';
import { dedupClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { formatSast } from '../../../../lib/format';
import { boundAuthorities, load, param, selectedAuthority } from '../../../../lib/operations-data';
import { requireOperationsPage } from '../../../../lib/server-session';
import { mergeIncidents, rejectIncident, verifyIncident } from '../_actions/triage';

export const metadata: Metadata = { title: 'Triage' };

const QUEUE_LIMIT = 200;

/**
 * Triage_Officer page: the received Incidents of the officer's Authority, each verified with a
 * Severity (5.6) or rejected with a reason (5.5), and the merge of two Incidents (5.7).
 */
export default async function TriagePage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { session } = await requireOperationsPage('triage');
  const authorityId = selectedAuthority(session, 'triage_officer', param((await searchParams).authority));
  const title = 'Triage';
  if (authorityId === undefined) {
    return (
      <>
        <OperationsHeader title={title} />
        <Alert title="No Authority on your account">Your Triage_Officer role names no Authority. Contact your Platform_Administrator.</Alert>
      </>
    );
  }
  const config = loadConfig();
  const queue = await load('the triage queue', () =>
    validated(
      dedupClient(config, session.accessToken).GET('/triage/incidents', {
        params: { query: { authority_id: authorityId, limit: QUEUE_LIMIT } },
      }),
      TriageIncidentQueueSchema,
      'GET /triage/incidents',
    ),
  );
  const href = (authority: string) => `/operations/triage?authority=${encodeURIComponent(authority)}`;
  return (
    <>
      <OperationsHeader title={title}>
        <AuthoritySwitch authorities={boundAuthorities(session, 'triage_officer')} selected={authorityId} href={href} />
        <p className="note">
          Received Incidents of {authorityId}, earliest reported first. Verify each real pothole with a Severity, reject it with a
          reason, or merge duplicates.
        </p>
      </OperationsHeader>
      {!queue.ok ? (
        <LoadFailure failure={queue.failure} retryHref={href(authorityId)} />
      ) : queue.value.items.length === 0 ? (
        <Alert title="No received Incidents are waiting for triage." />
      ) : (
        <>
          <section className="dashboard-section" aria-labelledby="triage-queue">
            <h2 id="triage-queue">
              Received Incidents ({queue.value.total}
              {queue.value.total > queue.value.items.length ? `, first ${String(queue.value.items.length)} shown` : ''})
            </h2>
            <div className="table-scroll">
              <table className="data-table operations-table">
                <thead>
                  <tr>
                    <th scope="col">Reference</th>
                    <th scope="col">Reported</th>
                    <th scope="col">Location</th>
                    <th scope="col">Municipality</th>
                    <th scope="col">Reports</th>
                    <th scope="col">Verify</th>
                    <th scope="col">Reject</th>
                  </tr>
                </thead>
                <tbody>
                  {queue.value.items.map((item) => (
                    <tr key={item.incident_id}>
                      <th scope="row">{item.reference_number}</th>
                      <td>{formatSast(item.reported_at)}</td>
                      <td>
                        <Location longitude={item.longitude} latitude={item.latitude} />
                      </td>
                      <td>{item.municipality_id ?? '—'}</td>
                      <td>{item.linked_report_count}</td>
                      <td>
                        <ActionForm action={verifyIncident} submitLabel="Verify" label={`Verify ${item.reference_number}`}>
                          <input type="hidden" name="incident_id" value={item.incident_id} />
                          <label className="field">
                            <span>Severity</span>
                            <select name="severity" defaultValue="" required>
                              <option value="">Choose</option>
                              {SEVERITIES.map((severity) => (
                                <option key={severity}>{severity}</option>
                              ))}
                            </select>
                          </label>
                        </ActionForm>
                      </td>
                      <td>
                        <ActionForm action={rejectIncident} submitLabel="Reject" label={`Reject ${item.reference_number}`}>
                          <input type="hidden" name="incident_id" value={item.incident_id} />
                          <label className="field">
                            <span>Reason</span>
                            <select name="reason" defaultValue="" required>
                              <option value="">Choose</option>
                              {INCIDENT_REJECTION_REASONS.map((reason) => (
                                <option key={reason}>{reason}</option>
                              ))}
                            </select>
                          </label>
                        </ActionForm>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          <section className="dashboard-section form-panel" aria-labelledby="merge">
            <h2 id="merge">Merge two Incidents</h2>
            <p className="note">
              Every Report and reporter of the duplicate moves to the surviving Incident, and the duplicate is rejected as
              &quot;duplicate&quot;.
            </p>
            <ActionForm action={mergeIncidents} submitLabel="Merge" label="Merge two Incidents" resetOnSuccess>
              <div className="form-grid">
                {(['surviving_incident_id', 'duplicate_incident_id'] as const).map((name) => (
                  <label className="field" key={name}>
                    <span>{name === 'surviving_incident_id' ? 'Surviving Incident' : 'Duplicate Incident'}</span>
                    <select name={name} defaultValue="" required>
                      <option value="">Choose an Incident</option>
                      {queue.value.items.map((item) => (
                        <option key={item.incident_id} value={item.incident_id}>
                          {item.reference_number} ({item.latitude.toFixed(5)}, {item.longitude.toFixed(5)})
                        </option>
                      ))}
                    </select>
                  </label>
                ))}
              </div>
            </ActionForm>
          </section>
        </>
      )}
    </>
  );
}
