import type { ReactNode } from 'react';

import { PortalShell } from '../../components/portal-shell';
import { requireSection } from '../../lib/server-session';

export default async function AuthorityLayout({ children }: { children: ReactNode }) {
  const { session } = await requireSection('authority');
  return (
    <PortalShell roles={session.roles} current="authority">
      {children}
    </PortalShell>
  );
}
