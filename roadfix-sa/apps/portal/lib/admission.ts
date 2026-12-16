// Whether a completed OIDC sign-in may open a portal session (Requirements 17.1 and 17.4).
import type { PrincipalView } from '@roadfix/api-client';

import { passedMfa, type MfaSettings } from './mfa';
import { hasPortalRole } from './navigation';

export type SignInError = 'mfa_required' | 'no_portal_role' | 'sign_in_failed';

export type Admission = { admitted: true } | { admitted: false; error: SignInError };

/**
 * Every portal role requires MFA, so the ID token must prove MFA through `acr` or `amr`, and the
 * services must agree (`mfa` on `GET /auth/me`, which already refuses staff tokens without it).
 */
export function admit(idTokenClaims: Readonly<Record<string, unknown>>, principal: PrincipalView, mfa: MfaSettings): Admission {
  if (!passedMfa(idTokenClaims, mfa) || (principal.requires_mfa && !principal.mfa)) {
    return { admitted: false, error: 'mfa_required' };
  }
  if (!hasPortalRole(principal.roles)) {
    return { admitted: false, error: 'no_portal_role' };
  }
  if (idTokenClaims.sub !== principal.subject) {
    return { admitted: false, error: 'sign_in_failed' };
  }
  return { admitted: true };
}

export const SIGN_IN_ERROR_MESSAGES: Record<SignInError, string> = {
  mfa_required:
    'Multi-factor authentication is required for every portal role. Sign in again and complete the second step.',
  no_portal_role:
    'Your account has no portal role. Public reporters use the RoadFix SA app or lite web site. Ask your Platform_Administrator for access.',
  sign_in_failed: 'Sign-in could not be completed. Try again.',
};

export function isSignInError(value: string | undefined): value is SignInError {
  return value !== undefined && Object.hasOwn(SIGN_IN_ERROR_MESSAGES, value);
}
