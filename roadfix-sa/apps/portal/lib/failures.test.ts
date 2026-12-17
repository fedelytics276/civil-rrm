import { ApiError, ResponseValidationError } from '@roadfix/api-client';
import { expect, test } from 'vitest';

import { describeFailure } from './failures';

test('a 503 from the metrics API asks the user to retry later', () => {
  expect(describeFailure(new ApiError(503, 'not built'), 'metrics')).toEqual({
    status: 503,
    message: 'The Campaign_Metrics are unavailable at the moment.',
    fieldErrors: [],
  });
});

test('a scheduled Campaign (409) says it has not started', () => {
  expect(describeFailure(new ApiError(409, 'scheduled'), 'metrics').message).toMatch(/has not started/);
});

test('422 lists both FastAPI field errors and the metrics API filter errors', () => {
  const failure = describeFailure(
    new ApiError(422, { errors: [{ field: 'filters', message: 'reported_to is before reported_from' }] }, [
      { field: 'query.road_class.0', message: 'Input should be a valid integer' },
    ]),
    'metrics',
  );

  expect(failure.status).toBe(422);
  expect(failure.fieldErrors).toEqual([
    'query.road_class.0: Input should be a valid integer',
    'filters: reported_to is before reported_from',
  ]);
});

test('an Authority_Dashboard outside the user\'s access (403) or unknown (404) gets its own message', () => {
  expect(describeFailure(new ApiError(403, 'denied'), 'authority').message).toBe(
    "You do not have permission to view this Authority's dashboard.",
  );
  expect(describeFailure(new ApiError(404, 'missing'), 'authority').message).toBe('The Authority was not found.');
});

test('unreadable responses and network errors become 502 without internal detail', () => {
  expect(describeFailure(new ResponseValidationError('GET /campaigns', []), 'campaigns')).toMatchObject({ status: 502 });
  expect(describeFailure(new TypeError('fetch failed'), 'export')).toEqual({
    status: 502,
    message: 'The Campaign_Metrics export could not be retrieved: the service did not answer.',
    fieldErrors: [],
  });
});
