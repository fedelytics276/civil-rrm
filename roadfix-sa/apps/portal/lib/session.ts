// Encrypted cookie payloads: the signed-in session and the short-lived sign-in transaction.
//
// Both are JWE (`dir` + A256GCM) with a key derived from ROADFIX_PORTAL_SESSION_SECRET, so the
// browser can neither read the access token nor forge roles. Cookies are httpOnly, Secure and
// SameSite=Lax (see `cookieOptions`).
import { EncryptJWT, jwtDecrypt } from 'jose';
import { z } from 'zod';

import { RoleBindingViewSchema, RoleSchema } from '@roadfix/api-client';

export const SESSION_COOKIE = 'roadfix_session';
export const SIGN_IN_COOKIE = 'roadfix_sign_in';
/** The sign-in transaction must complete within 10 minutes. */
export const SIGN_IN_TTL_SECONDS = 600;

const SessionSchema = z.object({
  subject: z.string().min(1),
  roles: z.array(RoleSchema),
  bindings: z.array(RoleBindingViewSchema),
  /** OIDC access token presented to the services as a bearer token. */
  accessToken: z.string().min(1),
  /** Seconds since the epoch; the session ends when the access token expires. */
  expiresAt: z.number().int().positive(),
});

export type Session = z.infer<typeof SessionSchema>;

const SignInSchema = z.object({
  state: z.string().min(1),
  nonce: z.string().min(1),
  codeVerifier: z.string().min(1),
  returnTo: z.string().startsWith('/'),
});

export type SignInTransaction = z.infer<typeof SignInSchema>;

async function keyFrom(secret: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(secret)));
}

async function seal(payload: Record<string, unknown>, secret: string, expiresAt: number, purpose: string): Promise<string> {
  return new EncryptJWT({ ...payload })
    .setProtectedHeader({ alg: 'dir', enc: 'A256GCM', typ: purpose })
    .setIssuedAt()
    .setExpirationTime(expiresAt)
    .encrypt(await keyFrom(secret));
}

async function open<T>(token: string | undefined, secret: string, purpose: string, schema: z.ZodType<T>): Promise<T | undefined> {
  if (!token) {
    return undefined;
  }
  try {
    const { payload, protectedHeader } = await jwtDecrypt(token, await keyFrom(secret), {
      keyManagementAlgorithms: ['dir'],
      contentEncryptionAlgorithms: ['A256GCM'],
    });
    if (protectedHeader.typ !== purpose) {
      return undefined;
    }
    const parsed = schema.safeParse(payload);
    return parsed.success ? parsed.data : undefined;
  } catch {
    // Tampered, expired, or sealed with another secret: treat as signed out.
    return undefined;
  }
}

export function sealSession(session: Session, secret: string): Promise<string> {
  return seal(session, secret, session.expiresAt, 'roadfix-session');
}

/** The session in `token`, or `undefined` if it is missing, tampered with or expired. */
export function openSession(token: string | undefined, secret: string): Promise<Session | undefined> {
  return open(token, secret, 'roadfix-session', SessionSchema);
}

export function sealSignIn(transaction: SignInTransaction, secret: string, now = Date.now()): Promise<string> {
  return seal(transaction, secret, Math.floor(now / 1000) + SIGN_IN_TTL_SECONDS, 'roadfix-sign-in');
}

export function openSignIn(token: string | undefined, secret: string): Promise<SignInTransaction | undefined> {
  return open(token, secret, 'roadfix-sign-in', SignInSchema);
}

export function cookieOptions(maxAgeSeconds: number) {
  return {
    httpOnly: true,
    secure: process.env.NODE_ENV === 'production',
    sameSite: 'lax' as const,
    path: '/',
    maxAge: Math.max(0, Math.floor(maxAgeSeconds)),
  };
}
