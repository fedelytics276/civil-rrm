'use client';
// Authority_Dashboard (Requirement 15): Authority and financial-year selectors, backlog, repair
// times, SLA compliance, budget and Spend, Contractor performance, Campaign targets and rank, the
// SLA breach list (8.6) and inspection-overdue flags (11.6).
//
// Every selection is loaded through the portal route handler. If a load fails (including the
// service denying an Authority outside the user's access, 15.5), the previously displayed dashboard
// stays on screen with a retry for the failed selection.
import { AuthorityDashboardViewSchema, type AuthorityDashboardView, type AuthorityOption } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { useCallback, useEffect, useRef, useState } from 'react';

import {
  AUTHORITY_TYPE_LABELS,
  authoritySearchParams,
  financialYearChoices,
  financialYearLabel,
  type AuthoritySelection,
} from '../../../../lib/authority-dashboard';
import { requestView, type Outcome } from '../../../../lib/browser-requests';
import type { Failure } from '../../../../lib/failures';
import { formatSast } from '../../../../lib/format';
import { AuthorityDashboardSections } from './authority-sections';

/** A loaded selection always names its Authority. */
export interface Selection extends AuthoritySelection {
  authorityId: string;
}

export interface AuthorityDashboardProps {
  authorities: readonly AuthorityOption[];
  initial: { selection: Selection; view: AuthorityDashboardView | null; failure: Failure | null };
}

function requestDashboard(selection: Selection, signal: AbortSignal): Promise<Outcome<AuthorityDashboardView>> {
  const query = authoritySearchParams({ authorityId: null, financialYear: selection.financialYear }).toString();
  return requestView(
    `/authority/data/${encodeURIComponent(selection.authorityId)}${query ? `?${query}` : ''}`,
    AuthorityDashboardViewSchema,
    signal,
    "This Authority's dashboard could not be read.",
  );
}

export function AuthorityDashboard({ authorities, initial }: AuthorityDashboardProps) {
  const [shown, setShown] = useState<{ selection: Selection; view: AuthorityDashboardView } | null>(
    initial.view === null ? null : { selection: initial.selection, view: initial.view },
  );
  const [failed, setFailed] = useState<{ selection: Selection; failure: Failure } | null>(
    initial.failure === null ? null : { selection: initial.selection, failure: initial.failure },
  );
  const [loading, setLoading] = useState<Selection | null>(null);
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
    const outcome = await requestDashboard(selection, controller.signal);
    if (controller.signal.aborted || 'aborted' in outcome) {
      return;
    }
    inFlight.current = null;
    setLoading(null);
    if (outcome.ok) {
      setShown({ selection, view: outcome.value });
      setFailed(null);
      const query = authoritySearchParams(selection).toString();
      window.history.replaceState(window.history.state, '', `${window.location.pathname}${query ? `?${query}` : ''}`);
    } else {
      setFailed({ selection, failure: outcome.failure });
    }
  }, []);

  const view = shown?.view ?? null;
  const current = shown?.selection ?? failed?.selection ?? initial.selection;
  const selectedAuthority = loading?.authorityId ?? current.authorityId;
  const busy = loading !== null;
  const currentYear = view?.current_financial_year ?? null;
  const shownYear = view?.financial_year.start_year ?? null;

  return (
    <div className="authority-dashboard" aria-busy={busy}>
      <header className="dashboard-header">
        <h1>Authority dashboard</h1>
        {authorities.length > 1 ? (
          <label className="campaign-select">
            Authority
            <select
              value={selectedAuthority}
              disabled={busy}
              onChange={(event) => {
                // Another Authority opens on its own current financial year.
                void load({ authorityId: event.target.value, financialYear: null });
              }}
            >
              {authorities.map((authority) => (
                <option key={authority.authority_id} value={authority.authority_id}>
                  {authority.name} ({AUTHORITY_TYPE_LABELS[authority.authority_type]})
                </option>
              ))}
            </select>
          </label>
        ) : null}
        {currentYear === null || shownYear === null ? null : (
          <label className="campaign-select">
            Financial year
            <select
              value={loading === null ? shownYear : (loading.financialYear ?? currentYear)}
              disabled={busy}
              onChange={(event) => {
                const year = Number(event.target.value);
                void load({ authorityId: current.authorityId, financialYear: year === currentYear ? null : year });
              }}
            >
              {financialYearChoices(currentYear, shownYear).map((year) => (
                <option key={year} value={year}>
                  {financialYearLabel(year)}
                  {year === currentYear ? ' (current)' : ''}
                </option>
              ))}
            </select>
          </label>
        )}
        {view === null ? null : (
          <p className="dashboard-header__status">
            {view.authority_name}, {AUTHORITY_TYPE_LABELS[view.authority_type]}. Financial year {view.financial_year.label} (
            {view.financial_year.starts_on} to {view.financial_year.ends_on}). Last updated{' '}
            <time dateTime={view.last_updated}>{formatSast(view.last_updated)}</time>.
          </p>
        )}
      </header>

      <p className="visually-hidden" role="status" aria-live="polite">
        {busy ? 'Loading the Authority dashboard…' : ''}
      </p>
      {busy ? (
        <p className="loading" aria-hidden="true">
          Loading the Authority dashboard…
        </p>
      ) : null}

      {failed === null ? null : (
        <Alert
          tone="error"
          title={failed.failure.message}
          action={
            failed.failure.status === 401 ? (
              <a href={`/sign-in?returnTo=${encodeURIComponent(`/authority?${authoritySearchParams(failed.selection).toString()}`)}`}>
                Sign in again
              </a>
            ) : failed.failure.status === 403 || failed.failure.status === 404 ? (
              // Retrying cannot help: the service denied the Authority (15.5) or does not know it.
              <a href="/authority">Open your default Authority dashboard</a>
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
          {view === null ? null : (
            <p>
              The dashboard of {view.authority_name} for {view.financial_year.label} is still shown.
            </p>
          )}
        </Alert>
      )}

      {view === null ? null : <AuthorityDashboardSections view={view} />}
    </div>
  );
}
