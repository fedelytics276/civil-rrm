import type { LngLatBoundsLike, LngLatLike, MapOptions } from 'maplibre-gl';

/** South Africa as `[[west, south], [east, north]]`, the default view of every national map. */
export const SOUTH_AFRICA_BOUNDS: [[number, number], [number, number]] = [
  [16.3, -35.0],
  [33.0, -22.0],
];

export interface MapViewOptions {
  /** MapLibre style: a style URL (for example the Martin vector-tile style) or an inline style. */
  style: MapOptions['style'];
  /** Initial view. When neither `center` nor `bounds` is given the map fits South Africa. */
  center?: LngLatLike;
  zoom?: number;
  bounds?: LngLatBoundsLike;
  /** Set to `false` for static maps (for example print views). Defaults to `true`. */
  interactive?: boolean;
  /** Smallest and largest zoom the user may reach. */
  minZoom?: number;
  maxZoom?: number;
}

/** MapLibre constructor options for a `MapView`, without browser access so it can be unit tested. */
export function mapOptions(container: HTMLElement | string, options: MapViewOptions): MapOptions {
  const view: Partial<MapOptions> =
    options.center === undefined && options.bounds === undefined
      ? { bounds: SOUTH_AFRICA_BOUNDS }
      : {
          ...(options.center === undefined ? {} : { center: options.center }),
          ...(options.zoom === undefined ? {} : { zoom: options.zoom }),
          ...(options.bounds === undefined ? {} : { bounds: options.bounds }),
        };
  return {
    container,
    ...(options.style === undefined ? {} : { style: options.style }),
    ...view,
    interactive: options.interactive ?? true,
    ...(options.minZoom === undefined ? {} : { minZoom: options.minZoom }),
    ...(options.maxZoom === undefined ? {} : { maxZoom: options.maxZoom }),
    // Keyboard panning and zooming stays on for interactive maps (WCAG 2.1.1 keyboard access).
    keyboard: options.interactive ?? true,
    attributionControl: { compact: true },
  };
}
