// Navigation gate for the portal sections. Signed-out users are sent to sign-in and users without
// a section role to /forbidden. The services still authorise every API call (Requirement 17.1).
import { NextResponse, type NextRequest } from 'next/server';

import { loadConfig } from './lib/config';
import { canOpen, sectionForPath } from './lib/navigation';
import { openSession, SESSION_COOKIE } from './lib/session';

export async function proxy(request: NextRequest): Promise<NextResponse> {
  const { pathname, search } = request.nextUrl;
  const session = await openSession(request.cookies.get(SESSION_COOKIE)?.value, loadConfig().sessionSecret);
  if (!session) {
    const signIn = request.nextUrl.clone();
    signIn.pathname = '/sign-in';
    signIn.search = `?returnTo=${encodeURIComponent(pathname + search)}`;
    const response = NextResponse.redirect(signIn);
    response.cookies.delete(SESSION_COOKIE);
    return response;
  }
  const section = sectionForPath(pathname);
  if (section && !canOpen(session.roles, section)) {
    const forbidden = request.nextUrl.clone();
    forbidden.pathname = '/forbidden';
    forbidden.search = '';
    return NextResponse.redirect(forbidden);
  }
  return NextResponse.next();
}

export const config = {
  // Everything except sign-in, the OIDC routes, the forbidden page and static assets.
  matcher: ['/((?!sign-in|auth/|forbidden|_next/static|_next/image|favicon.ico).*)'],
};
