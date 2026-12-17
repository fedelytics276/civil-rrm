import 'server-only';
import {
  fetchAuthorityDashboard,
  fetchDashboardAuthorities,
  type AuthorityDashboardView,
  type AuthorityOption,
} from '@roadfix/api-client';

import { dashboardClient } from './api';
import type { Result } from './campaign-metrics';
import type { PortalConfig } from './config';
import { describeFailure } from './failures';

// Server-side reads behind the Authority_Dashboard page and its route handler. The user's access
// token is added here, so the browser never sees it; the service decides which Authorities the
// user may open and denies the rest (15.5).

export async function loadAuthorityOptions(config: PortalConfig, accessToken: string): Promise<Result<{ authorities: AuthorityOption[] }>> {
  try {
    return { ok: true, authorities: await fetchDashboardAuthorities(dashboardClient(config, accessToken)) };
  } catch (error) {
    return { ok: false, ...describeFailure(error, 'authorities') };
  }
}

export async function loadAuthorityDashboard(
  config: PortalConfig,
  accessToken: string,
  authorityId: string,
  financialYear: number | null,
): Promise<Result<{ view: AuthorityDashboardView }>> {
  try {
    const view = await fetchAuthorityDashboard(
      dashboardClient(config, accessToken),
      authorityId,
      financialYear === null ? {} : { financial_year: financialYear },
    );
    return { ok: true, view };
  } catch (error) {
    return { ok: false, ...describeFailure(error, 'authority') };
  }
}
