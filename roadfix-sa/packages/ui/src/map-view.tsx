'use client';

// MapLibre GL JS wrapper. MapLibre needs `window` and WebGL, so it is imported inside an effect:
// server rendering emits only the labelled container and the map attaches in the browser.
// Consumers import 'maplibre-gl/dist/maplibre-gl.css' once in their root layout.
import type { Map as MapLibreMap } from 'maplibre-gl';
import { useEffect, useRef } from 'react';

import { mapOptions, type MapViewOptions } from './map-options.js';

export interface MapViewProps extends MapViewOptions {
  /** Accessible name of the map region, for example "Open potholes in Gauteng". */
  label: string;
  className?: string;
  /** Called once the style has loaded; add sources and layers here. */
  onLoad?: (map: MapLibreMap) => void;
  /** Called if MapLibre fails to load (no WebGL, style unreachable). */
  onError?: (error: Error) => void;
}

export function MapView({ label, className, onLoad, onError, ...options }: MapViewProps) {
  const container = useRef<HTMLDivElement>(null);
  const map = useRef<MapLibreMap | null>(null);
  // Keep the latest callbacks without recreating the map when a parent re-renders.
  const callbacks = useRef({ onLoad, onError });
  const optionsRef = useRef(options);
  useEffect(() => {
    callbacks.current = { onLoad, onError };
    optionsRef.current = options;
  });

  const { style } = options;

  useEffect(() => {
    let cancelled = false;
    import('maplibre-gl')
      .then(({ Map }) => {
        if (cancelled || container.current === null) {
          return;
        }
        const instance = new Map(mapOptions(container.current, { ...optionsRef.current, style }));
        map.current = instance;
        instance.on('load', () => {
          callbacks.current.onLoad?.(instance);
        });
        instance.on('error', (event) => {
          callbacks.current.onError?.(new Error(event.error.message));
        });
      })
      .catch((error: unknown) => {
        callbacks.current.onError?.(error instanceof Error ? error : new Error(String(error)));
      });
    return () => {
      cancelled = true;
      map.current?.remove();
      map.current = null;
    };
  }, [style]);

  const { center, zoom } = options;
  useEffect(() => {
    if (map.current !== null && center !== undefined) {
      map.current.jumpTo({ center, ...(zoom === undefined ? {} : { zoom }) });
    }
  }, [center, zoom]);

  return (
    <div
      ref={container}
      role="region"
      aria-label={label}
      className={['roadfix-map', className].filter(Boolean).join(' ')}
    />
  );
}
