// OIDC authorization code flow with PKCE against Keycloak (openid-client).
import * as client from 'openid-client';

import type { PortalConfig } from './config';

let discovered: { key: string; configuration: Promise<client.Configuration> } | undefined;

/** Discovery result for the configured issuer and client, cached for the process. */
export function oidcConfiguration(config: PortalConfig): Promise<client.Configuration> {
  const key = `${config.issuer.href}|${config.clientId}`;
  if (discovered?.key !== key) {
    const authentication = config.clientSecret ? client.ClientSecretPost(config.clientSecret) : client.None();
    // Plain-HTTP issuers (a local Keycloak) are allowed only outside production.
    const insecure = config.issuer.protocol === 'http:' && process.env.NODE_ENV !== 'production';
    const configuration = client.discovery(
      config.issuer,
      config.clientId,
      undefined,
      authentication,
      // eslint-disable-next-line @typescript-eslint/no-deprecated -- marked deprecated only as a warning; development use
      insecure ? { execute: [client.allowInsecureRequests] } : undefined,
    );
    // Do not cache a failed discovery (Keycloak briefly unavailable).
    configuration.catch(() => {
      if (discovered?.key === key) {
        discovered = undefined;
      }
    });
    discovered = { key, configuration };
  }
  return discovered.configuration;
}

export function callbackUrl(config: PortalConfig): string {
  return new URL('/auth/callback', config.portalUrl).href;
}

export interface AuthorizationRequest {
  url: URL;
  state: string;
  nonce: string;
  codeVerifier: string;
}

export async function authorizationRequest(config: PortalConfig): Promise<AuthorizationRequest> {
  const configuration = await oidcConfiguration(config);
  const codeVerifier = client.randomPKCECodeVerifier();
  const state = client.randomState();
  const nonce = client.randomNonce();
  const parameters: Record<string, string> = {
    redirect_uri: callbackUrl(config),
    scope: 'openid',
    response_type: 'code',
    code_challenge: await client.calculatePKCECodeChallenge(codeVerifier),
    code_challenge_method: 'S256',
    state,
    nonce,
  };
  if (config.requestedAcrValues) {
    parameters.acr_values = config.requestedAcrValues;
  }
  return { url: client.buildAuthorizationUrl(configuration, parameters), state, nonce, codeVerifier };
}

export interface CompletedSignIn {
  accessToken: string;
  /** Seconds since the epoch. */
  expiresAt: number;
  idTokenClaims: Record<string, unknown>;
}

/** Exchange the authorization code; openid-client verifies state, nonce, PKCE and the ID token. */
export async function completeSignIn(
  config: PortalConfig,
  currentUrl: URL,
  checks: { state: string; nonce: string; codeVerifier: string },
): Promise<CompletedSignIn> {
  const configuration = await oidcConfiguration(config);
  // The proxy in front of the portal may change the host; verify against the registered redirect URI.
  const callback = new URL(callbackUrl(config));
  callback.search = currentUrl.search;
  const tokens = await client.authorizationCodeGrant(configuration, callback, {
    pkceCodeVerifier: checks.codeVerifier,
    expectedState: checks.state,
    expectedNonce: checks.nonce,
    idTokenExpected: true,
  });
  const claims = tokens.claims();
  if (!claims) {
    throw new Error('token response has no ID token');
  }
  const expiresIn = tokens.expiresIn() ?? 300;
  return {
    accessToken: tokens.access_token,
    expiresAt: Math.floor(Date.now() / 1000) + expiresIn,
    idTokenClaims: { ...claims },
  };
}

export async function endSessionUrl(config: PortalConfig): Promise<URL | undefined> {
  const configuration = await oidcConfiguration(config);
  if (!configuration.serverMetadata().end_session_endpoint) {
    return undefined;
  }
  return client.buildEndSessionUrl(configuration, {
    client_id: config.clientId,
    post_logout_redirect_uri: new URL('/sign-in', config.portalUrl).href,
  });
}
