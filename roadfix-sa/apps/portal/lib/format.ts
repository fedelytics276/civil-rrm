// Display formatting shared by the portal dashboards: counts, Rand, percentages, SAST times and
// Campaign target values. "no data" and "no target" values pass through or format as `null`,
// which the pages render with the shared indicator. Pure functions only.
import { NO_DATA_VALUE, NO_TARGET_VALUE, type CampaignTargetMeasure, type TargetResult } from '@roadfix/api-client';

const LOCALE = 'en-ZA';
const SAST = 'Africa/Johannesburg';

const counts = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const rands = new Intl.NumberFormat(LOCALE, { style: 'currency', currency: 'ZAR', minimumFractionDigits: 2 });
const oneDecimal = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const timestamps = new Intl.DateTimeFormat(LOCALE, { timeZone: SAST, dateStyle: 'medium', timeStyle: 'short' });
const dates = new Intl.DateTimeFormat(LOCALE, { timeZone: SAST, dateStyle: 'medium' });

/** `null` stands for a "no data" value, rendered with the shared indicator. */
export type Formatted = string | null;

export function formatCount(value: number): string {
  return counts.format(value);
}

/** A count the service may send as "no data" (no qualifying Incidents or Work_Orders, 15.6). */
export function formatCountOrNoData(value: number | typeof NO_DATA_VALUE): Formatted {
  return value === NO_DATA_VALUE ? null : counts.format(value);
}

/** A decimal number of hours to one decimal place, for example "30.0 h". */
export function formatHours(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : `${oneDecimal.format(Number(value))} h`;
}

/** An ISO date as a SAST calendar date, for example "1 Jul 2025". */
export function formatDate(isoDate: string): string {
  return dates.format(new Date(`${isoDate}T00:00:00+02:00`));
}

export function formatRand(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : rands.format(Number(value));
}

export function formatPercent(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : `${oneDecimal.format(Number(value))}%`;
}

export function formatOneDecimal(value: string): Formatted {
  return value === NO_DATA_VALUE ? null : oneDecimal.format(Number(value));
}

/** An ISO timestamp as SAST date and time, for example "1 Jun 2025, 10:15 SAST". */
export function formatSast(iso: string): string {
  return `${timestamps.format(new Date(iso))} SAST`;
}

export function targetLabel(target: Pick<TargetResult, 'measure' | 'severity'>): string {
  const names: Record<CampaignTargetMeasure, string> = {
    'incidents repaired': 'Incidents repaired',
    'median repair time': 'Median repair time (hours)',
    'SLA compliance rate': 'SLA compliance rate',
  };
  return target.severity === null ? names[target.measure] : `${names[target.measure]}, ${target.severity}`;
}

function signed(text: string, value: number): string {
  return value > 0 ? `+${text}` : text;
}

/** A target, actual or variance value in the unit of its measure; "no target" and "no data" pass through. */
export function formatTargetValue(measure: CampaignTargetMeasure, value: string, variance = false): string {
  if (value === NO_TARGET_VALUE || value === NO_DATA_VALUE) {
    return value;
  }
  const number = Number(value);
  let text: string;
  switch (measure) {
    case 'incidents repaired':
      text = counts.format(number);
      break;
    case 'median repair time':
      text = `${oneDecimal.format(number)} h`;
      break;
    case 'SLA compliance rate':
      text = variance ? `${oneDecimal.format(number)} pp` : `${oneDecimal.format(number)}%`;
      break;
  }
  return variance ? signed(text, number) : text;
}

/** Variance as a percentage of the target; "no target" and "no data" pass through. */
export function formatVariancePercent(value: string): string {
  if (value === NO_TARGET_VALUE || value === NO_DATA_VALUE) {
    return value;
  }
  const number = Number(value);
  return signed(`${oneDecimal.format(number)}%`, number);
}
