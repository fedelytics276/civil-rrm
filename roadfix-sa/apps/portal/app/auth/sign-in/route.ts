// Starts the OIDC authorization code flow with PKCE; Keycloak runs password + MFA.
import { NextResponse, type NextRequest } from 'next/server';

import { loadConfig } from '../../../lib/config';
import { safeReturnTo } from '../../../lib/navigation';
import { authorizationRequest } from '../../../lib/oidc';
import { cookieOptions, sealSignIn, SIGN_IN_COOKIE, SIGN_IN_TTL_SECONDS } from '../../../lib/session';

export const dynamic = 'force-dynamic';

export async function GET(request: NextRequest): Promise<NextResponse> {
  const config = loadConfig();
  const returnTo = safeReturnTo(request.nextUrl.searchParams.get('returnTo'));
  try {
    const { url, state, nonce, codeVerifier } = await authorizationRequest(config);
    const response = NextResponse.redirect(url);
    response.cookies.set(
      SIGN_IN_COOKIE,
      await sealSignIn({ state, nonce, codeVerifier, returnTo }, config.sessionSecret),
      cookieOptions(SIGN_IN_TTL_SECONDS),
    );
    return response;
  } catch (error) {
    console.error('sign-in: could not start the OIDC flow', error);
    return NextResponse.redirect(new URL('/sign-in?error=sign_in_failed', config.portalUrl));
  }
}
