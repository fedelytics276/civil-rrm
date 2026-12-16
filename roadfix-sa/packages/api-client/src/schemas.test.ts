import { describe, expect, test } from 'vitest';

import { SERVICE_NAMES } from './generated/index.js';
import { PrincipalViewSchema, ROLES } from './schemas.js';

describe('PrincipalViewSchema', () => {
  test('accepts a contractor binding with a UUID and no Authority', () => {
    const parsed = PrincipalViewSchema.parse({
      subject: 'crew-7',
      roles: ['contractor'],
      bindings: [{ role: 'contractor', authority_id: null, contractor_id: '4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10' }],
      mfa: true,
      requires_mfa: true,
    });

    expect(parsed.bindings[0]?.contractor_id).toBe('4b8f2a8e-7a0b-4a43-9d2e-1f7c1d3c9a10');
  });

  test('rejects a missing MFA flag and an unknown role', () => {
    const result = PrincipalViewSchema.safeParse({
      subject: 'x',
      roles: ['mayor'],
      bindings: [],
      requires_mfa: true,
    });

    expect(result.success).toBe(false);
    const paths = result.error?.issues.map((issue) => issue.path.join('.'));
    expect(paths).toEqual(expect.arrayContaining(['roles.0', 'mfa']));
  });
});

test('the client knows all 11 Platform roles', () => {
  expect(ROLES).toHaveLength(11);
});

test('a client is generated for every exported service', () => {
  expect(SERVICE_NAMES).toEqual([
    'campaigns',
    'common',
    'dashboard-aggregation',
    'dedup',
    'escalation',
    'finance',
    'geo-io',
    'qa',
    'reporting',
    'risk',
    'routing',
    'work-orders',
  ]);
});
