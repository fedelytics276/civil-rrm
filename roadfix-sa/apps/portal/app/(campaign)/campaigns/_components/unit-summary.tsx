// Campaign_Metrics of the selected Geographic_Unit: metric cards (3.7, 3.8, 3.11), repair status
// counts (3.5), Severity mix (3.6) and targets with variance (3.10). Stateless.
import type { TargetResult, UnitMetrics, UnitView } from '@roadfix/api-client';
import { MetricCard, NoData } from '@roadfix/ui';

import {
  DISPLAYED_STATUSES,
  SEVERITY_MIX_KEYS,
  formatCount,
  formatOneDecimal,
  formatPercent,
  formatRand,
  formatTargetValue,
  formatVariancePercent,
  targetLabel,
  unitLevelLabel,
} from '../../../../lib/campaign-dashboard';

const STATUS_LABELS: Record<string, string> = {
  received: 'Received',
  verified: 'Verified',
  assigned: 'Assigned',
  scheduled: 'Scheduled',
  repaired: 'Repaired',
  closed: 'Closed',
};

export function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function severityLabel(key: string): string {
  return key === 'not graded' ? 'Not graded' : key;
}

/** A value or the "no target" / "no data" indicator. */
export function TargetValue({ text }: { text: string }) {
  return text === 'no target' || text === 'no data' ? <NoData label={text} /> : <>{text}</>;
}

export function MetricCards({ metrics }: { metrics: UnitMetrics }) {
  const spendShare = formatPercent(metrics.spend_percent_of_budget);
  const density = formatOneDecimal(metrics.backlog_per_100km);
  const unsplit = Number(metrics.budget_allocation_unsplit);
  return (
    <div className="metric-grid">
      <MetricCard label="Identified Incidents" value={formatCount(metrics.incidents)} />
      <MetricCard label="Open backlog" value={formatCount(metrics.open_backlog)} />
      <MetricCard
        label="SLA compliance rate"
        value={formatPercent(metrics.sla_compliance_rate)}
        detail={`${formatCount(metrics.repaired_within_sla)} of ${formatCount(metrics.sla_divisor)} repaired or breached Incidents repaired within SLA`}
      />
      <MetricCard
        label="Budget_Allocation"
        value={formatRand(metrics.budget_allocation)}
        {...(unsplit > 0 ? { detail: `${formatRand(metrics.budget_allocation_unsplit) ?? ''} recorded against this unit and not split to the units below` } : {})}
      />
      <MetricCard
        label="Spend"
        value={formatRand(metrics.spend)}
        detail={spendShare === null ? <>Share of Budget_Allocation: <NoData /></> : `${spendShare} of Budget_Allocation`}
      />
      <MetricCard
        label="Average cost per repair"
        value={formatRand(metrics.cost_per_repair)}
        detail={`${formatCount(metrics.repaired)} Incidents repaired or closed`}
      />
      <MetricCard
        label="Open backlog per 100 km of paved road"
        value={density}
        detail={metrics.backlog_band === 'no data' ? <>Map band: <NoData /></> : `Map band ${String(metrics.backlog_band)}`}
      />
    </div>
  );
}

export function StatusAndSeverityTables({ metrics, caption }: { metrics: UnitMetrics; caption: string }) {
  return (
    <div className="table-pair">
      <table className="data-table">
        <caption>Repair status of Campaign Incidents, {caption}</caption>
        <thead>
          <tr>
            {DISPLAYED_STATUSES.map((status) => (
              <th key={status} scope="col">
                {statusLabel(status)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            {DISPLAYED_STATUSES.map((status) => (
              <td key={status}>{formatCount(metrics.status_counts[status] ?? 0)}</td>
            ))}
          </tr>
        </tbody>
      </table>
      <table className="data-table">
        <caption>Severity mix of open Campaign Incidents, {caption}</caption>
        <thead>
          <tr>
            {SEVERITY_MIX_KEYS.map((key) => (
              <th key={key} scope="col">
                {severityLabel(key)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            {SEVERITY_MIX_KEYS.map((key) => (
              <td key={key}>{formatCount(metrics.severity_mix[key] ?? 0)}</td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

export function TargetsTable({ targets, caption }: { targets: readonly TargetResult[]; caption: string }) {
  if (targets.length === 0) {
    return <p>No targets are set for this Campaign.</p>;
  }
  return (
    <table className="data-table">
      <caption>Campaign targets, {caption}</caption>
      <thead>
        <tr>
          <th scope="col">Measure</th>
          <th scope="col">Target</th>
          <th scope="col">Actual</th>
          <th scope="col">Variance</th>
          <th scope="col">Variance % of target</th>
        </tr>
      </thead>
      <tbody>
        {targets.map((target) => (
          <tr key={`${target.measure}:${target.severity ?? ''}`}>
            <th scope="row">{targetLabel(target)}</th>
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
  );
}

/** Everything shown for the selected unit; a unit outside the user's jurisdiction shows no metrics. */
export function UnitSummary({ unit, unlocated }: { unit: UnitView; unlocated: UnitView | null }) {
  const caption = unit.name;
  return (
    <section aria-labelledby="selected-unit-heading" className="dashboard-section">
      <h2 id="selected-unit-heading">
        {unit.name} <span className="unit-level">{unitLevelLabel(unit)}</span>
      </h2>
      {unit.metrics === null ? (
        <p>Campaign_Metrics of this Geographic_Unit are not shown: it is outside your Authority&apos;s jurisdiction.</p>
      ) : (
        <>
          <MetricCards metrics={unit.metrics} />
          {unlocated?.metrics ? (
            <div className="metric-grid metric-grid--single">
              <MetricCard
                label="Unlocated Incidents"
                value={formatCount(unlocated.metrics.incidents)}
                detail="Outside every Municipality boundary or inside more than one. They are not in any Province total and wait in the War_Room triage queue."
              />
            </div>
          ) : null}
          <StatusAndSeverityTables metrics={unit.metrics} caption={caption} />
          <TargetsTable targets={unit.targets} caption={caption} />
        </>
      )}
    </section>
  );
}
