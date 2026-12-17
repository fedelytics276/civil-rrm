// Browser calls to the portal's own route handlers, shared by the dashboards. The handlers add the
// access token on the server; the browser only ever talks to the portal origin.
import type { z } from 'zod';

import type { Failure } from './failures';

export type Outcome<T> = { ok: true; value: T } | { ok: false; failure: Failure } | { ok: false; aborted: true };

export const SESSION_ENDED: Failure = {
  status: 401,
  message: 'Your session has ended. Sign in again to continue.',
  fieldErrors: [],
};

export function isJson(response: Response): boolean {
  return response.headers.get('Content-Type')?.includes('application/json') ?? false;
}

/** The Failure a route handler answered with; a non-JSON answer means the sign-in redirect. */
export async function failureOf(response: Response): Promise<Failure> {
  if (!isJson(response)) {
    return SESSION_ENDED;
  }
  const body: unknown = await response.json().catch(() => null);
  if (typeof body === 'object' && body !== null && 'message' in body && typeof body.message === 'string') {
    const fieldErrors = 'fieldErrors' in body && Array.isArray(body.fieldErrors) ? body.fieldErrors.filter((e): e is string => typeof e === 'string') : [];
    return { status: response.status, message: body.message, fieldErrors };
  }
  return { status: response.status, message: 'The request failed.', fieldErrors: [] };
}

export function unreachable(): Failure {
  return { status: 0, message: 'The portal could not be reached. Check the network connection and retry.', fieldErrors: [] };
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
}

/**
 * GET a route handler that answers `{ view }`, validating the view with `schema`. `unreadable` is
 * the message shown when the body does not match.
 */
export async function requestView<S extends z.ZodType>(
  url: string,
  schema: S,
  signal: AbortSignal,
  unreadable: string,
): Promise<Outcome<z.output<S>>> {
  try {
    const response = await fetch(url, { signal, cache: 'no-store', headers: { Accept: 'application/json' } });
    if (!response.ok || !isJson(response)) {
      return { ok: false, failure: response.ok ? SESSION_ENDED : await failureOf(response) };
    }
    const body: unknown = await response.json();
    const view = schema.safeParse(typeof body === 'object' && body !== null && 'view' in body ? body.view : undefined);
    return view.success ? { ok: true, value: view.data } : { ok: false, failure: { status: 502, message: unreadable, fieldErrors: [] } };
  } catch (error) {
    return isAbort(error) ? { ok: false, aborted: true } : { ok: false, failure: unreachable() };
  }
}

/**
 * GET a route handler that answers a file and save it in the browser. `contentType` is the
 * expected type prefix; anything else is the route's Failure (or the sign-in redirect).
 */
export async function downloadFile(url: string, contentType: string, fallbackName: string): Promise<Failure | null> {
  try {
    const response = await fetch(url, { cache: 'no-store' });
    const type = response.headers.get('Content-Type') ?? '';
    if (!response.ok || !type.startsWith(contentType)) {
      return response.ok ? SESSION_ENDED : await failureOf(response);
    }
    const filename = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') ?? '')?.[1] ?? fallbackName;
    const href = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = href;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    // Revoking at once can cancel the download in some browsers.
    setTimeout(() => {
      URL.revokeObjectURL(href);
    }, 30_000);
    return null;
  } catch {
    return unreachable();
  }
}
