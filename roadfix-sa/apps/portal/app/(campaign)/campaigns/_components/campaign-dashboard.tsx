'use client';
// Campaign_Dashboard (Requirement 3): Campaign selector, national view and drill-down
// National → Province → Metro/District (Locals under Districts) → Urban/Rural, with breadcrumb,
// metrics, map, filters, jurisdiction message, CSV export and last-updated time.
//
// Every selection is loaded through the portal route handler. If a load fails, the previously
// displayed unit and its metrics stay on screen with a retry for the failed selection (3.17).
import type { CampaignMetricsView, UnitView } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { useCallback, useEffect, useRef, useState } from 'react';

import {
  EMPTY_FILTERS,
  formatSast,
  selectionSearchParams,
  type CampaignOption,
  type DashboardFilters,
} from '../../../../lib/campaign-dashboard';
import type { MapConfig } from '../../../../lib/config';
import type { Failure } from '../../../../lib/failures';
import { ChildrenTables, METRIC_SETS, type MetricSet } from './children-tables';
import { FiltersForm } from './filters-form';
import { MetricsMap } from './metrics-map';
import { downloadExport, requestMetrics } from './requests';
import { UnitSummary } from './unit-summary';

/** One drill-down request: the Campaign, the unit (`null`: national) and the filters. */
export interface Selection {
  campaignId: string;
  unit: string | null;
  filters: DashboardFilters;
}

export interface CampaignDashboardProps {
  campaigns: readonly CampaignOption[];
  /** The server-rendered first selection and its outcome. */
  initial: { selection: Selection; view: CampaignMetricsView | null; failure: Failure | null };
  map: MapConfig;
}

const STATUS_LABEL = { scheduled: 'Scheduled', active: 'Active', closed: 'Closed' } as const;

