// Portal settings, read from the environment at request time (never at build time) so one build
// runs in every environment. See .env.example for the variables.
import { DEFAULT_MFA_AMR_VALUES, type MfaSettings } from './mfa';

export interface PortalConfig {
  /** Keycloak realm issuer, e.g. https://id.roadfix.gov.za/realms/roadfix (same as the services). */
  issuer: URL;
  clientId: string;
  /** Absent for a public client; the portal always uses PKCE. */
  clientSecret: string | undefined;
  /** `acr_values` requested at sign-in so Keycloak runs its MFA step-up flow. */
  requestedAcrValues: string | undefined;
  mfa: MfaSettings;
  /** Public origin of the portal, used for the OIDC redirect and post-logout URIs. */
  portalUrl: URL;
  /** At least 32 characters; encrypts the session and sign-in cookies. */
  sessionSecret: string;
  /** Base URL of the platform (common) service that serves `GET /auth/me`. */
  commonApiUrl: string;
  /** Base URL of the Campaign_Manager service (`GET /campaigns`). */
  campaignsApiUrl: string;
  /** Base URL of the dashboard aggregation service (`GET /campaigns/{id}/metrics`). */
  dashboardApiUrl: string;
  /** Base URLs of the services behind the operations pages (task 13.4). */
  operations: OperationsApiUrls;
  map: MapConfig;
}

/** Map settings passed to the browser. Every value is optional: without boundary tiles the
 * dashboards list the map bands in their tables instead of drawing them. */
export interface MapConfig {
  /** MapLibre style URL of the basemap; absent: a plain background without a basemap. */
  styleUrl: string | undefined;
  /** Vector tiles of the Geographic_Unit boundaries (for example Martin over PostGIS). */
  boundaryTiles: { url: string; sourceLayer: string; idProperty: string } | undefined;
}

/** Services called by the War Room, triage, planning and administration pages. */
export interface OperationsApiUrls {
  /** Dedup_Service triage: verify, reject, merge and the received-Incident queue. */
  dedup: string;
  /** Routing_Engine: War_Room triage queue, manual assignment and ownership disputes. */
  routing: string;
  /** Geo_Parser/Geo_Printer and geographic assignment: GeoJSON exchange and the unlocated queue. */
  geoIo: string;
  /** Escalation_Service: the War_Room escalation queue. */
  escalation: string;
  /** Risk_Engine planning: ranked list and work packages. */
  risk: string;
  /** Work_Order_Service. */
  workOrders: string;
  /** Finance_Module: Budget_Allocations. */
  finance: string;
}

const OPERATIONS_URL_VARIABLES: Record<keyof OperationsApiUrls, string> = {
  dedup: 'ROADFIX_API_DEDUP_URL',
  routing: 'ROADFIX_API_ROUTING_URL',
  geoIo: 'ROADFIX_API_GEO_IO_URL',
  escalation: 'ROADFIX_API_ESCALATION_URL',
  risk: 'ROADFIX_API_RISK_URL',
  workOrders: 'ROADFIX_API_WORK_ORDERS_URL',
  finance: 'ROADFIX_API_FINANCE_URL',
};

export class ConfigError extends Error {
  override readonly name = 'ConfigError';
}

type Env = Readonly<Record<string, string | undefined>>;

function csv(value: string | undefined): string[] {
  return (value ?? '')
    .split(',')
    .map((part) => part.trim())
    .filter((part) => part.length > 0);
}

/** An empty variable (as in .env.example) counts as unset. */
function nonEmpty(value: string | undefined): string | undefined {
  return value === undefined || value.trim() === '' ? undefined : value;
}

function url(env: Env, name: string, missing: string[]): URL | undefined {
  const value = env[name];
  if (!value) {
    missing.push(name);
    return undefined;
  }
  try {
    return new URL(value);
  } catch {
    missing.push(`${name} (not a URL)`);
    return undefined;
  }
}

/** An optional URL: unset or empty is `undefined`; set but not a URL is a problem. */
function optionalUrl(env: Env, name: string, problems: string[]): URL | undefined {
  return nonEmpty(env[name]) === undefined ? undefined : url(env, name, problems);
}

function baseUrl(value: URL): string {
  return value.toString().replace(/\/$/, '');
}

export function loadConfig(env: Env = process.env): PortalConfig {
  const problems: string[] = [];
  const issuer = url(env, 'ROADFIX_OIDC_ISSUER', problems);
  const portalUrl = url(env, 'ROADFIX_PORTAL_URL', problems);
  const commonApiUrl = url(env, 'ROADFIX_API_COMMON_URL', problems);
  const campaignsApiUrl = url(env, 'ROADFIX_API_CAMPAIGNS_URL', problems);
  const dashboardApiUrl = url(env, 'ROADFIX_API_DASHBOARD_URL', problems);
  const operationsUrls = Object.entries(OPERATIONS_URL_VARIABLES).map(([key, name]) => [key, url(env, name, problems)] as const);
  const styleUrl = optionalUrl(env, 'ROADFIX_MAP_STYLE_URL', problems);
  const tilesUrl = optionalUrl(env, 'ROADFIX_MAP_BOUNDARY_TILES_URL', problems);
  const clientId = env.ROADFIX_PORTAL_OIDC_CLIENT_ID;
  if (!clientId) {
    problems.push('ROADFIX_PORTAL_OIDC_CLIENT_ID');
  }
  const sessionSecret = env.ROADFIX_PORTAL_SESSION_SECRET ?? '';
  if (sessionSecret.length < 32) {
    problems.push('ROADFIX_PORTAL_SESSION_SECRET (at least 32 characters)');
  }
  const acrValues = csv(env.ROADFIX_OIDC_MFA_ACR_VALUES);
  const amrValues = env.ROADFIX_OIDC_MFA_AMR_VALUES === undefined ? [...DEFAULT_MFA_AMR_VALUES] : csv(env.ROADFIX_OIDC_MFA_AMR_VALUES);
  if (acrValues.length === 0 && amrValues.length === 0) {
    problems.push('ROADFIX_OIDC_MFA_ACR_VALUES or ROADFIX_OIDC_MFA_AMR_VALUES (MFA cannot be detected)');
  }
  if (problems.length > 0 || !issuer || !portalUrl || !commonApiUrl || !campaignsApiUrl || !dashboardApiUrl || !clientId) {
    throw new ConfigError(`portal configuration invalid: ${problems.join(', ')}`);
  }
  const operations = Object.fromEntries(
    operationsUrls.map(([key, value]) => [key, value === undefined ? '' : baseUrl(value)]),
  ) as unknown as OperationsApiUrls;
  return {
    issuer,
    clientId,
    clientSecret: nonEmpty(env.ROADFIX_PORTAL_OIDC_CLIENT_SECRET),
    requestedAcrValues: nonEmpty(env.ROADFIX_PORTAL_OIDC_ACR_VALUES),
    mfa: { acrValues, amrValues },
    portalUrl,
    sessionSecret,
    commonApiUrl: baseUrl(commonApiUrl),
    campaignsApiUrl: baseUrl(campaignsApiUrl),
    dashboardApiUrl: baseUrl(dashboardApiUrl),
    operations,
    map: {
      styleUrl: styleUrl?.toString(),
      boundaryTiles:
        tilesUrl === undefined
          ? undefined
          : {
              url: tilesUrl.toString(),
              sourceLayer: nonEmpty(env.ROADFIX_MAP_BOUNDARY_SOURCE_LAYER) ?? 'geographic_unit',
              idProperty: nonEmpty(env.ROADFIX_MAP_BOUNDARY_ID_PROPERTY) ?? 'id',
            },
    },
  };
}
