// POST /operations/geojson/import: the Platform_Administrator's GeoJSON file (Requirements 7.1-7.5,
// 7.9), streamed to the geo-io service with the user's access token. Answers `{ result }` with the
// counts added, changed and unchanged, or a Failure listing the failing features.
import { loadConfig } from '../../../../../lib/config';
import { importGeoJson } from '../../../../../lib/geo-exchange';
import { MAX_GEOJSON_BYTES } from '../../../../../lib/operations-forms';
import { operationsSession } from '../../../../../lib/server-session';

export const dynamic = 'force-dynamic';

const NO_STORE = { 'Cache-Control': 'no-store' };

function failure(status: number, message: string, fieldErrors: string[] = []): Response {
  return Response.json({ status, message, fieldErrors }, { status, headers: NO_STORE });
}

export async function POST(request: Request): Promise<Response> {
  const gate = await operationsSession('geojson');
  if (!('session' in gate)) {
    return failure(gate.status, gate.message);
  }
  const length = request.headers.get('Content-Length');
  if (length !== null && Number(length) > MAX_GEOJSON_BYTES) {
    return failure(413, 'The GeoJSON import was refused: the file is larger than 200 MB.');
  }
  if (request.body === null || length === '0') {
    return failure(422, 'The GeoJSON import was refused: choose a GeoJSON file.');
  }
  const outcome = await importGeoJson(loadConfig(), gate.session.accessToken, request.body, length);
  if (!outcome.ok) {
    return failure(outcome.failure.status, outcome.failure.message, outcome.failure.fieldErrors);
  }
  return Response.json({ result: outcome.value }, { headers: NO_STORE });
}
