import type { Metadata } from 'next';
import Link from 'next/link';
import {
  RoutingTriageQueueSchema,
  UnlocatedQueueSchema,
  WarRoomEscalationQueueSchema,
  validated,
  type AuthorityOption,
  type TriageReason,
} from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { AuthoritySelect, LoadFailure, Location, OperationsHeader, SeverityText, TextField } from '../../../../components/operations';
import { escalationClient, geoIoClient, routingClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { formatCount, formatSast } from '../../../../lib/format';
import { load, loadAuthorities, param } from '../../../../lib/operations-data';
import { ROUTING_TRIAGE_REASONS, suggestedAuthorities, TRIAGE_REASON_LABELS, triageDetail } from '../../../../lib/operations-view';
import { requireOperationsPage } from '../../../../lib/server-session';
import { assignAuthority, assignGeography } from '../_actions/war-room';

export const metadata: Metadata = { title: 'War Room queues' };

const LIMIT = 200;

/** Suggested owners first, then every other Authority. */
function ordered(authorities: readonly AuthorityOption[], suggested: readonly string[]): AuthorityOption[] {
  const first = authorities.filter((a) => suggested.includes(a.authority_id));
  return [...first, ...authorities.filter((a) => !suggested.includes(a.authority_id))];
}

/**
 * War_Room_Operator queues: unlocated Incidents placed by hand (1.7); ambiguous ownership, no road
 * match and routing-blocked Incidents assigned to an Authority (6.5, 18.7); and the escalation
 * queue of Incidents unacknowledged after three SLA periods (8.4).
 */
export default async function WarRoomPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { session } = await requireOperationsPage('war-room');
  const requested = param((await searchParams).reason);
  const reason = ROUTING_TRIAGE_REASONS.find((r) => r === requested);
  const config = loadConfig();
  const token = session.accessToken;
  const [routing, unlocated, escalations, authorities] = await Promise.all([
    load('the War_Room triage queue', () =>
      validated(
        routingClient(config, token).GET('/triage/routing', { params: { query: { limit: LIMIT, ...(reason ? { reason } : {}) } } }),
        RoutingTriageQueueSchema,
        'GET /triage/routing',
      ),
    ),
    load('the unlocated Incident queue', () =>
      validated(geoIoClient(config, token).GET('/triage/unlocated', { params: { query: { limit: LIMIT } } }), UnlocatedQueueSchema, 'GET /triage/unlocated'),
    ),
    load('the War_Room escalation queue', () =>
      validated(
        escalationClient(config, token).GET('/escalations/war-room', { params: { query: { limit: LIMIT } } }),
        WarRoomEscalationQueueSchema,
        'GET /escalations/war-room',
      ),
    ),
    loadAuthorities(config, session),
  ]);
  const authorityList = authorities.ok ? authorities.value : [];
  const filterHref = (value: TriageReason | undefined) => (value ? `/operations/war-room?reason=${encodeURIComponent(value)}` : '/operations/war-room');

  return (
    <>
      <OperationsHeader title="War Room queues" />
      {authorities.ok ? null : <LoadFailure failure={authorities.failure} retryHref="/operations/war-room" />}

      <section className="dashboard-section" aria-labelledby="unlocated">
        <h2 id="unlocated">Unlocated Incidents{unlocated.ok ? ` (${formatCount(unlocated.value.unlocated_count)})` : ''}</h2>
        <p className="note">
          Each Incident lies outside every Municipality boundary or inside more than one. Assign the Metro or Local Municipality
          and its Urban or Rural Settlement_Area; the Province is set from the Municipality.
        </p>
        {!unlocated.ok ? (
          <LoadFailure failure={unlocated.failure} retryHref="/operations/war-room" />
        ) : unlocated.value.items.length === 0 ? (
          <Alert title="No unlocated Incidents." />
        ) : (
          <div className="table-scroll">
            <table className="data-table operations-table">
              <thead>
                <tr>
                  <th scope="col">Incident</th>
                  <th scope="col">Location</th>
                  <th scope="col">Queued</th>
                  <th scope="col">Assign Geographic_Units</th>
                </tr>
              </thead>
              <tbody>
                {unlocated.value.items.map((item) => (
                  <tr key={item.incident_id}>
                    <th scope="row">
                      <code>{item.incident_id}</code>
                      <span className="unit-level">{item.cause ?? item.status}</span>
                    </th>
                    <td>
                      <Location longitude={item.longitude} latitude={item.latitude} />
                    </td>
                    <td>{formatSast(item.queued_at)}</td>
                    <td>
                      <ActionForm action={assignGeography} submitLabel="Assign" label={`Assign Geographic_Units to ${item.incident_id}`}>
                        <input type="hidden" name="incident_id" value={item.incident_id} />
                        <datalist id={`municipalities-${item.incident_id}`}>
                          {item.candidate_municipality_ids.map((id) => (
                            <option key={id} value={id} />
                          ))}
                        </datalist>
                        <div className="form-grid">
                          <TextField
                            name="municipality_id"
                            label="Metro or Local Municipality"
                            list={`municipalities-${item.incident_id}`}
                            required
                            maxLength={100}
                            {...(item.candidate_municipality_ids.length > 0 ? { hint: `Boundaries containing it: ${item.candidate_municipality_ids.join(', ')}` } : {})}
                          />
                          <TextField name="settlement_area_id" label="Settlement_Area (Urban or Rural)" required maxLength={100} />
                        </div>
                      </ActionForm>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="dashboard-section" aria-labelledby="routing-queue">
        <h2 id="routing-queue">Routing triage queue</h2>
        <nav aria-label="Filter by reason" className="authority-switch">
          <ul>
            <li>
              <Link href={filterHref(undefined)} {...(reason === undefined ? { 'aria-current': 'page' as const } : {})}>
                All
              </Link>
            </li>
            {ROUTING_TRIAGE_REASONS.map((value) => (
              <li key={value}>
                <Link href={filterHref(value)} {...(reason === value ? { 'aria-current': 'page' as const } : {})}>
                  {TRIAGE_REASON_LABELS[value]}
                  {routing.ok ? ` (${formatCount(routing.value.counts[value] ?? 0)})` : ''}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        {!routing.ok ? (
          <LoadFailure failure={routing.failure} retryHref={filterHref(reason)} />
        ) : routing.value.items.length === 0 ? (
          <Alert title="No verified Incidents are waiting for a War_Room assignment." />
        ) : (
          <div className="table-scroll">
            <table className="data-table operations-table">
              <thead>
                <tr>
                  <th scope="col">Incident</th>
                  <th scope="col">Reason</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Location</th>
                  <th scope="col">Queued</th>
                  <th scope="col">Assign to Authority</th>
                </tr>
              </thead>
              <tbody>
                {routing.value.items.map((item) => (
                  <tr key={`${item.incident_id}-${item.reason}`}>
                    <th scope="row">
                      <code>{item.incident_id}</code>
                    </th>
                    <td>
                      {TRIAGE_REASON_LABELS[item.reason]}
                      <span className="unit-level">{triageDetail(item)}</span>
                    </td>
                    <td>
                      <SeverityText severity={item.severity} />
                    </td>
                    <td>
                      <Location longitude={item.longitude} latitude={item.latitude} />
                    </td>
                    <td>{formatSast(item.queued_at)}</td>
                    <td>
                      <ActionForm action={assignAuthority} submitLabel="Assign" label={`Assign ${item.incident_id} to an Authority`}>
                        <input type="hidden" name="incident_id" value={item.incident_id} />
                        <AuthoritySelect name="authority_id" label="Authority" authorities={ordered(authorityList, suggestedAuthorities(item))} />
                      </ActionForm>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="dashboard-section" aria-labelledby="escalations">
        <h2 id="escalations">Escalation queue{escalations.ok ? ` (${formatCount(escalations.value.total)})` : ''}</h2>
        <p className="note">
          Incidents still unacknowledged by their Authority after the Roads_Manager and head of department escalations.
        </p>
        {!escalations.ok ? (
          <LoadFailure failure={escalations.failure} retryHref="/operations/war-room" />
        ) : escalations.value.items.length === 0 ? (
          <Alert title="No escalated Incidents." />
        ) : (
          <div className="table-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th scope="col">Incident</th>
                  <th scope="col">Authority</th>
                  <th scope="col">Severity</th>
                  <th scope="col">Assigned</th>
                  <th scope="col">Acknowledgement SLA</th>
                  <th scope="col">Escalated to War_Room</th>
                </tr>
              </thead>
              <tbody>
                {escalations.value.items.map((item) => (
                  <tr key={item.incident_id}>
                    <th scope="row">
                      <code>{item.incident_id}</code>
                    </th>
                    <td>{item.authority_id}</td>
                    <td>
                      <SeverityText severity={item.severity} />
                    </td>
                    <td>{formatSast(item.assigned_at)}</td>
                    <td>{item.acknowledgement_sla_hours} h</td>
                    <td>{formatSast(item.escalated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
