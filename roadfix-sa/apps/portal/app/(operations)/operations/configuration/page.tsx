import type { Metadata } from 'next';
import Link from 'next/link';
import { AuthorityConfigSchema, RoutingStatusListSchema, validated } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { ActionForm } from '../../../../components/action-form';
import { LoadFailure, OperationsHeader, TextField } from '../../../../components/operations';
import { commonClient } from '../../../../lib/api';
import { loadConfig } from '../../../../lib/config';
import { formatSast } from '../../../../lib/format';
import { load, loadAuthorities, param } from '../../../../lib/operations-data';
import { CONFIG_FIELDS, RISK_FACTOR_LABELS, RISK_FACTORS } from '../../../../lib/operations-forms';
import { requireOperationsPage } from '../../../../lib/server-session';
import { saveConfiguration } from '../_actions/administration';

export const metadata: Metadata = { title: 'Authority configuration' };

function shown(value: number | null | undefined): string {
  return value === null || value === undefined ? '' : String(value);
}

/**
 * Platform_Administrator configuration per Authority without a deployment (18.1): SLAs, merge
 * distance, inspection sample rate, Warranty_Period and Risk_Score weights. A blank value takes
 * the Platform default (18.6); routing stays blocked while the acknowledgement or Low repair SLA
 * is missing (18.7).
 */
export default async function ConfigurationPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const { session } = await requireOperationsPage('configuration');
  const config = loadConfig();
  const client = commonClient(config, session.accessToken);
  const [authorities, blocked] = await Promise.all([
    loadAuthorities(config, session),
    load('the routing-blocked Authorities', () =>
      validated(client.GET('/config/routing-blocked'), RoutingStatusListSchema, 'GET /config/routing-blocked'),
    ),
  ]);
  const requested = param((await searchParams).authority);
  const authorityId = requested ?? (authorities.ok ? authorities.value[0]?.authority_id : undefined);
  const stored =
    authorityId === undefined
      ? undefined
      : await load('the Authority configuration', () =>
          validated(
            client.GET('/authorities/{authority_id}/config', { params: { path: { authority_id: authorityId } } }),
            AuthorityConfigSchema,
            'GET /authorities/{authority_id}/config',
          ),
        );
  const href = (authority: string) => `/operations/configuration?authority=${encodeURIComponent(authority)}`;

  return (
    <>
      <OperationsHeader title="Authority configuration" />
      <section className="dashboard-section" aria-labelledby="blocked">
        <h2 id="blocked">Authorities with routing blocked</h2>
        {!blocked.ok ? (
          <LoadFailure failure={blocked.failure} retryHref="/operations/configuration" />
        ) : blocked.value.length === 0 ? (
          <p className="note">Every Authority has its acknowledgement SLA and Low repair SLA.</p>
        ) : (
          <ul>
            {blocked.value.map((status) => (
              <li key={status.authority_id}>
                <Link href={href(status.authority_id)}>{status.authority_id}</Link>: missing {status.missing.map((m) => `${m.label} (${m.allowed_range})`).join(', ')}
              </li>
            ))}
          </ul>
        )}
      </section>

      {authorities.ok ? (
        <form method="get" action="/operations/configuration" className="campaign-select">
          <label htmlFor="config-authority">Authority</label>
          <select id="config-authority" name="authority" defaultValue={authorityId ?? ''}>
            {authorities.value.map((authority) => (
              <option key={authority.authority_id} value={authority.authority_id}>
                {authority.name} ({authority.authority_id})
              </option>
            ))}
          </select>
          <button type="submit">Show</button>
        </form>
      ) : (
        <LoadFailure failure={authorities.failure} retryHref="/operations/configuration" />
      )}

      {stored === undefined ? null : !stored.ok ? (
        <LoadFailure failure={stored.failure} retryHref={authorityId === undefined ? '/operations/configuration' : href(authorityId)} />
      ) : (
        <section className="dashboard-section form-panel" aria-labelledby="values">
          <h2 id="values">Configuration of {stored.value.authority_id}</h2>
          <p className="note">
            Version {stored.value.version}
            {stored.value.updated_at === null ? ', never saved' : `, saved ${formatSast(stored.value.updated_at)} by ${stored.value.updated_by ?? 'unknown'}`}.
            Leave a value blank for the Platform default; open Incidents and Work_Orders keep the values in force when they
            were created.
          </p>
          {stored.value.routing.blocked ? (
            <Alert tone="error" title="Routing to this Authority is blocked">
              Set the {stored.value.routing.missing.map((m) => m.label).join(' and ')}; until then its Incidents go to the War_Room
              triage queue.
            </Alert>
          ) : null}
          <ActionForm action={saveConfiguration} submitLabel="Save configuration" label="Save the Authority configuration" key={`${stored.value.authority_id}-${String(stored.value.version)}`}>
            <input type="hidden" name="authority_id" value={stored.value.authority_id} />
            <div className="form-grid">
              {CONFIG_FIELDS.map((field) => (
                <TextField
                  key={field.name}
                  name={field.name}
                  label={field.label}
                  type="number"
                  min={field.min}
                  max={field.max}
                  step={field.name === 'inspection_sample_rate_pct' ? 'any' : 1}
                  defaultValue={shown(stored.value.configured[field.name])}
                  hint={`${String(field.min)} to ${String(field.max)}. In force: ${shown(stored.value.effective[field.name]) || 'not set'}${stored.value.effective.defaulted.includes(field.name) ? ' (default)' : ''}.`}
                />
              ))}
            </div>
            <fieldset className="metric-set">
              <legend>Risk_Score factor weights (0 to 100, at least one above 0)</legend>
              <div className="form-grid">
                {RISK_FACTORS.map((factor) => (
                  <TextField
                    key={factor}
                    name={`risk_weight_${factor}`}
                    label={RISK_FACTOR_LABELS[factor]}
                    type="number"
                    min={0}
                    max={100}
                    step={1}
                    defaultValue={shown(stored.value.configured.risk_weights?.[factor])}
                    hint={`In force: ${shown(stored.value.effective.risk_weights[factor]) || '0'}.`}
                  />
                ))}
              </div>
            </fieldset>
          </ActionForm>
        </section>
      )}
    </>
  );
}
