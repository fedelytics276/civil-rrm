// Shared presentational components. They hold no state, so they render in server components too.
import type { ReactNode } from 'react';

/** Text shown wherever a ratio's divisor is zero or a metric has no qualifying records. */
export const NO_DATA = 'no data';

/** The "no data" indicator used on every dashboard instead of a zero or a blank. */
export function NoData({ label = NO_DATA }: { label?: string }) {
  return <span className="roadfix-no-data">{label}</span>;
}

export interface MetricCardProps {
  label: string;
  /** The formatted value, or `null` to show the "no data" indicator. */
  value: string | null;
  /** Optional supporting line, for example the target or the variance. */
  detail?: ReactNode;
}

export function MetricCard({ label, value, detail }: MetricCardProps) {
  return (
    <section className="roadfix-metric-card" aria-label={label}>
      <h3 className="roadfix-metric-card__label">{label}</h3>
      <p className="roadfix-metric-card__value">{value ?? <NoData />}</p>
      {detail === undefined ? null : <p className="roadfix-metric-card__detail">{detail}</p>}
    </section>
  );
}

export interface AlertProps {
  tone?: 'error' | 'info';
  title: string;
  children?: ReactNode;
  /** Shown as a button when given, for example "Retry" after a failed metrics request. */
  action?: ReactNode;
}

/** A message announced to screen readers: `role="alert"` for errors, `role="status"` otherwise. */
export function Alert({ tone = 'info', title, children, action }: AlertProps) {
  return (
    <div className={`roadfix-alert roadfix-alert--${tone}`} role={tone === 'error' ? 'alert' : 'status'}>
      <p className="roadfix-alert__title">{title}</p>
      {children === undefined ? null : <div className="roadfix-alert__body">{children}</div>}
      {action === undefined ? null : <div className="roadfix-alert__action">{action}</div>}
    </div>
  );
}
