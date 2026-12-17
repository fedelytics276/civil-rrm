import type { Metadata } from 'next';
import { Alert } from '@roadfix/ui';

import { defaultAuthorityId, parseAuthoritySelection } from '../../../lib/authority-dashboard';
import { loadAuthorityDashboard, loadAuthorityOptions } from '../../../lib/authority-data';
import { loadConfig } from '../../../lib/config';
import { requireSection } from '../../../lib/server-session';
import { AuthorityDashboard } from './_components/authority-dashboard';

export const metadata: Metadata = { title: 'Authority dashboard' };

/**
 * Authority_Dashboard (Requirement 15). A Roads_Manager sees their own Authority; War_Room
 * Operators, Auditors and Platform_Administrators choose any Authority. The first selection, from
 * the address (`?authority=&year=`), is rendered on the server; later selections load in the
 * browser through `/authority/data/{authority}`.
 */
export default async function AuthorityPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { session } = await requireSection('authority');
  const config = loadConfig();
  const requested = parseAuthoritySelection(await searchParams);
  const list = await loadAuthorityOptions(config, session.accessToken);
  if (!list.ok) {
    return (
      <>
        <h1>Authority dashboard</h1>
        <Alert tone="error" title={list.message} action={<a href="/authority">Retry</a>} />
      </>
    );
  }
  // An Authority named in the address is requested as named: the service denies one outside the
  // user's access and the page shows that error (15.5).
  const authorityId = requested.authorityId ?? defaultAuthorityId(list.authorities, session.bindings);
  if (authorityId === null) {
    return (
      <>
        <h1>Authority dashboard</h1>
        <Alert title="No Authority to show">No Authority dashboard is available to your account.</Alert>
      </>
    );
  }
  const selection = { authorityId, financialYear: requested.financialYear };
  const result = await loadAuthorityDashboard(config, session.accessToken, authorityId, selection.financialYear);
  return (
    <AuthorityDashboard
      authorities={list.authorities}
      initial={{
        selection,
        view: result.ok ? result.view : null,
        failure: result.ok ? null : { status: result.status, message: result.message, fieldErrors: result.fieldErrors },
      }}
    />
  );
}
