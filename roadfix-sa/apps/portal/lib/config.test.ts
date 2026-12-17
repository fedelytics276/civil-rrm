import { expect, test } from 'vitest';

import { ConfigError, loadConfig } from './config';

const ENV = {
  ROADFIX_OIDC_ISSUER: 'https://id.test/realms/roadfix',
  ROADFIX_PORTAL_OIDC_CLIENT_ID: 'roadfix-portal',
  ROADFIX_PORTAL_URL: 'https://portal.test',
  ROADFIX_PORTAL_SESSION_SECRET: 'x'.repeat(32),
  ROADFIX_API_COMMON_URL: 'https://api.test/common/',
  ROADFIX_API_CAMPAIGNS_URL: 'https://api.test/campaigns',
  ROADFIX_API_DASHBOARD_URL: 'https://api.test/dashboard/',
  ROADFIX_API_DEDUP_URL: 'https://api.test/dedup',
  ROADFIX_API_ROUTING_URL: 'https://api.test/routing',
  ROADFIX_API_GEO_IO_URL: 'https://api.test/geo-io/',
  ROADFIX_API_ESCALATION_URL: 'https://api.test/escalation',
  ROADFIX_API_RISK_URL: 'https://api.test/risk',
  ROADFIX_API_WORK_ORDERS_URL: 'https://api.test/work-orders',
  ROADFIX_API_FINANCE_URL: 'https://api.test/finance',
};

test('loads a public client with the default amr values', () => {
  const config = loadConfig(ENV);

  expect(config.clientSecret).toBeUndefined();
  expect(config.commonApiUrl).toBe('https://api.test/common');
  expect(config.mfa).toEqual({ acrValues: [], amrValues: ['otp', 'mfa', 'hwk', 'webauthn'] });
  expect(config.dashboardApiUrl).toBe('https://api.test/dashboard');
  expect(config.map).toEqual({ styleUrl: undefined, boundaryTiles: undefined });
});

test('reads the optional map settings with default source layer and id property', () => {
  const config = loadConfig({
    ...ENV,
    ROADFIX_MAP_STYLE_URL: 'https://tiles.test/style.json',
    ROADFIX_MAP_BOUNDARY_TILES_URL: 'https://tiles.test/geographic_unit',
  });

  expect(config.map).toEqual({
    styleUrl: 'https://tiles.test/style.json',
    boundaryTiles: { url: 'https://tiles.test/geographic_unit', sourceLayer: 'geographic_unit', idProperty: 'id' },
  });
});

test('requires the campaign and dashboard service URLs and checks optional map URLs', () => {
  expect(() =>
    loadConfig({ ...ENV, ROADFIX_API_DASHBOARD_URL: undefined, ROADFIX_MAP_BOUNDARY_TILES_URL: 'tiles' }),
  ).toThrow(
    new ConfigError(
      'portal configuration invalid: ROADFIX_API_DASHBOARD_URL, ROADFIX_MAP_BOUNDARY_TILES_URL (not a URL)',
    ),
  );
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

test('reads the operations service URLs and requires each of them', () => {
  expect(loadConfig(ENV).operations).toEqual({
    dedup: 'https://api.test/dedup',
    routing: 'https://api.test/routing',
    geoIo: 'https://api.test/geo-io',
    escalation: 'https://api.test/escalation',
    risk: 'https://api.test/risk',
    workOrders: 'https://api.test/work-orders',
    finance: 'https://api.test/finance',
  });
  expect(() => loadConfig({ ...ENV, ROADFIX_API_RISK_URL: undefined, ROADFIX_API_FINANCE_URL: 'finance' })).toThrow(
    new ConfigError('portal configuration invalid: ROADFIX_API_RISK_URL, ROADFIX_API_FINANCE_URL (not a URL)'),
  );
});
