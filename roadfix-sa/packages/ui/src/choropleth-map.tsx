'use client';
// Banded map of Geographic_Units (Requirement 3.11) on top of `MapView`.
//
// Boundaries come from a vector-tile source (for example Martin serving `geographic_unit` from
// PostGIS) whose features carry the unit identifier in `idProperty`. Only the units in `entries`
// are drawn; each is filled with its band colour, or the "no data" colour.
import type { Map as MapLibreMap, MapLayerMouseEvent } from 'maplibre-gl';
import { useEffect, useRef, useState } from 'react';

import {
  choroplethFillColour,
  choroplethFilter,
  geometryBounds,
  type BoundsGeometry,
  type ChoroplethEntry,
} from './choropleth.js';
import { MapView } from './map-view.js';
import type { MapViewOptions } from './map-options.js';

export interface BoundaryTiles {
  /** TileJSON URL of the boundary source, for example `https://tiles.example/geographic_unit`. */
  url: string;
  /** Layer inside the vector tiles that holds the boundaries. */
  sourceLayer: string;
  /** Feature property holding the Geographic_Unit identifier. Defaults to `id`. */
  idProperty?: string;
}

export interface ChoroplethMapProps {
  label: string;
  style: MapViewOptions['style'];
  tiles: BoundaryTiles;
  entries: readonly ChoroplethEntry[];
  bandCount: number;
  /** Called with the unit id when a drawn unit is clicked. */
  onSelect?: (id: string) => void;
  onError?: (error: Error) => void;
  className?: string;
}

const SOURCE = 'roadfix-units';
const FILL = 'roadfix-units-fill';
const OUTLINE = 'roadfix-units-outline';

// The style-spec expression types, taken from the MapLibre signatures (the spec package is not a
// direct dependency). The helpers build plain JSON expressions; these casts only name them.
type Filter = NonNullable<Parameters<MapLibreMap['setFilter']>[1]>;
type FillLayer = Extract<Parameters<MapLibreMap['addLayer']>[0], { type: 'fill' }>;
type FillColour = NonNullable<FillLayer['paint']>['fill-color'];

export function ChoroplethMap({ label, style, tiles, entries, bandCount, onSelect, onError, className }: ChoroplethMapProps) {
  const [map, setMap] = useState<MapLibreMap | null>(null);
  const idProperty = tiles.idProperty ?? 'id';
  // Keep the latest callback without re-registering the map handlers on every render.
  const select = useRef(onSelect);
  useEffect(() => {
    select.current = onSelect;
  });

  function handleLoad(instance: MapLibreMap) {
    instance.addSource(SOURCE, { type: 'vector', url: tiles.url });
    instance.addLayer({
      id: FILL,
      type: 'fill',
      source: SOURCE,
      'source-layer': tiles.sourceLayer,
      paint: { 'fill-color': 'rgba(0, 0, 0, 0)', 'fill-opacity': 0.8 },
      filter: choroplethFilter([], idProperty) as Filter,
    });
    instance.addLayer({
      id: OUTLINE,
      type: 'line',
      source: SOURCE,
      'source-layer': tiles.sourceLayer,
      paint: { 'line-color': '#10233f', 'line-width': 1 },
      filter: choroplethFilter([], idProperty) as Filter,
    });
    setMap(instance);
  }

  // A value key, so a parent re-render with equal entries does not repaint or refit the map.
  const entriesKey = JSON.stringify(entries.map((entry) => [entry.id, entry.band]));

  // Repaint and refilter when the displayed units or their bands change, then fit the view to them.
  useEffect(() => {
    if (map === null) {
      return;
    }
    const shown = (JSON.parse(entriesKey) as [string, ChoroplethEntry['band']][]).map(([id, band]) => ({ id, band }));
    const filter = choroplethFilter(
      shown.map((entry) => entry.id),
      idProperty,
    ) as Filter;
    map.setPaintProperty(FILL, 'fill-color', choroplethFillColour(shown, bandCount, idProperty) as FillColour);
    map.setFilter(FILL, filter);
    map.setFilter(OUTLINE, filter);
    const fit = () => {
      const features = map.querySourceFeatures(SOURCE, { sourceLayer: tiles.sourceLayer, filter }) as unknown as readonly {
        geometry: BoundsGeometry;
      }[];
      const bounds = geometryBounds(features.map((feature) => feature.geometry));
      if (bounds) {
        map.fitBounds(bounds, { padding: 24, maxZoom: 11, duration: 0 });
      }
    };
    map.once('idle', fit);
    return () => {
      map.off('idle', fit);
    };
  }, [map, entriesKey, bandCount, idProperty, tiles.sourceLayer]);

  useEffect(() => {
    if (map === null) {
      return;
    }
    const click = (event: MapLayerMouseEvent) => {
      const value: unknown = event.features?.[0]?.properties[idProperty];
      if (typeof value === 'string' || typeof value === 'number') {
        select.current?.(String(value));
      }
    };
    const enter = () => {
      map.getCanvas().style.cursor = 'pointer';
    };
    const leave = () => {
      map.getCanvas().style.cursor = '';
    };
    map.on('click', FILL, click);
    map.on('mouseenter', FILL, enter);
    map.on('mouseleave', FILL, leave);
    return () => {
      map.off('click', FILL, click);
      map.off('mouseenter', FILL, enter);
      map.off('mouseleave', FILL, leave);
    };
  }, [map, idProperty]);

  return (
    <MapView
      label={label}
      style={style}
      onLoad={handleLoad}
      {...(onError === undefined ? {} : { onError })}
      {...(className === undefined ? {} : { className })}
    />
  );
}
