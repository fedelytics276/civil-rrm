import type { Metadata } from 'next';

import { Alert } from '@roadfix/ui';

export const metadata: Metadata = { title: 'Authority dashboard' };

// Placeholder: the Authority_Dashboard is built in task 13.3.
export default function AuthorityPage() {
  return (
    <>
      <h1>Authority dashboard</h1>
      <Alert title="Coming next">
        Open Incidents per Severity, repair times, SLA compliance, budget and Spend, and Contractor performance
        appear here.
      </Alert>
    </>
  );
}