export function CampaignDashboard({ campaigns, initial, map }: CampaignDashboardProps) {
  const [shown, setShown] = useState<{ selection: Selection; view: CampaignMetricsView } | null>(
    initial.view === null ? null : { selection: initial.selection, view: initial.view },
  );
  const [failed, setFailed] = useState<{ selection: Selection; failure: Failure } | null>(
    initial.failure === null ? null : { selection: initial.selection, failure: initial.failure },
  );
  const [loading, setLoading] = useState<Selection | null>(null);
  const [metricSet, setMetricSet] = useState<MetricSet>('summary');
  const [exporting, setExporting] = useState(false);
  const [exportFailure, setExportFailure] = useState<Failure | null>(null);
  const inFlight = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      inFlight.current?.abort();
    },
    [],
  );

  const load = useCallback(async (selection: Selection) => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    setLoading(selection);
    setExportFailure(null);
    const outcome = await requestMetrics(selection.campaignId, selection.unit, selection.filters, controller.signal);
    if (controller.signal.aborted || 'aborted' in outcome) {
      return;
    }
    inFlight.current = null;
    setLoading(null);
    if (outcome.ok) {
      setShown({ selection, view: outcome.value });
      setFailed(null);
      // Keep the address in step with the view so the drill-down can be reloaded or shared.
      const query = selectionSearchParams(selection).toString();
      window.history.replaceState(window.history.state, '', `${window.location.pathname}${query ? `?${query}` : ''}`);
    } else {
      setFailed({ selection, failure: outcome.failure });
    }
  }, []);

  const view = shown?.view ?? null;
  const current = shown?.selection ?? failed?.selection ?? initial.selection;
  const selectedCampaignId = loading?.campaignId ?? current.campaignId;
  const campaign = campaigns.find((c) => c.campaign_id === current.campaignId);
  const busy = loading !== null;

  const drillTo = (unit: string | null) => {
    void load({ ...current, unit });
  };
  const onDrillDown = (unit: UnitView) => {
    drillTo(unit.geographic_unit_id);
  };

  return (
    <div className="campaign-dashboard" aria-busy={busy}>
      <header className="dashboard-header">
        <h1>Campaign dashboard</h1>
        <label className="campaign-select">
          Campaign
          <select
            value={selectedCampaignId}
            disabled={busy}
            onChange={(event) => {
              void load({ campaignId: event.target.value, unit: null, filters: current.filters });
            }}
          >
            {campaigns.map((c) => (
              <option key={c.campaign_id} value={c.campaign_id}>
                {c.name} ({STATUS_LABEL[c.status]}, {c.start_date} to {c.end_date})
              </option>
            ))}
          </select>
        </label>
        {view === null ? null : (
          <p className="dashboard-header__status">
            <span className={`badge badge--${view.campaign_status}`}>{STATUS_LABEL[view.campaign_status]}</span>{' '}
            {view.campaign_name}. Campaign_Metrics last updated{' '}
            <time dateTime={view.last_updated}>{formatSast(view.last_updated)}</time>.
          </p>
        )}
      </header>

      <p className="visually-hidden" role="status" aria-live="polite">
        {busy ? 'Loading Campaign_Metrics…' : ''}
      </p>
      {busy ? (
        <p className="loading" aria-hidden="true">
          Loading Campaign_Metrics…
        </p>
      ) : null}

      {failed === null ? null : (
        <Alert
          tone="error"
          title={failed.failure.message}
          action={
            failed.failure.status === 401 ? (
              <a href={`/sign-in?returnTo=${encodeURIComponent(`/campaigns?${selectionSearchParams(failed.selection).toString()}`)}`}>
                Sign in again
              </a>
            ) : (
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  void load(failed.selection);
                }}
              >
                Retry
              </button>
            )
          }
        >
          {failed.failure.fieldErrors.length > 0 ? (
            <ul>
              {failed.failure.fieldErrors.map((error) => (
                <li key={error}>{error}</li>
              ))}
            </ul>
          ) : null}
          {view === null ? null : <p>The previous selection, {view.unit.name}, is still shown.</p>}
        </Alert>
      )}

      {view === null ? null : (
        <>
          <nav aria-label="Breadcrumb" className="breadcrumb">
            <ol>
              {view.path.map((ancestor) => (
                <li key={ancestor.key}>
                  <button
                    type="button"
                    className="link-button"
                    disabled={busy}
                    onClick={() => {
                      drillTo(ancestor.level === 'National' ? null : ancestor.geographic_unit_id);
                    }}
                  >
                    {ancestor.name}
                  </button>
                </li>
              ))}
              <li aria-current="page">{view.unit.name}</li>
            </ol>
          </nav>

          {view.access_message === null ? null : <Alert title="Access limited to your jurisdiction">{view.access_message}</Alert>}

          <FiltersForm
            key={JSON.stringify(shown?.selection.filters ?? EMPTY_FILTERS)}
            filters={shown?.selection.filters ?? EMPTY_FILTERS}
            participants={campaign?.participants ?? []}
            disabled={busy}
            onApply={(filters) => {
              void load({ ...current, filters });
            }}
          />
          <p className="applied-filters">
            Applied filters: <strong>{view.filters_applied}</strong>
          </p>

          <div className="dashboard-actions">
            <button
              type="button"
              disabled={busy || exporting || shown === null}
              onClick={() => {
                if (shown === null) {
                  return;
                }
                setExporting(true);
                const { campaignId, unit, filters } = shown.selection;
                void downloadExport(campaignId, unit, filters).then((failure) => {
                  setExporting(false);
                  setExportFailure(failure);
                });
              }}
            >
              {exporting ? 'Exporting…' : 'Export CSV'}
            </button>
          </div>
          {exportFailure === null ? null : <Alert tone="error" title={exportFailure.message} />}

          <UnitSummary unit={view.unit} unlocated={view.unlocated} />

          <MetricsMap view={view} map={map} onDrillDown={onDrillDown} />

          <section aria-labelledby="children-heading" className="dashboard-section">
            <h2 id="children-heading">Drill down from {view.unit.name}</h2>
            <fieldset className="metric-set">
              <legend>Show</legend>
              {METRIC_SETS.map((set) => (
                <label key={set.id} className="check">
                  <input
                    type="radio"
                    name="metric-set"
                    value={set.id}
                    checked={metricSet === set.id}
                    onChange={() => {
                      setMetricSet(set.id);
                    }}
                  />
                  {set.label}
                </label>
              ))}
            </fieldset>
            <ChildrenTables view={view} metricSet={metricSet} onDrillDown={onDrillDown} disabled={busy} />
          </section>
        </>
      )}
    </div>
  );
}
