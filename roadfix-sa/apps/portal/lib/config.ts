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
}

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

export function loadConfig(env: Env = process.env): PortalConfig {
  const problems: string[] = [];
  const issuer = url(env, 'ROADFIX_OIDC_ISSUER', problems);
  const portalUrl = url(env, 'ROADFIX_PORTAL_URL', problems);
  const commonApiUrl = url(env, 'ROADFIX_API_COMMON_URL', problems);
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
  if (problems.length > 0 || !issuer || !portalUrl || !commonApiUrl || !clientId) {
    throw new ConfigError(`portal configuration invalid: ${problems.join(', ')}`);
  }
  return {
    issuer,
    clientId,
    clientSecret: nonEmpty(env.ROADFIX_PORTAL_OIDC_CLIENT_SECRET),
    requestedAcrValues: nonEmpty(env.ROADFIX_PORTAL_OIDC_ACR_VALUES),
    mfa: { acrValues, amrValues },
    portalUrl,
    sessionSecret,
    commonApiUrl: commonApiUrl.toString().replace(/\/$/, ''),
  };
}
