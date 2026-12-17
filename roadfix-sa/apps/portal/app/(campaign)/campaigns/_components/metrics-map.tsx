'use client';
// Choropleth of the displayed units by open backlog per 100 km of paved road (Requirement 3.11),
// with the legend of band boundaries and the separate "no data" colour.
import type { CampaignMetricsView, UnitView } from '@roadfix/api-client';
import { Alert, ChoroplethLegend, ChoroplethMap, type MapViewOptions } from '@roadfix/ui';
import { useState } from 'react';

import { canDrillDown, displayedChildren, mapEntries } from '../../../../lib/campaign-dashboard';
import type { MapConfig } from '../../../../lib/config';

/** Plain background used when no basemap style is configured. Module-level: a new object per
 * render would make MapView rebuild the map. */
const BLANK_STYLE: MapViewOptions['style'] = {
  version: 8,
  sources: {},
  layers: [{ id: 'background', type: 'background', paint: { 'background-color': '#eef1f5' } }],
};

export interface MetricsMapProps {
  view: CampaignMetricsView;
  map: MapConfig;
  onDrillDown: (unit: UnitView) => void;
}

export function MetricsMap({ view, map, onDrillDown }: MetricsMapProps) {
  const [failed, setFailed] = useState(false);
  const entries = mapEntries(view);
  const legend = (
    <ChoroplethLegend
      title={`Map: ${view.legend.unit}`}
      bands={view.legend.bands.map((band) => ({ band: band.band, label: band.label }))}
      noDataLabel={view.legend.no_data}
    />
  );
  const tiles = map.boundaryTiles;
  return (
    <section aria-labelledby="map-heading" className="dashboard-section">
      <h2 id="map-heading">Map of open backlog</h2>
      {failed ? (
        <Alert tone="error" title="The map, or part of it, could not be loaded">
          Each unit&apos;s band is listed in the Summary table.
        </Alert>
      ) : null}
      {tiles === undefined ? (
        <p className="note">The boundary map is not configured. Each unit&apos;s band is listed in the Summary table.</p>
      ) : (
        <ChoroplethMap
          label={`Open backlog per 100 km of paved road, ${view.unit.name}`}
          style={map.styleUrl ?? BLANK_STYLE}
          tiles={tiles}
          entries={entries}
          bandCount={view.legend.bands.length}
          onSelect={(id) => {
            const unit = displayedChildren(view).find((u) => u.geographic_unit_id === id);
            if (unit !== undefined && canDrillDown(unit)) {
              onDrillDown(unit);
            }
          }}
          onError={() => {
            setFailed(true);
          }}
        />
      )}
      {legend}
    </section>
  );
}
