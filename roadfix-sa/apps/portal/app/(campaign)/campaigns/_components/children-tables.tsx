// Child Geographic_Units of the selection (3.2-3.5): one table per group (Provinces; Metro and
// District groups with Local municipalities under their District; Urban and Rural areas), showing
// one metric set at a time. Units outside the user's jurisdiction show no metrics (3.15).
import type { CampaignMetricsView, TargetResult, UnitView } from '@roadfix/api-client';
import { NoData } from '@roadfix/ui';
import type { ReactNode } from 'react';

import {
  DISPLAYED_STATUSES,
  SEVERITY_MIX_KEYS,
  canDrillDown,
  formatCount,
  formatOneDecimal,
  formatPercent,
  formatRand,
  formatTargetValue,
  formatVariancePercent,
  groupLabel,
  targetLabel,
  unitLevelLabel,
  type Formatted,
} from '../../../../lib/campaign-dashboard';
import { TargetValue } from '../../../../components/target-value';
import { severityLabel, statusLabel } from './unit-summary';

export type MetricSet = 'summary' | 'status' | 'severity' | 'targets';

export const METRIC_SETS: readonly { id: MetricSet; label: string }[] = [
  { id: 'summary', label: 'Summary' },
  { id: 'status', label: 'Repair status' },
  { id: 'severity', label: 'Severity mix' },
  { id: 'targets', label: 'Targets' },
];

interface Column {
  key: string;
  label: string;
  cell: (unit: UnitView) => ReactNode;
}

function value(text: Formatted): ReactNode {
  return text ?? <NoData />;
}

function targetCell(target: TargetResult | undefined): ReactNode {
  if (target === undefined) {
    return <NoData label="no target" />;
  }
  return (
    <>
      <TargetValue text={formatTargetValue(target.measure, target.actual)} /> of{' '}
      <TargetValue text={formatTargetValue(target.measure, target.target)} />
      <br />
      <small>
        Variance <TargetValue text={formatTargetValue(target.measure, target.variance, true)} /> (
        <TargetValue text={formatVariancePercent(target.variance_percent)} />)
      </small>
    </>
  );
}

function targetKey(target: Pick<TargetResult, 'measure' | 'severity'>): string {
  return `${target.measure}:${target.severity ?? ''}`;
}

/** Columns of a metric set. Target columns follow the Campaign's target keys, the same for every unit. */
export function columnsFor(set: MetricSet, targetKeys: readonly Pick<TargetResult, 'measure' | 'severity'>[]): Column[] {
  const metric = (cell: (m: NonNullable<UnitView['metrics']>) => ReactNode) => (unit: UnitView) =>
    unit.metrics === null ? null : cell(unit.metrics);
  switch (set) {
    case 'summary':
      return [
        { key: 'incidents', label: 'Identified Incidents', cell: metric((m) => formatCount(m.incidents)) },
        { key: 'backlog', label: 'Open backlog', cell: metric((m) => formatCount(m.open_backlog)) },
        { key: 'sla', label: 'SLA compliance rate', cell: metric((m) => value(formatPercent(m.sla_compliance_rate))) },
        { key: 'budget', label: 'Budget_Allocation', cell: metric((m) => value(formatRand(m.budget_allocation))) },
        { key: 'spend', label: 'Spend', cell: metric((m) => value(formatRand(m.spend))) },
        { key: 'spend-share', label: 'Spend % of budget', cell: metric((m) => value(formatPercent(m.spend_percent_of_budget))) },
        { key: 'cost', label: 'Average cost per repair', cell: metric((m) => value(formatRand(m.cost_per_repair))) },
        {
          key: 'density',
          label: 'Open backlog per 100 km (map band)',
          cell: metric((m) =>
            m.backlog_band === 'no data' ? (
              <NoData />
            ) : (
              `${formatOneDecimal(m.backlog_per_100km) ?? ''} (band ${String(m.backlog_band)})`
            ),
          ),
        },
      ];
    case 'status':
      return DISPLAYED_STATUSES.map((status) => ({
        key: status,
        label: statusLabel(status),
        cell: metric((m) => formatCount(m.status_counts[status] ?? 0)),
      }));
    case 'severity':
      return SEVERITY_MIX_KEYS.map((key) => ({
        key,
        label: severityLabel(key),
        cell: metric((m) => formatCount(m.severity_mix[key] ?? 0)),
      }));
    case 'targets':
      return targetKeys.map((key) => ({
        key: targetKey(key),
        label: targetLabel(key),
        cell: (unit) => targetCell(unit.targets.find((t) => targetKey(t) === targetKey(key))),
      }));
  }
}

