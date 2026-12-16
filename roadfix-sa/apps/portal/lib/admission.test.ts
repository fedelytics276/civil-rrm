import { describe, expect, test } from 'vitest';

import type { PrincipalView } from '@roadfix/api-client';

import { admit } from './admission';
import { DEFAULT_MFA_AMR_VALUES, passedMfa, type MfaSettings } from './mfa';

const AMR_ONLY: MfaSettings = { acrValues: [], amrValues: DEFAULT_MFA_AMR_VALUES };
const ACR_ONLY: MfaSettings = { acrValues: ['gold'], amrValues: [] };

function principal(overrides: Partial<PrincipalView> = {}): PrincipalView {
  return {
    subject: 'user-1',
    roles: ['roads_manager'],
    bindings: [{ role: 'roads_manager', authority_id: 'nmb-metro', contractor_id: null }],
    mfa: true,
    requires_mfa: true,
    ...overrides,
  };
}

describe('passedMfa', () => {
  test('accepts a second-factor amr list or a single amr string', () => {
    expect(passedMfa({ amr: ['pwd', 'otp'] }, AMR_ONLY)).toBe(true);
    expect(passedMfa({ amr: 'webauthn' }, AMR_ONLY)).toBe(true);
  });

  test('refuses password-only sign-ins and malformed claims', () => {
    expect(passedMfa({ amr: ['pwd'] }, AMR_ONLY)).toBe(false);
    expect(passedMfa({ amr: [42] }, AMR_ONLY)).toBe(false);
    expect(passedMfa({}, AMR_ONLY)).toBe(false);
  });

  test('accepts a configured acr level of assurance', () => {
    expect(passedMfa({ acr: 'gold' }, ACR_ONLY)).toBe(true);
    expect(passedMfa({ acr: '1' }, ACR_ONLY)).toBe(false);
  });
});

describe('admit', () => {
  const mfaClaims = { sub: 'user-1', amr: ['pwd', 'otp'] };

  test('admits a portal role holder who passed MFA', () => {
    expect(admit(mfaClaims, principal(), AMR_ONLY)).toEqual({ admitted: true });
  });

  test('refuses an ID token without MFA', () => {
    expect(admit({ sub: 'user-1', amr: ['pwd'] }, principal(), AMR_ONLY)).toEqual({ admitted: false, error: 'mfa_required' });
  });

  test('refuses when the services did not see MFA on the access token', () => {
    expect(admit(mfaClaims, principal({ mfa: false }), AMR_ONLY)).toEqual({ admitted: false, error: 'mfa_required' });
  });

  test('refuses a public reporter', () => {
    const reporter = principal({ roles: ['public_reporter'], bindings: [], requires_mfa: false });
    expect(admit(mfaClaims, reporter, AMR_ONLY)).toEqual({ admitted: false, error: 'no_portal_role' });
  });

  test('refuses when the ID token and access token name different users', () => {
    expect(admit({ ...mfaClaims, sub: 'someone-else' }, principal(), AMR_ONLY)).toEqual({
      admitted: false,
      error: 'sign_in_failed',
    });
  });
});
