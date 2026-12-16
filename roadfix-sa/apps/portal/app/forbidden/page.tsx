import type { Metadata } from 'next';
import Link from 'next/link';

import { Alert } from '@roadfix/ui';

export const metadata: Metadata = { title: 'Access limited' };

export default function ForbiddenPage() {
  return (
    <main id="main" className="sign-in">
      <h1>Access limited</h1>
      <Alert tone="error" title="Your role does not include this section">
        Ask your Platform_Administrator if you need access.
      </Alert>
      <p>
        <Link href="/">Back to the portal home</Link>
      </p>
    </main>
  );
}
