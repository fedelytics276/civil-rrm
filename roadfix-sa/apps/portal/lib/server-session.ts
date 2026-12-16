import 'server-only';

import { cookies } from 'next/headers';
import { redirect } from 'next/navigation';

import { loadConfig } from './config';
import { canOpen, SECTIONS, type Section, type SectionId } from './navigation';
import { openSession, SESSION_COOKIE, type Session } from './session';

/** The signed-in session of the current request, or `undefined`. */
export async function getSession(): Promise<Session | undefined> {
  const store = await cookies();
  return openSession(store.get(SESSION_COOKIE)?.value, loadConfig().sessionSecret);
}

/** The session, or a redirect to sign-in that returns to `returnTo` afterwards. */
export async function requireSession(returnTo: string): Promise<Session> {
  const session = await getSession();
  if (!session) {
    redirect(`/sign-in?returnTo=${encodeURIComponent(returnTo)}`);
  }
  return session;
}

/**
 * Route-group gate used by each group's layout, in addition to the proxy: signed out users go to
 * sign-in and users without one of the section's roles go to /forbidden.
 */
export async function requireSection(id: SectionId): Promise<{ session: Session; section: Section }> {
  const section = SECTIONS.find((candidate) => candidate.id === id);
  if (!section) {
    throw new Error(`unknown portal section ${id}`);
  }
  const session = await requireSession(section.href);
  if (!canOpen(session.roles, section)) {
    redirect('/forbidden');
  }
  return { session, section };
}
