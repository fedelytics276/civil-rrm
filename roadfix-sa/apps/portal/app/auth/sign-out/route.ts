// Ends the portal session and the Keycloak session. POST only, so a link cannot sign a user out.
import { NextResponse } from 'next/server';

import { loadConfig } from '../../../lib/config';
import { endSessionUrl } from '../../../lib/oidc';
import { SESSION_COOKIE } from '../../../lib/session';

export const dynamic = 'force-dynamic';

export async function POST(): Promise<NextResponse> {
  const config = loadConfig();
  let target = new URL('/sign-in', config.portalUrl);
  try {
    target = (await endSessionUrl(config)) ?? target;
  } catch (error) {
    console.error('sign-out: identity provider unavailable, signing out of the portal only', error);
  }
  // 303 so the browser follows with GET.
  const response = NextResponse.redirect(target, 303);
  response.cookies.delete(SESSION_COOKIE);
  return response;
}
