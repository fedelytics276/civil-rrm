// Portal sections (App Router route groups) and the roles that see them in navigation.
//
// This only decides what the portal shows. Every request to a service is authorised by that
// service (Requirement 17.1), so a user who reaches a page without the role still gets no data.
import type { Role } from '@roadfix/api-client';

export type SectionId = 'campaign' | 'authority' | 'operations';

export interface Section {
  id: SectionId;
  title: string;
  description: string;
  /** URL prefix served by the section's route group, e.g. `app/(campaign)/campaigns`. */
  href: `/${string}`;
  roles: readonly Role[];
}

export const SECTIONS: readonly Section[] = [
  {
    id: 'campaign',
    title: 'Campaign dashboard',
    description: 'National campaign metrics with drill-down to Province, Municipality and Urban or Rural areas.',
    href: '/campaigns',
    roles: ['war_room_operator', 'roads_manager', 'triage_officer', 'auditor', 'platform_administrator'],
  },
  {
    id: 'authority',
    title: 'Authority dashboard',
    description: 'Backlog, repair times, costs and Contractor performance for one Authority.',
    href: '/authority',
    roles: ['roads_manager', 'war_room_operator', 'auditor', 'platform_administrator'],
  },
  {
    id: 'operations',
    title: 'Operations',
    description: 'War Room queues, triage, planning and Work_Orders, and platform administration.',
    href: '/operations',
    roles: ['war_room_operator', 'triage_officer', 'roads_manager', 'platform_administrator'],
  },
];

/** Roles that may sign in to the portal. Public reporters use the reporter apps instead. */
export const PORTAL_ROLES: readonly Role[] = [
  'triage_officer',
  'roads_manager',
  'inspector',
  'contractor',
  'war_room_operator',
  'auditor',
  'platform_administrator',
  'drone_operator',
  'information_officer',
  'model_reviewer',
];

export function hasPortalRole(roles: readonly Role[]): boolean {
  return roles.some((role) => PORTAL_ROLES.includes(role));
}

/** The sections a user with `roles` sees, in navigation order. */
export function sectionsFor(roles: readonly Role[]): Section[] {
  return SECTIONS.filter((section) => section.roles.some((role) => roles.includes(role)));
}

/** The section that serves `pathname`, or `undefined` for pages outside every section. */
export function sectionForPath(pathname: string): Section | undefined {
  return SECTIONS.find((section) => pathname === section.href || pathname.startsWith(`${section.href}/`));
}

export function canOpen(roles: readonly Role[], section: Section): boolean {
  return section.roles.some((role) => roles.includes(role));
}

/**
 * A safe post-sign-in destination: a same-origin absolute path, never a protocol-relative or
 * external URL (prevents open redirects through `returnTo`).
 */
export function safeReturnTo(value: string | null | undefined): string {
  if (!value?.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) {
    return '/';
  }
  return value;
}
