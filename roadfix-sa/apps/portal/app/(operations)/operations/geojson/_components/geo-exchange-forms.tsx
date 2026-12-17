'use client';
// GeoJSON import and export for the Platform_Administrator (Requirement 7). Both talk only to the
// portal's route handlers, which add the access token on the server.
import { GeoImportResultSchema, type AuthorityOption, type GeoImportResult } from '@roadfix/api-client';
import { Alert } from '@roadfix/ui';
import { useState, type SubmitEvent } from 'react';
import { downloadFile, failureOf, isJson, SESSION_ENDED, unreachable } from '../../../../../lib/browser-requests';
import type { Failure } from '../../../../../lib/failures';
import { formatCount, formatSast } from '../../../../../lib/format';
import { formValues, GeoExportQuerySchema, issueMessages, MAX_GEOJSON_BYTES } from '../../../../../lib/operations-forms';

function FailureAlert({ failure }: { failure: Failure }) {
  return (
    <Alert tone="error" title={failure.message}>
      {failure.fieldErrors.length > 0 ? (
        <ul className="form-errors">
          {failure.fieldErrors.map((error, index) => (
            <li key={`${String(index)}-${error}`}>{error}</li>
          ))}
        </ul>
      ) : undefined}
    </Alert>
  );
}

function Counts({ label, counts }: { label: string; counts: GeoImportResult['road_segments'] }) {
  return (
    <tr>
      <th scope="row">{label}</th>
      <td>{formatCount(counts.added)}</td>
      <td>{formatCount(counts.changed)}</td>
      <td>{formatCount(counts.unchanged)}</td>
    </tr>
  );
}

async function upload(file: File): Promise<{ ok: true; result: GeoImportResult } | { ok: false; failure: Failure }> {
  try {
    const response = await fetch('/operations/geojson/import', {
      method: 'POST',
      body: file,
      headers: { 'Content-Type': 'application/geo+json', Accept: 'application/json' },
      cache: 'no-store',
    });
    if (!response.ok || !isJson(response)) {
      return { ok: false, failure: response.ok ? SESSION_ENDED : await failureOf(response) };
    }
    const body: unknown = await response.json();
    const result = GeoImportResultSchema.safeParse(typeof body === 'object' && body !== null && 'result' in body ? body.result : undefined);
    return result.success
      ? { ok: true, result: result.data }
      : { ok: false, failure: { status: 502, message: 'The import was applied, but its result could not be read.', fieldErrors: [] } };
  } catch {
    return { ok: false, failure: unreachable() };
  }
}

export function GeoImportForm() {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<GeoImportResult | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const file = new FormData(event.currentTarget).get('file');
    setResult(null);
    if (!(file instanceof File) || file.size === 0) {
      setFailure({ status: 422, message: 'Choose a GeoJSON file to import.', fieldErrors: [] });
      return;
    }
    if (file.size > MAX_GEOJSON_BYTES) {
      setFailure({ status: 413, message: 'The file is larger than 200 MB, the most the Geo_Parser accepts.', fieldErrors: [] });
      return;
    }
    setFailure(null);
    setBusy(true);
    void upload(file).then((outcome) => {
      setBusy(false);
      if (outcome.ok) {
        setResult(outcome.result);
      } else {
        setFailure(outcome.failure);
      }
    });
  }

  return (
    <form className="action-form" onSubmit={submit} aria-label="Import GeoJSON" aria-busy={busy} noValidate>
      <fieldset className="action-form__fields" disabled={busy}>
        <label className="field">
          <span>GeoJSON file (RFC 7946, WGS84; up to 200 MB and 500,000 features)</span>
          <input name="file" type="file" accept=".geojson,.json,application/geo+json,application/json" required />
        </label>
        <div className="action-form__actions">
          <button type="submit">{busy ? 'Importing…' : 'Import'}</button>
        </div>
      </fieldset>
      {failure === null ? null : <FailureAlert failure={failure} />}
      {result === null ? null : (
        <div role="status">
          <table className="data-table">
            <caption>Import applied {formatSast(result.applied_at)}; no other records changed.</caption>
            <thead>
              <tr>
                <th scope="col">Records</th>
                <th scope="col">Added</th>
                <th scope="col">Changed</th>
                <th scope="col">Unchanged</th>
              </tr>
            </thead>
            <tbody>
              <Counts label="Road_Segments" counts={result.road_segments} />
              <Counts label="Geographic_Unit boundaries" counts={result.boundaries} />
            </tbody>
          </table>
          {result.removed_geographic_unit_ids.length > 0 ? (
            <p className="note">Geographic_Units removed: {result.removed_geographic_unit_ids.join(', ')}</p>
          ) : null}
        </div>
      )}
    </form>
  );
}

export function GeoExportForm({ authorities }: { authorities: readonly AuthorityOption[] }) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);

  function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    const parsed = GeoExportQuerySchema.safeParse(formValues(new FormData(event.currentTarget)));
    if (!parsed.success) {
      setFailure({ status: 422, message: 'Correct the export selection.', fieldErrors: issueMessages(parsed.error) });
      return;
    }
    const query = new URLSearchParams({ kind: parsed.data.kind });
    if (parsed.data.geographic_unit_id !== null) {
      query.set('geographic_unit_id', parsed.data.geographic_unit_id);
    }
    if (parsed.data.authority_id !== null) {
      query.set('authority_id', parsed.data.authority_id);
    }
    setFailure(null);
    setBusy(true);
    void downloadFile(`/operations/geojson/export?${query.toString()}`, 'application/geo+json', `${parsed.data.kind}.geojson`).then((problem) => {
      setBusy(false);
      setFailure(problem);
    });
  }

  return (
    <form className="action-form" onSubmit={submit} aria-label="Export GeoJSON" aria-busy={busy} noValidate>
      <fieldset className="action-form__fields" disabled={busy}>
        <div className="form-grid">
          <label className="field">
            <span>Records</span>
            <select name="kind" defaultValue="road_segments">
              <option value="road_segments">Road_Segments (Road_Ownership_Map)</option>
              <option value="boundaries">Geographic_Unit boundaries</option>
            </select>
          </label>
          <label className="field">
            <span>Geographic_Unit (optional)</span>
            <input name="geographic_unit_id" maxLength={100} />
            <small className="note">Leave both empty for the nation.</small>
          </label>
          <label className="field">
            <span>Authority (optional)</span>
            <select name="authority_id" defaultValue="">
              <option value="">Any Authority</option>
              {authorities.map((authority) => (
                <option key={authority.authority_id} value={authority.authority_id}>
                  {authority.name} ({authority.authority_id})
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="action-form__actions">
          <button type="submit">{busy ? 'Exporting…' : 'Export GeoJSON'}</button>
        </div>
      </fieldset>
      {failure === null ? null : <FailureAlert failure={failure} />}
    </form>
  );
}
