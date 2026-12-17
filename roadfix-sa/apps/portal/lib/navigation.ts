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

export type OperationsPageId =
  | 'war-room'
  | 'disputes'
  | 'campaigns'
  | 'triage'
  | 'planning'
  | 'budgets'
  | 'configuration'
  | 'users'
  | 'geojson';

export interface OperationsPage {
  id: OperationsPageId;
  title: string;
  description: string;
  href: `/operations/${string}`;
  roles: readonly Role[];
}

/**
 * Pages of the operations section, each gated to the roles whose work it holds. A user sees the
 * operations section when they hold the role of at least one page.
 */
export const OPERATIONS_PAGES: readonly OperationsPage[] = [
  {
    id: 'war-room',
    title: 'War Room queues',
    description: 'Unlocated, ambiguous ownership, no road match and routing-blocked Incidents, and escalations.',
    href: '/operations/war-room',
    roles: ['war_room_operator'],
  },
  {
    id: 'disputes',
    title: 'Ownership disputes',
    description: 'Resolve ownership disputes by reassigning the Incident or confirming the current Authority.',
    href: '/operations/disputes',
    roles: ['war_room_operator'],
  },
  {
    id: 'campaigns',
    title: 'Campaigns',
    description: 'Create Campaigns and confirm Authority participation.',
    href: '/operations/campaigns',
    roles: ['war_room_operator', 'roads_manager'],
  },
  {
    id: 'triage',
    title: 'Triage',
    description: 'Verify and grade, reject or merge received Incidents.',
    href: '/operations/triage',
    roles: ['triage_officer'],
  },
  {
    id: 'planning',
    title: 'Planning and Work_Orders',
    description: 'Ranked repair list, work packages and Work_Orders.',
    href: '/operations/planning',
    roles: ['roads_manager'],
  },
  {
    id: 'budgets',
    title: 'Budgets',
    description: 'Record the Budget_Allocation for a financial year and split it across Geographic_Units.',
    href: '/operations/budgets',
    roles: ['roads_manager'],
  },
  {
    id: 'configuration',
    title: 'Authority configuration',
    description: 'SLAs, merge distance, inspection sample rate, Warranty_Period and Risk_Score weights.',
    href: '/operations/configuration',
    roles: ['platform_administrator'],
  },
  {
    id: 'users',
    title: 'Users and roles',
    description: 'Assign, change and revoke user roles and Authorities.',
    href: '/operations/users',
    roles: ['platform_administrator'],
  },
  {
    id: 'geojson',
    title: 'GeoJSON import and export',
    description: 'Load and export the Road_Ownership_Map and Geographic_Unit boundaries.',
    href: '/operations/geojson',
    roles: ['platform_administrator'],
  },
];

/** The operations pages a user with `roles` sees, in navigation order. */
export function operationsPagesFor(roles: readonly Role[]): OperationsPage[] {
  return OPERATIONS_PAGES.filter((page) => page.roles.some((role) => roles.includes(role)));
}

/** The operations page that serves `pathname` (including its route handlers), if any. */
export function operationsPageForPath(pathname: string): OperationsPage | undefined {
  return OPERATIONS_PAGES.find((page) => pathname === page.href || pathname.startsWith(`${page.href}/`));
}

/** Whether a user with `roles` may open `pathname`: its section and, inside operations, its page. */
export function canOpenPath(roles: readonly Role[], pathname: string): boolean {
  const section = sectionForPath(pathname);
  if (section && !canOpen(roles, section)) {
    return false;
  }
  const page = operationsPageForPath(pathname);
  return page === undefined || page.roles.some((role) => roles.includes(role));
}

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
