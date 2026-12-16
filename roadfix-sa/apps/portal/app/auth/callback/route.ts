// OIDC redirect target: exchanges the code, checks MFA and portal roles, opens the session.
import { NextResponse, type NextRequest } from 'next/server';

import { fetchPrincipal } from '@roadfix/api-client';

import { admit, type SignInError } from '../../../lib/admission';
import { commonClient } from '../../../lib/api';
import { loadConfig, type PortalConfig } from '../../../lib/config';
import { completeSignIn } from '../../../lib/oidc';
import { cookieOptions, openSignIn, sealSession, SESSION_COOKIE, SIGN_IN_COOKIE } from '../../../lib/session';

export const dynamic = 'force-dynamic';

function refuse(config: PortalConfig, error: SignInError): NextResponse {
  const response = NextResponse.redirect(new URL(`/sign-in?error=${error}`, config.portalUrl));
  response.cookies.delete(SIGN_IN_COOKIE);
  response.cookies.delete(SESSION_COOKIE);
  return response;
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  const config = loadConfig();
  const transaction = await openSignIn(request.cookies.get(SIGN_IN_COOKIE)?.value, config.sessionSecret);
  if (!transaction) {
    return refuse(config, 'sign_in_failed');
  }
  try {
    const signIn = await completeSignIn(config, new URL(request.url), transaction);
    // Roles come from the services, which are the authority on role bindings (Requirement 17.9).
    const principal = await fetchPrincipal(commonClient(config, signIn.accessToken));
    const admission = admit(signIn.idTokenClaims, principal, config.mfa);
    if (!admission.admitted) {
      return refuse(config, admission.error);
    }
    const response = NextResponse.redirect(new URL(transaction.returnTo, config.portalUrl));
    response.cookies.delete(SIGN_IN_COOKIE);
    response.cookies.set(
      SESSION_COOKIE,
      await sealSession(
        {
          subject: principal.subject,
          roles: principal.roles,
          bindings: principal.bindings,
          accessToken: signIn.accessToken,
          expiresAt: signIn.expiresAt,
        },
        config.sessionSecret,
      ),
      cookieOptions(signIn.expiresAt - Math.floor(Date.now() / 1000)),
    );
    return response;
  } catch (error) {
    console.error('sign-in: callback failed', error);
    return refuse(config, 'sign_in_failed');
  }
}
