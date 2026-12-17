import 'server-only';
import { ApiError, GeoImportResultSchema, HttpErrorSchema, ResponseValidationError, type GeoImportResult } from '@roadfix/api-client';
import type { PortalConfig } from './config';
import type { Failure } from './failures';
import { describeActionFailure, describeReadFailure } from './operations-failures';

// GeoJSON exchange with the geo-io service (Requirement 7). Files are streamed through the
// portal: the browser sends the upload to the portal origin, which adds the access token.

export type GeoOutcome<T> = { ok: true; value: T } | { ok: false; failure: Failure };

async function errorOf(response: Response): Promise<ApiError> {
  const body: unknown = await response.json().catch(() => null);
  const parsed = HttpErrorSchema.safeParse(body);
  return new ApiError(response.status, parsed.success ? parsed.data.detail : body);
}

/** `POST /geo/import` with the uploaded file as the body; the counts added, changed and unchanged (7.9). */
export async function importGeoJson(
  config: PortalConfig,
  accessToken: string,
  body: ReadableStream<Uint8Array>,
  contentLength: string | null,
): Promise<GeoOutcome<GeoImportResult>> {
  try {
    const init: RequestInit & { duplex: 'half' } = {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${accessToken}`,
        'Content-Type': 'application/geo+json',
        ...(contentLength === null ? {} : { 'Content-Length': contentLength }),
      },
      body,
      duplex: 'half',
      cache: 'no-store',
    };
    const response = await fetch(`${config.operations.geoIo}/geo/import`, init);
    if (!response.ok) {
      throw await errorOf(response);
    }
    const parsed = GeoImportResultSchema.safeParse(await response.json());
    if (!parsed.success) {
      throw new ResponseValidationError('POST /geo/import', parsed.error.issues);
    }
    return { ok: true, value: parsed.data };
  } catch (error) {
    return { ok: false, failure: describeActionFailure(error, 'The GeoJSON import') };
  }
}

/** `GET /geo/export`: the GeoJSON file of the nation, a Geographic_Unit or an Authority (7.6). */
export async function exportGeoJson(
  config: PortalConfig,
  accessToken: string,
  query: URLSearchParams,
): Promise<GeoOutcome<{ body: ReadableStream<Uint8Array> | null; filename: string }>> {
  try {
    const response = await fetch(`${config.operations.geoIo}/geo/export?${query.toString()}`, {
      headers: { Authorization: `Bearer ${accessToken}`, Accept: 'application/geo+json' },
      cache: 'no-store',
    });
    if (!response.ok) {
      throw await errorOf(response);
    }
    const filename = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') ?? '')?.[1] ?? 'export.geojson';
    return { ok: true, value: { body: response.body, filename } };
  } catch (error) {
    return { ok: false, failure: describeReadFailure(error, 'the GeoJSON export') };
  }
}
