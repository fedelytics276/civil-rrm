import Link from 'next/link';

import { Alert } from '@roadfix/ui';

import { PortalShell } from '../components/portal-shell';
import { sectionsFor } from '../lib/navigation';
import { requireSession } from '../lib/server-session';

export default async function HomePage() {
  const session = await requireSession('/');
  const sections = sectionsFor(session.roles);
  return (
    <PortalShell roles={session.roles}>
      <h1>RoadFix SA portal</h1>
      {sections.length === 0 ? (
        <Alert title="No portal sections for your role yet">
          Your role&apos;s pages are added in a later release. Contact your Platform_Administrator if you expected access.
        </Alert>
      ) : (
        <ul className="portal-card-list">
          {sections.map((section) => (
            <li key={section.id}>
              <h2>
                <Link href={section.href}>{section.title}</Link>
              </h2>
              <p>{section.description}</p>
            </li>
          ))}
        </ul>
      )}
    </PortalShell>
  );
}
