import type { Metadata } from 'next';

import { Alert } from '@roadfix/ui';

export const metadata: Metadata = { title: 'Operations' };

// Placeholder: War Room, triage and administrator pages are built in task 13.4.
export default function OperationsPage() {
  return (
    <>
      <h1>Operations</h1>
      <Alert title="Coming next">
        The War_Room triage and escalation queues, ownership disputes, Campaign set-up, triage decisions, planning and
        Work_Orders, and platform administration appear here.
      </Alert>
    </>
  );
}
