import { describe, expect, test } from 'vitest';

import { ApiError, ResponseValidationError, createServiceClient, fetchPrincipal } from './client.js';
import type { common } from './generated/index.js';

const PRINCIPAL = {
  subject: 'user-1',
  roles: ['roads_manager'],
  bindings: [{ role: 'roads_manager', authority_id: 'nmb-metro', contractor_id: null }],
  mfa: true,
  requires_mfa: true,
};

/** A fetch that answers every request with `body` and remembers the requests it saw. */
function respondWith(status: number, body: unknown) {
  const requests: Request[] = [];
  const fetch: typeof globalThis.fetch = (input, init) => {
    requests.push(new Request(input, init));
    return Promise.resolve(
      new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
    );
  };
  return { fetch, requests };
}

function commonClient(fetch: typeof globalThis.fetch, token?: string) {
  return createServiceClient<common.paths>({
    baseUrl: 'https://api.test/common',
    fetch,
    ...(token === undefined ? {} : { getAccessToken: () => token }),
  });
}

describe('fetchPrincipal', () => {
  test('sends the bearer token and returns the validated principal', async () => {
    const { fetch, requests } = respondWith(200, { ...PRINCIPAL, unexpected: 'stripped' });

    const principal = await fetchPrincipal(commonClient(fetch, 'token-abc'));

    expect(principal).toEqual(PRINCIPAL);
    expect(requests[0]?.url).toBe('https://api.test/common/auth/me');
    expect(requests[0]?.headers.get('Authorization')).toBe('Bearer token-abc');
  });

  test('sends no Authorization header without a token source', async () => {
    const { fetch, requests } = respondWith(200, PRINCIPAL);

    await fetchPrincipal(commonClient(fetch));

    expect(requests[0]?.headers.has('Authorization')).toBe(false);
  });

  test('rejects a 2xx body that does not match the validator', async () => {
    const { fetch } = respondWith(200, { ...PRINCIPAL, roles: ['mayor'] });

    const failure = fetchPrincipal(commonClient(fetch, 't'));

    await expect(failure).rejects.toBeInstanceOf(ResponseValidationError);
    await expect(failure).rejects.toMatchObject({ context: 'GET /auth/me' });
  });

  test('turns an error status into ApiError with the service detail', async () => {
    const { fetch } = respondWith(401, { detail: 'authentication required' });

    const failure = fetchPrincipal(commonClient(fetch, 't'));

    await expect(failure).rejects.toBeInstanceOf(ApiError);
    await expect(failure).rejects.toMatchObject({ status: 401, detail: 'authentication required', fieldErrors: [] });
  });

  test('maps a 422 validation body to per-field errors', async () => {
    const { fetch } = respondWith(422, {
      detail: [{ loc: ['body', 'severity'], msg: 'Field required', type: 'missing' }],
    });

    await expect(fetchPrincipal(commonClient(fetch, 't'))).rejects.toMatchObject({
      status: 422,
      fieldErrors: [{ field: 'severity', message: 'Field required' }],
    });
  });
});
