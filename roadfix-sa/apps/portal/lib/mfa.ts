// Multi-factor authentication check on Keycloak ID token claims (Requirement 17.4).
//
// Mirrors `OidcTokenVerifier._passed_mfa` in services/common: Keycloak sets `acr` to the level of
// assurance reached by the step-up flow and, with the "Authentication Method Reference" mapper,
// `amr` to the methods used (e.g. ["pwd", "otp"]). Either proves MFA when it holds a configured value.

/** RFC 8176 / Keycloak method references that prove a second factor (same default as the services). */
export const DEFAULT_MFA_AMR_VALUES: readonly string[] = ['otp', 'mfa', 'hwk', 'webauthn'];

export interface MfaSettings {
  acrValues: readonly string[];
  amrValues: readonly string[];
}

export function passedMfa(claims: Readonly<Record<string, unknown>>, settings: MfaSettings): boolean {
  const { acr, amr } = claims;
  if (typeof acr === 'string' && settings.acrValues.includes(acr)) {
    return true;
  }
  const methods: unknown[] = typeof amr === 'string' ? [amr] : Array.isArray(amr) ? amr : [];
  return methods.some((method) => typeof method === 'string' && settings.amrValues.includes(method));
}
