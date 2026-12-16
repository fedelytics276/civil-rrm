import Link from 'next/link';
import type { ReactNode } from 'react';

import type { Role } from '@roadfix/api-client';

import { sectionsFor, type SectionId } from '../lib/navigation';

const ROLE_LABELS: Record<Role, string> = {
  public_reporter: 'Public reporter',
  triage_officer: 'Triage_Officer',
  roads_manager: 'Roads_Manager',
  inspector: 'Inspector',
  contractor: 'Contractor',
  war_room_operator: 'War_Room_Operator',
  auditor: 'Auditor',
  platform_administrator: 'Platform_Administrator',
  drone_operator: 'Drone_Operator',
  information_officer: 'Information_Officer',
  model_reviewer: 'Model_Reviewer',
};

export function roleLabel(role: Role): string {
  return ROLE_LABELS[role];
}

export interface PortalShellProps {
  roles: readonly Role[];
  /** The section being shown, highlighted in the navigation. */
  current?: SectionId;
  children: ReactNode;
}

/** Header, role-based navigation and sign-out around every signed-in page. */
export function PortalShell({ roles, current, children }: PortalShellProps) {
  const sections = sectionsFor(roles);
  return (
    <>
      <a className="skip-link" href="#main">
        Skip to main content
      </a>
      <header className="portal-header">
        <Link className="portal-header__brand" href="/">
          RoadFix SA
        </Link>
        <nav className="portal-nav" aria-label="Portal sections">
          <ul>
            {sections.map((section) => (
              <li key={section.id}>
                <Link href={section.href} {...(section.id === current ? { 'aria-current': 'page' as const } : {})}>
                  {section.title}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <form action="/auth/sign-out" method="post">
          <span className="portal-header__roles">{roles.map(roleLabel).join(', ')}</span>{' '}
          <button type="submit">Sign out</button>
        </form>
      </header>
      <main id="main" className="portal-main">
        {children}
      </main>
    </>
  );
}
