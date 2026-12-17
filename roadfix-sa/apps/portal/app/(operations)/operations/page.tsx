import type { Metadata } from 'next';
import Link from 'next/link';
import { Alert } from '@roadfix/ui';
import { operationsPagesFor } from '../../../lib/navigation';
import { requireSection } from '../../../lib/server-session';

export const metadata: Metadata = { title: 'Operations' };

/** The operations pages of the user's roles: War Room, triage, planning and administration. */
export default async function OperationsPage() {
  const { session } = await requireSection('operations');
  const pages = operationsPagesFor(session.roles);
  return (
    <>
      <h1>Operations</h1>
      {pages.length === 0 ? (
        <Alert title="No operations pages for your role">Contact your Platform_Administrator if you expected access.</Alert>
      ) : (
        <ul className="portal-card-list">
          {pages.map((page) => (
            <li key={page.id}>
              <h2>
                <Link href={page.href}>{page.title}</Link>
              </h2>
              <p>{page.description}</p>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
