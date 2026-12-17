// Sections of the Authority_Dashboard (Requirements 8.6, 11.6, 15.1-15.3, 15.6). Stateless; every
// value and "no data" decision comes from the dashboard aggregation service.
import {
  SEVERITIES,
  type AuthorityDashboardView,
  type AuthoritySlaBreach,
  type CampaignStanding,
  type ContractorPerformance,
  type OverdueInspection,
} from '@roadfix/api-client';
import { MetricCard, NoData } from '@roadfix/ui';

import { TargetValue } from '../../../../components/target-value';
import { rankText } from '../../../../lib/authority-dashboard';
import {
  formatCount,
  formatCountOrNoData,
  formatDate,
  formatHours,
  formatOneDecimal,
  formatPercent,
  formatRand,
  formatSast,
  formatTargetValue,
  formatVariancePercent,
  targetLabel,
  type Formatted,
} from '../../../../lib/format';

/** A formatted value or the "no data" indicator. */
function Value({ value }: { value: Formatted }) {
  return value === null ? <NoData /> : <>{value}</>;
}

export function SummaryCards({ view }: { view: AuthorityDashboardView }) {
  const spendShare = formatPercent(view.spend_percent_of_budget);
  const repairs = formatCountOrNoData(view.repairs);
  return (
    <div className="metric-grid">
      <MetricCard
        label="Open Incidents"
        value={view.open_incidents_total === 0 ? null : formatCount(view.open_incidents_total)}
        detail="Received, verified, assigned or scheduled now"
      />
      <MetricCard label="Incidents repaired" value={repairs} detail={`Work_Orders closed in ${view.financial_year.label}`} />
      <MetricCard
        label="SLA compliance rate"
        value={formatPercent(view.sla_compliance_rate)}
        {...(repairs === null
          ? {}
          : { detail: `${formatCount(view.repairs_within_sla)} of ${repairs} repairs within the repair SLA` })}
      />
      <MetricCard label="Budget_Allocation" value={formatRand(view.budget_allocation)} detail={view.financial_year.label} />
      <MetricCard
        label="Spend"
        value={formatRand(view.spend)}
        detail={spendShare === null ? <>Share of Budget_Allocation: <NoData /></> : `${spendShare} of Budget_Allocation`}
      />
      <MetricCard label="Average cost per repair" value={formatRand(view.cost_per_repair)} detail="Spend divided by Incidents repaired" />
    </div>
  );
}

