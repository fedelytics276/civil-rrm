import { describe, expect, test } from 'vitest';
import { ApiError, ResponseValidationError } from '@roadfix/api-client';
import { describeActionFailure, describeReadFailure, serviceProblems } from './operations-failures';

describe('serviceProblems', () => {
  test('reads every error body shape the services use', () => {
    expect(serviceProblems({ field: 'severity', message: 'Severity is required' })).toEqual(['severity: Severity is required']);
    expect(serviceProblems({ errors: [{ field: 'end_date', message: 'before the start date' }], submitted: {} })).toEqual([
      'end_date: before the start date',
    ]);
    expect(
      serviceProblems({ errors: [], failures: [{ incident_id: 'i-1', reasons: ['not open'], message: 'Incident i-1 is not open' }] }),
    ).toEqual(['i-1: Incident i-1 is not open']);
    expect(serviceProblems({ violations: [{ field: 'authority_id', code: 'proposed_is_current', message: 'same Authority' }] })).toEqual([
      'authority_id: same Authority',
    ]);
    expect(
      serviceProblems({
        message: 'The GeoJSON file was rejected; no records were changed.',
        reason: '2 features failed',
        total_failing_features: 2,
        failures: [{ index: 0, feature_id: 'R1', problems: [{ message: 'unknown Authority' }, { message: 'bad geometry' }] }],
      }),
    ).toEqual(['R1: unknown Authority; bad geometry', '2 failing features in total.']);
    expect(serviceProblems({ message: 'The GeoJSON file was rejected; no records were changed.', reason: 'not valid JSON' })).toEqual([
      'not valid JSON',
    ]);
    expect(serviceProblems('Incident not found')).toEqual([]);
  });
});

describe('describeActionFailure', () => {
  test('keeps the service explanation of a refused change', () => {
    expect(describeActionFailure(new ApiError(409, 'Incident x is verified, so it cannot be verified.'), 'The verification')).toEqual({
      status: 409,
      message: 'The verification was refused: Incident x is verified, so it cannot be verified.',
      fieldErrors: [],
    });
    expect(describeActionFailure(new ApiError(409, { reason: 'campaign_closed', message: 'The Campaign is closed.' }), 'The participation').message).toBe(
      'The participation was refused: The Campaign is closed.',
    );
  });

  test('lists the failing values of a 422', () => {
    const failure = describeActionFailure(
      new ApiError(422, { message: 'The configuration change was rejected.', errors: [{ field: 'merge_distance_m', message: 'from 1 to 100' }] }),
      'The configuration change',
    );
    expect(failure).toEqual({
      status: 422,
      message: 'The configuration change was refused. The configuration change was rejected.',
      fieldErrors: ['merge_distance_m: from 1 to 100'],
    });
  });

  test('an Audit_Log outage says nothing was saved, and denials return no record detail', () => {
    expect(describeActionFailure(new ApiError(503, 'audit write failed: db down'), 'The merge').message).toBe(
      'The merge was not saved: the service is unavailable. Nothing was changed; try again.',
    );
    expect(describeActionFailure(new ApiError(403, 'Insufficient permission'), 'The merge')).toEqual({
      status: 403,
      message: 'The merge was refused: you do not have permission for this record.',
      fieldErrors: [],
    });
    expect(describeActionFailure(new TypeError('fetch failed'), 'The merge').status).toBe(502);
  });
});

test('describeReadFailure names what could not be read', () => {
  expect(describeReadFailure(new ApiError(403, 'x'), 'the triage queue').message).toBe('You do not have permission to view the triage queue.');
  expect(describeReadFailure(new ResponseValidationError('GET /triage/incidents', []), 'the triage queue')).toEqual({
    status: 502,
    message: 'The triage queue returned data the portal could not read.',
    fieldErrors: [],
  });
});
