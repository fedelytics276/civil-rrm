import { describe, expect, test } from 'vitest';

import { openSession, openSignIn, sealSession, sealSignIn, type Session } from './session';

const SECRET = 'a-test-secret-of-at-least-32-characters!!';
const now = () => Math.floor(Date.now() / 1000);

function session(overrides: Partial<Session> = {}): Session {
  return {
    subject: 'user-1',
    roles: ['war_room_operator'],
    bindings: [{ role: 'war_room_operator', authority_id: null, contractor_id: null }],
    accessToken: 'access-token',
    expiresAt: now() + 300,
    ...overrides,
  };
}

describe('session cookie', () => {
  test('round-trips through seal and open', async () => {
    const original = session();

    expect(await openSession(await sealSession(original, SECRET), SECRET)).toEqual(original);
  });

  test('is opaque to the browser', async () => {
    const sealed = await sealSession(session(), SECRET);

    expect(sealed).not.toContain('access-token');
    expect(sealed.split('.')).toHaveLength(5); // compact JWE
  });

  test('is refused when missing, tampered with, sealed with another secret or expired', async () => {
    const sealed = await sealSession(session(), SECRET);
    const tampered = `${sealed.slice(0, -4)}AAAA`;

    expect(await openSession(undefined, SECRET)).toBeUndefined();
    expect(await openSession(tampered, SECRET)).toBeUndefined();
    expect(await openSession(sealed, `${SECRET}-other`)).toBeUndefined();
    expect(await openSession(await sealSession(session({ expiresAt: now() - 60 }), SECRET), SECRET)).toBeUndefined();
  });

  test('a sign-in transaction cookie cannot be used as a session', async () => {
    const transaction = await sealSignIn({ state: 's', nonce: 'n', codeVerifier: 'v', returnTo: '/' }, SECRET);

    expect(await openSession(transaction, SECRET)).toBeUndefined();
    expect(await openSignIn(transaction, SECRET)).toEqual({ state: 's', nonce: 'n', codeVerifier: 'v', returnTo: '/' });
  });
});
