import type { ReactNode } from 'react';

import { PortalShell } from '../../components/portal-shell';
import { requireSection } from '../../lib/server-session';

export default async function OperationsLayout({ children }: { children: ReactNode }) {
  const { session } = await requireSection('operations');
  return (
    <PortalShell roles={session.roles} current="operations">
      {children}
    </PortalShell>
  );
}
