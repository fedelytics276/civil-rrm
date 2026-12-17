import 'server-only';

import { cookies } from 'next/headers';
import { redirect } from 'next/navigation';

import { loadConfig } from './config';
import { canOpen, OPERATIONS_PAGES, SECTIONS, type OperationsPage, type OperationsPageId, type Section, type SectionId } from './navigation';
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
 * Gate for a section's route handlers: the session, or a JSON error response (401 signed out,
 * 403 without one of the section's roles) instead of the redirects pages use.
 */
export async function sectionSessionForApi(id: SectionId): Promise<{ session: Session } | { response: Response }> {
  const section = SECTIONS.find((candidate) => candidate.id === id);
  const session = await getSession();
  if (!session) {
    return { response: Response.json({ status: 401, message: 'Your session has ended. Sign in again.', fieldErrors: [] }, { status: 401 }) };
  }
  if (!section || !canOpen(session.roles, section)) {
    return { response: Response.json({ status: 403, message: 'You do not have access to this section.', fieldErrors: [] }, { status: 403 }) };
  }
  return { session };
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

function operationsPage(id: OperationsPageId): OperationsPage {
  const page = OPERATIONS_PAGES.find((candidate) => candidate.id === id);
  if (!page) {
    throw new Error(`unknown operations page ${id}`);
  }
  return page;
}

function mayOpen(session: Session, page: OperationsPage): boolean {
  return page.roles.some((role) => session.roles.includes(role));
}

/** Gate for an operations page: like `requireSection`, limited to the page's roles. */
export async function requireOperationsPage(id: OperationsPageId): Promise<{ session: Session; page: OperationsPage }> {
  const page = operationsPage(id);
  const session = await requireSession(page.href);
  if (!mayOpen(session, page)) {
    redirect('/forbidden');
  }
  return { session, page };
}

/** The 401 or 403 problem of a Server Action or route handler of an operations page, if any. */
export type OperationsGate = { session: Session } | { status: 401 | 403; message: string };

/** Gate for the Server Actions and route handlers of an operations page (no redirects). */
export async function operationsSession(id: OperationsPageId): Promise<OperationsGate> {
  const page = operationsPage(id);
  const session = await getSession();
  if (!session) {
    return { status: 401, message: 'Your session has ended. Sign in again.' };
  }
  if (!mayOpen(session, page)) {
    return { status: 403, message: 'You do not have access to this page.' };
  }
  return { session };
}
