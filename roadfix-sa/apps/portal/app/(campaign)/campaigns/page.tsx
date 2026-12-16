import type { Metadata } from 'next';

import { Alert } from '@roadfix/ui';

export const metadata: Metadata = { title: 'Campaign dashboard' };

// Placeholder: the Campaign_Dashboard drill-down is built in task 13.2.
export default function CampaignsPage() {
  return (
    <>
      <h1>Campaign dashboard</h1>
      <Alert title="Coming next">
        Campaign selection and the National → Province → Municipality → Urban/Rural drill-down appear here.
      </Alert>
    </>
  );
}
