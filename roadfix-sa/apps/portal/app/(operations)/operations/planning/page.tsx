import type { Metadata } from 'next';
import { RankedIncidentListSchema, validated } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { AuthoritySwitch, LoadFailure, Location, OperationsHeader, SeverityText, StatusText, TextField } from '../../../../components/operations';
import { riskClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { formatCount, formatSast } from '../../../../lib/format';
import { boundAuthorities, load, param, selectedAuthority } from '../../../../lib/operations-data';
import { RISK_FACTOR_LABELS } from '../../../../lib/operations-forms';
import { requireOperationsPage } from '../../../../lib/server-session';
import { planWork } from '../_actions/planning';

export const metadata: Metadata = { title: 'Planning and Work_Orders' };

const LIMIT = 200;

/**
 * Roads_Manager planning: the Authority's open Incidents ranked by Risk_Score (9.5, 9.7), work
 * packages of 2 to 200 nearby Incidents (9.6, 9.8) and Work_Orders for selected Incidents or a
 * work package, assigned to an in-house team or accredited Contractor (10.1, 10.2, 10.8).
 */
export default async function PlanningPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { session } = await requireOperationsPage('planning');
  const authorityId = selectedAuthority(session, 'roads_manager', param((await searchParams).authority));
  const title = 'Planning and Work_Orders';
  if (authorityId === undefined) {
    return (
      <>
        <OperationsHeader title={title} />
        <Alert title="No Authority on your account">Your Roads_Manager role names no Authority. Contact your Platform_Administrator.</Alert>
      </>
    );
  }
  const config = loadConfig();
  const ranked = await load('the ranked repair list', () =>
    validated(
      riskClient(config, session.accessToken).GET('/planning/ranked-incidents', {
        params: { query: { authority_id: authorityId, limit: LIMIT } },
      }),
      RankedIncidentListSchema,
      'GET /planning/ranked-incidents',
    ),
  );
  const href = (authority: string) => `/operations/planning?authority=${encodeURIComponent(authority)}`;
  const packages = ranked.ok ? [...new Set(ranked.value.items.flatMap((i) => (i.work_package_id === null ? [] : [i.work_package_id])))] : [];

  return (
    <>
      <OperationsHeader title={title}>
        <AuthoritySwitch authorities={boundAuthorities(session, 'roads_manager')} selected={authorityId} href={href} />
      </OperationsHeader>
      {!ranked.ok ? (
        <LoadFailure failure={ranked.failure} retryHref={href(authorityId)} />
      ) : ranked.value.items.length === 0 ? (
        <Alert title={`${authorityId} has no open Incidents.`} />
      ) : (
        <>
          <section className="dashboard-section" aria-labelledby="ranked">
            <h2 id="ranked">
              Ranked repair list ({formatCount(ranked.value.total)} open Incidents
              {ranked.value.total > ranked.value.items.length ? `, first ${String(ranked.value.items.length)} shown` : ''})
            </h2>
            <p className="note">
              Highest Risk_Score first; equal scores by earliest report. Select Incidents, then create a work package or a
              Work_Order for them.
            </p>
            <ActionForm action={planWork} label="Plan the selected Incidents">
              <input type="hidden" name="authority_id" value={authorityId} />
              <div className="table-scroll">
                <table className="data-table operations-table">
                  <thead>
                    <tr>
                      <th scope="col">Select</th>
                      <th scope="col">Rank</th>
                      <th scope="col">Risk_Score</th>
                      <th scope="col">Severity</th>
                      <th scope="col">Status</th>
                      <th scope="col">Reported</th>
                      <th scope="col">Location</th>
                      <th scope="col">Work package</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ranked.value.items.map((item) => (
                      <tr key={item.incident_id}>
                        <td>
                          <input
                            type="checkbox"
                            name="incident_ids[]"
                            value={item.incident_id}
                            aria-label={`Select Incident ranked ${String(item.rank)}`}
                          />
                        </td>
                        <th scope="row">{item.rank}</th>
                        <td>
                          {item.risk_score ?? 'pending'}
                          {item.risk_partial ? (
                            <span className="unit-level">
                              partial: no {item.risk_missing_factors.map((factor) => RISK_FACTOR_LABELS[factor].toLowerCase()).join(', ')}
                            </span>
                          ) : null}
                        </td>
                        <td>
                          <SeverityText severity={item.severity} />
                        </td>
                        <td>
                          <StatusText status={item.status} />
                        </td>
                        <td>{formatSast(item.reported_at)}</td>
                        <td>
                          <Location longitude={item.longitude} latitude={item.latitude} />
                        </td>
                        <td>{item.work_package_id === null ? '—' : <code>{item.work_package_id}</code>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="form-grid">
                <fieldset className="metric-set">
                  <legend>Work package</legend>
                  <TextField
                    name="distance_m"
                    label="Distance (m)"
                    type="number"
                    min={50}
                    max={5000}
                    step={1}
                    hint="Every selected Incident within this distance of another: 50 to 5,000 m; 2 to 200 Incidents."
                  />
                  <button type="submit" name="intent" value="work-package">
                    Create work package
                  </button>
                </fieldset>
                <fieldset className="metric-set">
                  <legend>Work_Order</legend>
                  <TextField
                    name="contractor_id"
                    label="Contractor or in-house team identifier"
                    hint="1 to 100 verified or assigned Incidents; the Contractor must be accredited."
                  />
                  <button type="submit" name="intent" value="work-order">
                    Create Work_Order
                  </button>
                </fieldset>
              </div>
            </ActionForm>
          </section>

          <section className="dashboard-section form-panel" aria-labelledby="package-order">
            <h2 id="package-order">Work_Order for a work package</h2>
            {packages.length === 0 ? (
              <p className="note">No open work package holds an Incident of this list.</p>
            ) : (
              <ActionForm action={planWork} label="Create a Work_Order for a work package">
                <input type="hidden" name="authority_id" value={authorityId} />
                <div className="form-grid">
                  <label className="field">
                    <span>Work package</span>
                    <select name="work_package_id" defaultValue="" required>
                      <option value="">Choose a work package</option>
                      {packages.map((id) => (
                        <option key={id} value={id}>
                          {id}
                        </option>
                      ))}
                    </select>
                  </label>
                  <TextField name="contractor_id" label="Contractor or in-house team identifier" required />
                </div>
                <div className="action-form__actions">
                  <button type="submit" name="intent" value="work-order-package">
                    Create Work_Order
                  </button>
                </div>
              </ActionForm>
            )}
          </section>
        </>
      )}
    </>
  );
}
