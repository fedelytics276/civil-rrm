import type { Metadata } from 'next';
import Link from 'next/link';
import { ApiError, BudgetAllocationSchema, FinanceSummarySchema, validated } from '@roadfix/api-client';
import { Alert, MetricCard } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { AuthoritySwitch, LoadFailure, OperationsHeader, TextField } from '../../../../components/operations';
import { financeClient } from '../../../../lib/api';
import { financialYearChoices, financialYearLabel, parseFinancialYear } from '../../../../lib/authority-dashboard';
import { loadConfig } from '../../../../lib/config';
import { formatRand, formatSast } from '../../../../lib/format';
import { boundAuthorities, load, param, selectedAuthority } from '../../../../lib/operations-data';
import { requireOperationsPage } from '../../../../lib/server-session';
import { recordBudget } from '../_actions/planning';

export const metadata: Metadata = { title: 'Budgets' };

const SPLIT_ROWS = 5;

/**
 * Roads_Manager Budget_Allocation for a financial year (12.1), optionally split across
 * Geographic_Units of the Authority's jurisdiction (12.2). The Finance_Module rejects amounts out
 * of range, units outside the jurisdiction and splits above the allocation, naming each (12.3).
 */
export default async function BudgetsPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { session } = await requireOperationsPage('budgets');
  const params = await searchParams;
  const authorityId = selectedAuthority(session, 'roads_manager', param(params.authority));
  const title = 'Budgets';
  if (authorityId === undefined) {
    return (
      <>
        <OperationsHeader title={title} />
        <Alert title="No Authority on your account">Your Roads_Manager role names no Authority. Contact your Platform_Administrator.</Alert>
      </>
    );
  }
  const config = loadConfig();
  const client = financeClient(config, session.accessToken);
  const requestedYear = parseFinancialYear(param(params.year) ?? null);
  const summary = await load('the finance summary', () =>
    validated(
      client.GET('/authorities/{authority_id}/finance', {
        params: { path: { authority_id: authorityId }, query: requestedYear === null ? {} : { financial_year: requestedYear } },
      }),
      FinanceSummarySchema,
      'GET /authorities/{authority_id}/finance',
    ),
  );
  const href = (authority: string, year?: number) =>
    `/operations/budgets?authority=${encodeURIComponent(authority)}${year === undefined ? '' : `&year=${String(year)}`}`;
  if (!summary.ok) {
    return (
      <>
        <OperationsHeader title={title} />
        <LoadFailure failure={summary.failure} retryHref={href(authorityId, requestedYear ?? undefined)} />
      </>
    );
  }
  const year = summary.value.financial_year;
  // No Budget_Allocation recorded yet is a 404, shown as an empty form rather than an error.
  const stored = await load('the Budget_Allocation', async () => {
    try {
      return await validated(
        client.GET('/authorities/{authority_id}/budget-allocations/{financial_year}', {
          params: { path: { authority_id: authorityId, financial_year: year.start_year } },
        }),
        BudgetAllocationSchema,
        'GET /authorities/{authority_id}/budget-allocations/{financial_year}',
      );
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        return null;
      }
      throw error;
    }
  });
  // The next financial year (to record a budget ahead) and the five before it, plus the shown one.
  const years = financialYearChoices(new Date().getFullYear() + 1, year.start_year, 6);
  const allocation = stored.ok ? stored.value : null;
  const splits = allocation?.splits ?? [];

  return (
    <>
      <OperationsHeader title={title}>
        <AuthoritySwitch authorities={boundAuthorities(session, 'roads_manager')} selected={authorityId} href={(a) => href(a)} />
        <nav aria-label="Financial year" className="authority-switch">
          <span>Financial year:</span>
          <ul>
            {years.map((choice) => (
              <li key={choice}>
                <Link href={href(authorityId, choice)} {...(choice === year.start_year ? { 'aria-current': 'page' as const } : {})}>
                  {financialYearLabel(choice)}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      </OperationsHeader>
      <section className="dashboard-section" aria-labelledby="summary">
        <h2 id="summary">
          {summary.value.authority_name}, {year.label}
        </h2>
        <div className="metric-grid">
          <MetricCard label="Budget_Allocation" value={summary.value.budget_allocation === null ? null : formatRand(summary.value.budget_allocation)} />
          <MetricCard label="Spend" value={formatRand(summary.value.spend)} />
          <MetricCard label="Spend as % of Budget_Allocation" value={summary.value.percentage_used_display} />
        </div>
        {summary.value.no_budget_recorded ? <Alert title="No budget recorded: Spend exists for this financial year without a Budget_Allocation." /> : null}
      </section>
      {stored.ok ? null : <LoadFailure failure={stored.failure} retryHref={href(authorityId, year.start_year)} />}
      <section className="dashboard-section form-panel" aria-labelledby="record">
        <h2 id="record">Record the Budget_Allocation</h2>
        {allocation === null ? null : (
          <p className="note">
            Last recorded {formatSast(allocation.updated_at)} by {allocation.updated_by}. Unsplit amount:{' '}
            {formatRand(allocation.unsplit_amount)}.
          </p>
        )}
        <ActionForm action={recordBudget} submitLabel="Save Budget_Allocation" label="Record the Budget_Allocation" key={`${authorityId}-${String(year.start_year)}`}>
          <input type="hidden" name="authority_id" value={authorityId} />
          <input type="hidden" name="financial_year" value={year.start_year} />
          <TextField
            name="amount"
            label={`Budget_Allocation for ${year.label} (Rand)`}
            required
            defaultValue={allocation?.amount ?? ''}
            hint="R0.01 to R999,999,999,999.99, at most 2 decimal places."
          />
          <fieldset className="metric-set">
            <legend>Split across Geographic_Units (optional)</legend>
            <p className="note">Each unit must be within the Authority&apos;s jurisdiction; the split may not exceed the allocation.</p>
            <table className="data-table form-table">
              <thead>
                <tr>
                  <th scope="col">Geographic_Unit identifier</th>
                  <th scope="col">Amount (Rand)</th>
                </tr>
              </thead>
              <tbody>
                {Array.from({ length: Math.max(SPLIT_ROWS, splits.length + 1) }, (_, index) => (
                  <tr key={index}>
                    <td>
                      <input
                        name="split_unit[]"
                        aria-label={`Split ${String(index + 1)} Geographic_Unit`}
                        defaultValue={splits[index]?.geographic_unit_id ?? ''}
                        maxLength={100}
                      />
                    </td>
                    <td>
                      <input name="split_amount[]" aria-label={`Split ${String(index + 1)} amount`} defaultValue={splits[index]?.amount ?? ''} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </fieldset>
        </ActionForm>
      </section>
    </>
  );
}
