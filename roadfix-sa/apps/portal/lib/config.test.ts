import { expect, test } from 'vitest';

import { ConfigError, loadConfig } from './config';

const ENV = {
  ROADFIX_OIDC_ISSUER: 'https://id.test/realms/roadfix',
  ROADFIX_PORTAL_OIDC_CLIENT_ID: 'roadfix-portal',
  ROADFIX_PORTAL_URL: 'https://portal.test',
  ROADFIX_PORTAL_SESSION_SECRET: 'x'.repeat(32),
  ROADFIX_API_COMMON_URL: 'https://api.test/common/',
};

test('loads a public client with the default amr values', () => {
  const config = loadConfig(ENV);

  expect(config.clientSecret).toBeUndefined();
  expect(config.commonApiUrl).toBe('https://api.test/common');
  expect(config.mfa).toEqual({ acrValues: [], amrValues: ['otp', 'mfa', 'hwk', 'webauthn'] });
});

test('names every missing or invalid value', () => {
  expect(() => loadConfig({ ...ENV, ROADFIX_PORTAL_URL: 'not a url', ROADFIX_PORTAL_SESSION_SECRET: 'short' })).toThrow(
    new ConfigError(
      'portal configuration invalid: ROADFIX_PORTAL_URL (not a URL), ROADFIX_PORTAL_SESSION_SECRET (at least 32 characters)',
    ),
  );
});

test('refuses a configuration in which MFA cannot be detected', () => {
  expect(() => loadConfig({ ...ENV, ROADFIX_OIDC_MFA_AMR_VALUES: '' })).toThrow(/MFA cannot be detected/);
});
