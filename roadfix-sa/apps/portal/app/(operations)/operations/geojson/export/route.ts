// GET /operations/geojson/export?kind=&geographic_unit_id=&authority_id=: the Road_Segments or
// Geographic_Unit boundaries of the nation, a Geographic_Unit or an Authority as GeoJSON (7.6),
// streamed from the geo-io service.
import { loadConfig } from '../../../../../lib/config';
import { exportGeoJson } from '../../../../../lib/geo-exchange';
import { formValues, GeoExportQuerySchema, issueMessages } from '../../../../../lib/operations-forms';
import { operationsSession } from '../../../../../lib/server-session';

export const dynamic = 'force-dynamic';

const NO_STORE = { 'Cache-Control': 'no-store' };

export async function GET(request: Request): Promise<Response> {
  const gate = await operationsSession('geojson');
  if (!('session' in gate)) {
    return Response.json({ status: gate.status, message: gate.message, fieldErrors: [] }, { status: gate.status, headers: NO_STORE });
  }
  const search = new URL(request.url).searchParams;
  const form = new FormData();
  for (const [name, value] of search) {
    form.append(name, value);
  }
  const parsed = GeoExportQuerySchema.safeParse(formValues(form));
  if (!parsed.success) {
    return Response.json(
      { status: 422, message: 'The export was not requested. Correct the values below.', fieldErrors: issueMessages(parsed.error) },
      { status: 422, headers: NO_STORE },
    );
  }
  const query = new URLSearchParams({ kind: parsed.data.kind });
  if (parsed.data.geographic_unit_id !== null) {
    query.set('geographic_unit_id', parsed.data.geographic_unit_id);
  }
  if (parsed.data.authority_id !== null) {
    query.set('authority_id', parsed.data.authority_id);
  }
  const outcome = await exportGeoJson(loadConfig(), gate.session.accessToken, query);
  if (!outcome.ok) {
    const { status, message, fieldErrors } = outcome.failure;
    return Response.json({ status, message, fieldErrors }, { status, headers: NO_STORE });
  }
  return new Response(outcome.value.body, {
    headers: {
      'Content-Type': 'application/geo+json',
      'Content-Disposition': `attachment; filename="${outcome.value.filename.replace(/[^\w.-]/g, '_')}"`,
      ...NO_STORE,
    },
  });
}
