import type { Metadata } from 'next';

import { Alert } from '@roadfix/ui';

import { isSignInError, SIGN_IN_ERROR_MESSAGES } from '../../lib/admission';
import { safeReturnTo } from '../../lib/navigation';

export const metadata: Metadata = { title: 'Sign in' };

interface SignInPageProps {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}

function first(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export default async function SignInPage({ searchParams }: SignInPageProps) {
  const params = await searchParams;
  const error = first(params.error);
  const returnTo = safeReturnTo(first(params.returnTo));
  return (
    <main id="main" className="sign-in">
      <h1>Sign in to the RoadFix SA portal</h1>
      <p>
        You sign in with your government account. Every portal role requires multi-factor authentication, so have
        your authenticator ready.
      </p>
      {isSignInError(error) ? (
        <Alert tone="error" title="Sign-in refused">
          {SIGN_IN_ERROR_MESSAGES[error]}
        </Alert>
      ) : null}
      {/* A plain link: the route handler starts the OIDC flow with a full-page redirect. */}
      <a className="sign-in__button" href={`/auth/sign-in?returnTo=${encodeURIComponent(returnTo)}`}>
        Sign in
      </a>
    </main>
  );
}
