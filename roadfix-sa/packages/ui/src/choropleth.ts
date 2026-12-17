// Choropleth helpers for banded maps (Requirement 3.11): colours per band, the MapLibre
// expressions that paint each displayed Geographic_Unit, and the bounds of a set of geometries.
// Pure functions with no browser access, so they are unit tested without WebGL.

/** Band of a displayed unit: 1 (lowest) upwards, or "no data" when the value cannot be computed. */
export type ChoroplethBand = number | 'no data';

export interface ChoroplethEntry {
  /** Feature identifier on the map, for example the Geographic_Unit id. */
  id: string;
  band: ChoroplethBand;
}

/**
 * Sequential yellow-orange-red scale (ColorBrewer YlOrRd, 9 classes), light for low values and dark
 * for high. It stays ordered for the common forms of colour blindness and in greyscale print.
 */
export const SEQUENTIAL_SCALE: readonly string[] = [
  '#ffffcc',
  '#ffeda0',
  '#fed976',
  '#feb24c',
  '#fd8d3c',
  '#fc4e2a',
  '#e31a1c',
  '#bd0026',
  '#800026',
];

/** Five-band palette used by the Campaign_Dashboard (ColorBrewer YlOrRd, 5 classes). */
const FIVE_BANDS: readonly string[] = ['#ffffb2', '#fecc5c', '#fd8d3c', '#f03b20', '#bd0026'];

/** Colour of units whose band is "no data": a neutral blue-grey outside the sequential scale. */
export const NO_DATA_COLOUR = '#8c96a8';

/** Colour of units that are shown without metrics (for example outside the user's jurisdiction). */
export const NOT_SHOWN_COLOUR = 'rgba(0, 0, 0, 0)';

export const MIN_BANDS = 5;

/** `count` ordered colours, lightest first, spread evenly over the sequential scale. */
export function bandPalette(count: number): string[] {
  if (!Number.isInteger(count) || count < MIN_BANDS || count > SEQUENTIAL_SCALE.length) {
    throw new RangeError(`a choropleth needs ${String(MIN_BANDS)} to ${String(SEQUENTIAL_SCALE.length)} bands, not ${String(count)}`);
  }
  if (count === FIVE_BANDS.length) {
    return [...FIVE_BANDS];
  }
  const last = SEQUENTIAL_SCALE.length - 1;
  return Array.from({ length: count }, (_, index) => SEQUENTIAL_SCALE[Math.round((index * last) / (count - 1))] ?? NO_DATA_COLOUR);
}

/** The colour of `band` in a map of `bandCount` bands; "no data" and out-of-range bands get the no-data colour. */
export function bandColour(band: ChoroplethBand, bandCount: number): string {
  if (band === 'no data' || !Number.isInteger(band) || band < 1 || band > bandCount) {
    return NO_DATA_COLOUR;
  }
  return bandPalette(bandCount)[band - 1] ?? NO_DATA_COLOUR;
}

/** A MapLibre expression, as JSON. */
export type MapExpression = [string, ...unknown[]];

/**
 * `fill-color` expression painting each entry by its band. Features of other ids are transparent,
 * so the layer only colours the units on display.
 */
export function choroplethFillColour(
  entries: readonly ChoroplethEntry[],
  bandCount: number,
  idProperty = 'id',
): MapExpression | string {
  const pairs = new Map<string, string>();
  for (const entry of entries) {
    pairs.set(entry.id, bandColour(entry.band, bandCount));
  }
  if (pairs.size === 0) {
    return NOT_SHOWN_COLOUR;
  }
  return ['match', ['to-string', ['get', idProperty]], ...[...pairs].flat(), NOT_SHOWN_COLOUR];
}

/** Layer filter that keeps only the features of `ids`. */
export function choroplethFilter(ids: readonly string[], idProperty = 'id'): MapExpression {
  return ['in', ['to-string', ['get', idProperty]], ['literal', [...new Set(ids)]]];
}

/** GeoJSON geometry, as far as bounds need it. */
export interface BoundsGeometry {
  type: string;
  coordinates?: unknown;
  geometries?: readonly BoundsGeometry[];
}

/** `[[west, south], [east, north]]` of every position in `geometries`, or `undefined` when there are none. */
export function geometryBounds(geometries: Iterable<BoundsGeometry>): [[number, number], [number, number]] | undefined {
  let west = Infinity;
  let south = Infinity;
  let east = -Infinity;
  let north = -Infinity;
  const visit = (value: unknown): void => {
    if (!Array.isArray(value)) {
      return;
    }
    const [lng, lat] = value as unknown[];
    if (typeof lng === 'number' && typeof lat === 'number') {
      west = Math.min(west, lng);
      east = Math.max(east, lng);
      south = Math.min(south, lat);
      north = Math.max(north, lat);
      return;
    }
    for (const item of value) {
      visit(item);
    }
  };
  const walk = (geometry: BoundsGeometry): void => {
    if (geometry.geometries) {
      geometry.geometries.forEach(walk);
    }
    visit(geometry.coordinates);
  };
  for (const geometry of geometries) {
    walk(geometry);
  }
  return Number.isFinite(west) ? [[west, south], [east, north]] : undefined;
}
