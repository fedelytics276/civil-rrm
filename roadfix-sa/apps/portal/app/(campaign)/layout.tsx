import type { ReactNode } from 'react';

import { PortalShell } from '../../components/portal-shell';
import { requireSection } from '../../lib/server-session';

export default async function CampaignLayout({ children }: { children: ReactNode }) {
  const { session } = await requireSection('campaign');
  return (
    <PortalShell roles={session.roles} current="campaign">
      {children}
    </PortalShell>
  );
}
