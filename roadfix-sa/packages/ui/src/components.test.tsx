import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';

import { Alert, MetricCard } from './components.js';
import { MapView } from './map-view.js';

describe('MetricCard', () => {
  test('shows the value', () => {
    const html = renderToStaticMarkup(<MetricCard label="Open backlog" value="1,204" />);

    expect(html).toContain('aria-label="Open backlog"');
    expect(html).toContain('1,204');
    expect(html).not.toContain('no data');
  });

  test('shows "no data" instead of a value when the value is null', () => {
    const html = renderToStaticMarkup(<MetricCard label="SLA compliance" value={null} />);

    expect(html).toContain('<span class="roadfix-no-data">no data</span>');
  });
});

test('an error Alert is announced with role="alert"', () => {
  const html = renderToStaticMarkup(
    <Alert tone="error" title="Metrics unavailable" action={<button type="button">Retry</button>} />,
  );

  expect(html).toContain('role="alert"');
  expect(html).toContain('Retry');
});

test('MapView renders only a labelled region on the server', () => {
  const html = renderToStaticMarkup(<MapView label="Open potholes" style="https://tiles.test/style.json" />);

  expect(html).toBe('<div role="region" aria-label="Open potholes" class="roadfix-map"></div>');
});
