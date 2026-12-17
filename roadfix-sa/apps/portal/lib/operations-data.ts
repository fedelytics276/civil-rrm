import 'server-only';
import { fetchDashboardAuthorities, type AuthorityOption } from '@roadfix/api-client';
import { dashboardClient } from './api';
import type { PortalConfig } from './config';
import type { Failure } from './failures';
import { describeReadFailure } from './operations-failures';
import type { Session } from './session';

// Server-side reads behind the operations pages. The user's access token is added here and never
// reaches the browser; each service decides what the user may see.

export type Loaded<T> = { ok: true; value: T } | { ok: false; failure: Failure };

/** Run `read`, describing a failure as a failed read of `noun`. */
export async function load<T>(noun: string, read: () => Promise<T>): Promise<Loaded<T>> {
  try {
    return { ok: true, value: await read() };
  } catch (error) {
    return { ok: false, failure: describeReadFailure(error, noun) };
  }
}

/** Authorities offered in selectors (every Authority for the War_Room and Platform_Administrator). */
export function loadAuthorities(config: PortalConfig, session: Session): Promise<Loaded<AuthorityOption[]>> {
  return load('the Authority list', () => fetchDashboardAuthorities(dashboardClient(config, session.accessToken)));
}

/** The Authorities a user holds `role` for, in binding order without repeats. */
export function boundAuthorities(session: Session, role: Session['roles'][number]): string[] {
  const ids = session.bindings.flatMap((b) => (b.role === role && b.authority_id !== null ? [b.authority_id] : []));
  return [...new Set(ids)];
}

/**
 * The Authority a page works on: the one in the address if the user holds `role` for it, else the
 * user's first. `undefined` when the user holds the role for no Authority.
 */
export function selectedAuthority(session: Session, role: Session['roles'][number], requested: string | undefined): string | undefined {
  const own = boundAuthorities(session, role);
  return requested !== undefined && own.includes(requested) ? requested : own[0];
}

/** The first value of a search parameter. */
export function param(value: string | string[] | undefined): string | undefined {
  const first = Array.isArray(value) ? value[0] : value;
  return first === undefined || first.trim() === '' ? undefined : first.trim();
}