export function SeverityTable({ view }: { view: AuthorityDashboardView }) {
  return (
    <div className="table-scroll">
      <table className="data-table">
        <caption>Open Incidents and median repair time per Severity</caption>
        <thead>
          <tr>
            <th scope="col">Measure</th>
            {SEVERITIES.map((severity) => (
              <th key={severity} scope="col">
                {severity}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <th scope="row">Open Incidents</th>
            {SEVERITIES.map((severity) => (
              <td key={severity}>
                <Value value={formatCountOrNoData(view.open_incidents[severity])} />
              </td>
            ))}
          </tr>
          <tr>
            <th scope="row">Median repair time, verified to repaired ({view.financial_year.label})</th>
            {SEVERITIES.map((severity) => (
              <td key={severity}>
                <Value value={formatHours(view.median_repair_hours[severity])} />
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

export function ContractorTable({ contractors, period }: { contractors: readonly ContractorPerformance[]; period: string }) {
  if (contractors.length === 0) {
    return (
      <p>
        <NoData /> No in-house team or Contractor received a Work_Order from this Authority in {period}.
      </p>
    );
  }
  return (
    <div className="table-scroll">
      <table className="data-table">
        <caption>Contractor performance, {period}</caption>
        <thead>
          <tr>
            <th scope="col">In-house team or Contractor</th>
            <th scope="col">Work_Orders received</th>
            <th scope="col">Incidents repaired</th>
            <th scope="col">Median repair time</th>
            <th scope="col">Warranty failure rate</th>
            <th scope="col">Average cost per repair</th>
          </tr>
        </thead>
        <tbody>
          {contractors.map((row) => (
            <tr key={row.contractor_id}>
              <th scope="row">
                {row.name}
                {row.is_in_house ? <span className="unit-level">In-house team</span> : null}
              </th>
              <td>{formatCount(row.work_orders_received)}</td>
              <td>
                <Value value={formatCountOrNoData(row.repairs)} />
              </td>
              <td>
                <Value value={formatHours(row.median_repair_hours)} />
              </td>
              <td>
                <Value value={formatPercent(row.warranty_failure_rate)} />
              </td>
              <td>
                <Value value={formatRand(row.cost_per_repair)} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CampaignCard({ standing }: { standing: CampaignStanding }) {
  const headingId = `campaign-${standing.campaign_id}`;
  return (
    <section aria-labelledby={headingId} className="dashboard-section">
      <h3 id={headingId}>
        {standing.campaign_name}{' '}
        <span className="unit-level">
          {formatDate(standing.start_date)} to {formatDate(standing.end_date)}
        </span>
      </h3>
      <p>
        SLA compliance rate of this Authority&apos;s Campaign Incidents: <Value value={formatPercent(standing.sla_compliance_rate)} />.{' '}
        {rankText(standing)}
        {standing.last_updated === null ? null : (
          <>
            {' '}
            Campaign_Metrics last updated <time dateTime={standing.last_updated}>{formatSast(standing.last_updated)}</time>.
          </>
        )}
      </p>
      {!standing.metrics_available ? null : standing.targets.length === 0 ? (
        <p>
          <NoData label="no target" /> No Campaign target is set for this Authority&apos;s Geographic_Units.
        </p>
      ) : (
        <div className="table-scroll">
          <table className="data-table">
            <caption>Campaign targets for this Authority&apos;s Geographic_Units</caption>
            <thead>
              <tr>
                <th scope="col">Geographic_Unit</th>
                <th scope="col">Measure</th>
                <th scope="col">Target</th>
                <th scope="col">Actual</th>
                <th scope="col">Variance</th>
                <th scope="col">Variance % of target</th>
              </tr>
            </thead>
            <tbody>
              {standing.targets.map((target) => (
                <tr key={`${target.geographic_unit_id}:${target.measure}:${target.severity ?? ''}`}>
                  <th scope="row">{target.geographic_unit_name}</th>
                  <td>{targetLabel(target)}</td>
                  <td>
                    <TargetValue text={formatTargetValue(target.measure, target.target)} />
                  </td>
                  <td>
                    <TargetValue text={formatTargetValue(target.measure, target.actual)} />
                  </td>
                  <td>
                    <TargetValue text={formatTargetValue(target.measure, target.variance, true)} />
                  </td>
                  <td>
                    <TargetValue text={formatVariancePercent(target.variance_percent)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function CampaignStandings({ campaigns }: { campaigns: readonly CampaignStanding[] }) {
  if (campaigns.length === 0) {
    return <p>This Authority is not a participant in an active Campaign.</p>;
  }
  return (
    <>
      {campaigns.map((standing) => (
        <CampaignCard key={standing.campaign_id} standing={standing} />
      ))}
    </>
  );
}

function shownOf(shown: number, total: number, noun: string): string | null {
  return shown < total ? `The ${formatCount(shown)} most overdue of ${formatCount(total)} ${noun} are listed.` : null;
}

export function SlaBreachList({ breaches, total }: { breaches: readonly AuthoritySlaBreach[]; total: number }) {
  if (total === 0) {
    return <p>No open Incident of this Authority is past its repair SLA.</p>;
  }
  const more = shownOf(breaches.length, total, 'Incidents');
  return (
    <>
      {more === null ? null : <p className="note">{more}</p>}
      <div className="table-scroll">
        <table className="data-table">
          <caption>Open Incidents past the repair SLA, most overdue first</caption>
          <thead>
            <tr>
              <th scope="col">Reference number</th>
              <th scope="col">Owning Authority</th>
              <th scope="col">Severity</th>
              <th scope="col">Geographic_Unit</th>
              <th scope="col">Hours beyond the repair SLA</th>
            </tr>
          </thead>
          <tbody>
            {breaches.map((breach) => (
              <tr key={breach.incident_id}>
                <th scope="row">{breach.reference_number}</th>
                <td>{breach.authority_name}</td>
                <td>{breach.severity ?? <NoData label="not graded" />}</td>
                <td>
                  {breach.settlement_area_name === null ? (
                    <NoData label="unlocated" />
                  ) : (
                    `${breach.settlement_area_name}${breach.municipality_name === null ? '' : `, ${breach.municipality_name}`}`
                  )}
                </td>
                <td>
                  <Value value={formatOneDecimal(breach.hours_beyond_sla)} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function OverdueInspectionList({ inspections, total }: { inspections: readonly OverdueInspection[]; total: number }) {
  if (total === 0) {
    return <p>No inspection of this Authority&apos;s repairs is overdue.</p>;
  }
  const more = shownOf(inspections.length, total, 'overdue inspections');
  return (
    <>
      {more === null ? null : <p className="note">{more}</p>}
      <div className="table-scroll">
        <table className="data-table">
          <caption>Repairs selected for inspection with no result 10 working days after Work_Order closure</caption>
          <thead>
            <tr>
              <th scope="col">Reference number</th>
              <th scope="col">Status</th>
              <th scope="col">Severity</th>
              <th scope="col">Repaired by</th>
              <th scope="col">Work_Order closed</th>
              <th scope="col">Inspection due</th>
            </tr>
          </thead>
          <tbody>
            {inspections.map((inspection) => (
              <tr key={inspection.inspection_id}>
                <th scope="row">{inspection.reference_number}</th>
                <td>
                  <span className="badge badge--overdue">Inspection overdue</span>
                </td>
                <td>{inspection.severity ?? <NoData label="not graded" />}</td>
                <td>{inspection.contractor_name}</td>
                <td>
                  <time dateTime={inspection.work_order_closed_at}>{formatSast(inspection.work_order_closed_at)}</time>
                </td>
                <td>
                  <time dateTime={inspection.due_at}>{formatSast(inspection.due_at)}</time>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

/** Everything shown for one Authority and financial year. */
export function AuthorityDashboardSections({ view }: { view: AuthorityDashboardView }) {
  const period = `financial year ${view.financial_year.label}`;
  return (
    <>
      <section aria-labelledby="summary-heading" className="dashboard-section">
        <h2 id="summary-heading">Backlog, repairs and money, {period}</h2>
        <SummaryCards view={view} />
        <SeverityTable view={view} />
      </section>
      <section aria-labelledby="breaches-heading" className="dashboard-section">
        <h2 id="breaches-heading">SLA breach list</h2>
        <SlaBreachList breaches={view.sla_breaches} total={view.sla_breach_count} />
      </section>
      <section aria-labelledby="inspections-heading" className="dashboard-section">
        <h2 id="inspections-heading">Inspections overdue</h2>
        <OverdueInspectionList inspections={view.inspections_overdue} total={view.inspections_overdue_count} />
      </section>
      <section aria-labelledby="contractors-heading" className="dashboard-section">
        <h2 id="contractors-heading">Contractor performance</h2>
        <ContractorTable contractors={view.contractors} period={period} />
      </section>
      <section aria-labelledby="campaigns-heading" className="dashboard-section">
        <h2 id="campaigns-heading">Active Campaigns</h2>
        <CampaignStandings campaigns={view.campaigns} />
      </section>
    </>
  );
}
