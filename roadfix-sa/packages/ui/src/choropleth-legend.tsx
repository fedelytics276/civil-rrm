// Legend of a banded map (Requirement 3.11): one swatch per band with its numeric boundaries, and
// the separate "no data" colour. Stateless, so it renders in server components too.
import { bandPalette, NO_DATA_COLOUR } from './choropleth.js';

export interface LegendBand {
  band: number;
  /** The band's numeric boundaries, for example "10 to under 25". */
  label: string;
}

export interface ChoroplethLegendProps {
  /** What is measured, for example "open Campaign Incidents per 100 km of paved road". */
  title: string;
  bands: readonly LegendBand[];
  /** Meaning of the "no data" colour, for example "paved road length zero or unknown". */
  noDataLabel: string;
}

export function ChoroplethLegend({ title, bands, noDataLabel }: ChoroplethLegendProps) {
  const palette = bandPalette(bands.length);
  return (
    <figure className="roadfix-legend">
      <figcaption className="roadfix-legend__title">{title}</figcaption>
      <ul className="roadfix-legend__items">
        {bands.map((band, index) => (
          <li key={band.band}>
            <span className="roadfix-legend__swatch" style={{ backgroundColor: palette[index] }} aria-hidden="true" />
            Band {band.band}: {band.label}
          </li>
        ))}
        <li>
          <span
            className="roadfix-legend__swatch roadfix-legend__swatch--no-data"
            style={{ backgroundColor: NO_DATA_COLOUR }}
            aria-hidden="true"
          />
          No data: {noDataLabel}
        </li>
      </ul>
    </figure>
  );
}
