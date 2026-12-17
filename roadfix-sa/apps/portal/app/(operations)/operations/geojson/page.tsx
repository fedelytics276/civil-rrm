import type { Metadata } from 'next';
import { LoadFailure, OperationsHeader } from '../../../../components/operations';
import { loadConfig } from '../../../../lib/config';
import { loadAuthorities } from '../../../../lib/operations-data';
import { requireOperationsPage } from '../../../../lib/server-session';
import { GeoExportForm, GeoImportForm } from './_components/geo-exchange-forms';

export const metadata: Metadata = { title: 'GeoJSON import and export' };

/**
 * Platform_Administrator GeoJSON exchange: import Road_Segments (Road_Ownership_Map) and
 * Geographic_Unit boundaries, with the counts added, changed and unchanged (7.1-7.5, 7.9), and
 * export them for the nation, a Geographic_Unit or an Authority (7.6).
 */
export default async function GeoJsonPage() {
  const { session } = await requireOperationsPage('geojson');
  const authorities = await loadAuthorities(loadConfig(), session);
  return (
    <>
      <OperationsHeader title="GeoJSON import and export" />
      <section className="dashboard-section form-panel" aria-labelledby="import">
        <h2 id="import">Import</h2>
        <p className="note">
          LineString and MultiLineString features load as Road_Segments with their owning Authority; Polygon and MultiPolygon
          features load as Geographic_Unit boundaries with their parent. A file with any failing feature is rejected whole and
          nothing changes.
        </p>
        <GeoImportForm />
      </section>
      <section className="dashboard-section form-panel" aria-labelledby="export">
        <h2 id="export">Export</h2>
        {authorities.ok ? null : <LoadFailure failure={authorities.failure} retryHref="/operations/geojson" />}
        <GeoExportForm authorities={authorities.ok ? authorities.value : []} />
      </section>
    </>
  );
}
