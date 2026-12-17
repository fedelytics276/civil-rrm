import fc from 'fast-check';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';

import {
  NO_DATA_COLOUR,
  NOT_SHOWN_COLOUR,
  bandColour,
  bandPalette,
  choroplethFillColour,
  choroplethFilter,
  geometryBounds,
} from './choropleth.js';
import { ChoroplethLegend } from './choropleth-legend.js';

describe('bandPalette', () => {
  test('gives 5 distinct colours for the Campaign_Dashboard bands', () => {
    const palette = bandPalette(5);
    expect(palette).toHaveLength(5);
    expect(new Set(palette).size).toBe(5);
    expect(palette).not.toContain(NO_DATA_COLOUR);
  });

  test('gives distinct colours for every supported band count', () => {
    fc.assert(
      fc.property(fc.integer({ min: 5, max: 9 }), (count) => {
        const palette = bandPalette(count);
        expect(palette).toHaveLength(count);
        expect(new Set(palette).size).toBe(count);
      }),
      { numRuns: 100 },
    );
  });

  test('refuses fewer than 5 bands', () => {
    expect(() => bandPalette(4)).toThrow(RangeError);
  });
});

test('bandColour uses the no-data colour for "no data" and bands out of range', () => {
  expect(bandColour('no data', 5)).toBe(NO_DATA_COLOUR);
  expect(bandColour(0, 5)).toBe(NO_DATA_COLOUR);
  expect(bandColour(6, 5)).toBe(NO_DATA_COLOUR);
  expect(bandColour(1, 5)).toBe(bandPalette(5)[0]);
  expect(bandColour(5, 5)).toBe(bandPalette(5)[4]);
});

describe('choroplethFillColour', () => {
  test('matches each unit id to its band colour and leaves other features transparent', () => {
    expect(
      choroplethFillColour(
        [
          { id: 'GP', band: 2 },
          { id: 'WC', band: 'no data' },
        ],
        5,
      ),
    ).toEqual(['match', ['to-string', ['get', 'id']], 'GP', bandPalette(5)[1], 'WC', NO_DATA_COLOUR, NOT_SHOWN_COLOUR]);
  });

  test('is a plain colour when nothing is displayed (a match needs at least one pair)', () => {
    expect(choroplethFillColour([], 5)).toBe(NOT_SHOWN_COLOUR);
  });
});

test('choroplethFilter keeps the listed ids once each', () => {
  expect(choroplethFilter(['a', 'b', 'a'], 'unit_id')).toEqual(['in', ['to-string', ['get', 'unit_id']], ['literal', ['a', 'b']]]);
});

describe('geometryBounds', () => {
  test('covers polygons, multipolygons and geometry collections', () => {
    expect(
      geometryBounds([
        { type: 'Polygon', coordinates: [[[28, -26], [29, -26], [29, -25], [28, -26]]] },
        { type: 'MultiPolygon', coordinates: [[[[18, -34], [19, -33.5], [18, -34]]]] },
        { type: 'GeometryCollection', geometries: [{ type: 'Point', coordinates: [31, -29] }] },
      ]),
    ).toEqual([
      [18, -34],
      [31, -25],
    ]);
  });

  test('is undefined without positions', () => {
    expect(geometryBounds([])).toBeUndefined();
  });
});

test('ChoroplethLegend lists every band boundary and the no-data colour', () => {
  const html = renderToStaticMarkup(
    <ChoroplethLegend
      title="open Campaign Incidents per 100 km of paved road"
      bands={[
        { band: 1, label: '0 to under 10' },
        { band: 2, label: '10 to under 25' },
        { band: 3, label: '25 to under 50' },
        { band: 4, label: '50 to under 100' },
        { band: 5, label: '100 or more' },
      ]}
      noDataLabel="paved road length zero or unknown"
    />,
  );
  expect(html).toContain('Band 1: 0 to under 10');
  expect(html).toContain('Band 5: 100 or more');
  expect(html).toContain('No data: paved road length zero or unknown');
  expect(html).toContain(`background-color:${NO_DATA_COLOUR}`);
});
