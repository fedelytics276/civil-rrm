import { describe, expect, test } from 'vitest';

import { SOUTH_AFRICA_BOUNDS, mapOptions } from './map-options.js';

const STYLE = 'https://tiles.test/style.json';

describe('mapOptions', () => {
  test('fits South Africa when no view is given', () => {
    const options = mapOptions('map', { style: STYLE });

    expect(options).toMatchObject({ container: 'map', style: STYLE, bounds: SOUTH_AFRICA_BOUNDS, interactive: true, keyboard: true });
    expect(options).not.toHaveProperty('center');
  });

  test('uses the given center and zoom instead of the national bounds', () => {
    const options = mapOptions('map', { style: STYLE, center: [28.04, -26.2], zoom: 10 });

    expect(options).toMatchObject({ center: [28.04, -26.2], zoom: 10 });
    expect(options).not.toHaveProperty('bounds');
  });

  test('a static map disables interaction and keyboard handlers', () => {
    expect(mapOptions('map', { style: STYLE, interactive: false })).toMatchObject({ interactive: false, keyboard: false });
  });
});