interface ChildrenTablesProps {
  view: CampaignMetricsView;
  metricSet: MetricSet;
  onDrillDown: (unit: UnitView) => void;
  disabled: boolean;
}

function UnitRow({
  unit,
  columns,
  nestedUnder,
  onDrillDown,
  disabled,
}: {
  unit: UnitView;
  columns: Column[];
  nestedUnder?: string;
  onDrillDown: (unit: UnitView) => void;
  disabled: boolean;
}) {
  return (
    <tr className={nestedUnder === undefined ? undefined : 'is-nested'}>
      <th scope="row">
        <span className="unit-name">
          {nestedUnder === undefined ? null : <span className="visually-hidden">In {nestedUnder}: </span>}
          {unit.name}
        </span>
        <span className="unit-level">{unitLevelLabel(unit)}</span>
        {canDrillDown(unit) ? (
          <button
            type="button"
            className="link-button"
            disabled={disabled}
            onClick={() => {
              onDrillDown(unit);
            }}
          >
            Open<span className="visually-hidden"> {unit.name}</span>
          </button>
        ) : null}
      </th>
      {unit.metrics === null ? (
        <td colSpan={columns.length} className="access-limited">
          Access limited to your Authority&apos;s jurisdiction
        </td>
      ) : (
        columns.map((column) => <td key={column.key}>{column.cell(unit)}</td>)
      )}
    </tr>
  );
}

export function ChildrenTables({ view, metricSet, onDrillDown, disabled }: ChildrenTablesProps) {
  const columns = columnsFor(metricSet, view.unit.targets);
  const groups = view.groups.filter((group) => group.units.length > 0);
  if (metricSet === 'targets' && columns.length === 0) {
    return <p>No targets are set for this Campaign.</p>;
  }
  if (groups.length === 0) {
    return <p>{view.unit.name} has no lower Geographic_Units: Urban and Rural areas are the lowest level.</p>;
  }
  return (
    <>
      {view.unit.level === 'Province' ? (
        <p className="note">
          The Province total is the sum of its Metropolitan and Local municipalities. District totals are the sums of their
          Local municipalities and are not added again.
        </p>
      ) : null}
      {view.unit.municipality_type === 'District' ? (
        <p className="note">The District&apos;s Urban and Rural totals are the sums of its Local municipalities&apos; Urban and Rural areas.</p>
      ) : null}
      {groups.map((group) => (
        <div key={group.name} className="table-scroll">
          <table className="data-table">
            <caption>
              {groupLabel(group.name)} of {view.unit.name}
            </caption>
            <thead>
              <tr>
                <th scope="col">Geographic_Unit</th>
                {columns.map((column) => (
                  <th key={column.key} scope="col">
                    {column.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {group.units.flatMap((unit) => [
                <UnitRow key={unit.key} unit={unit} columns={columns} onDrillDown={onDrillDown} disabled={disabled} />,
                ...unit.children.map((child) => (
                  <UnitRow
                    key={child.key}
                    unit={child}
                    columns={columns}
                    nestedUnder={unit.name}
                    onDrillDown={onDrillDown}
                    disabled={disabled}
                  />
                )),
              ])}
            </tbody>
          </table>
        </div>
      ))}
    </>
  );
}
