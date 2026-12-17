// GET /authority/data/{authorityId}?year=: the Authority_Dashboard for the browser (Requirements
// 15.1-15.6). Adds the user's access token on the server and forwards to the dashboard aggregation
// service, which denies Authorities outside the user's access (15.5); answers `{ view }` or a Failure.
import { isAuthorityId, parseFinancialYear } from '../../../../../lib/authority-dashboard';
import { loadAuthorityDashboard } from '../../../../../lib/authority-data';
import { loadConfig } from '../../../../../lib/config';
import { sectionSessionForApi } from '../../../../../lib/server-session';

export const dynamic = 'force-dynamic';

const NO_STORE = { 'Cache-Control': 'no-store' };

export async function GET(request: Request, { params }: { params: Promise<{ authorityId: string }> }): Promise<Response> {
  const gate = await sectionSessionForApi('authority');
  if ('response' in gate) {
    return gate.response;
  }
  const { authorityId } = await params;
  if (!isAuthorityId(authorityId)) {
    return Response.json({ status: 404, message: 'The Authority was not found.', fieldErrors: [] }, { status: 404, headers: NO_STORE });
  }
  const year = new URL(request.url).searchParams.get('year');
  const financialYear = parseFinancialYear(year);
  if (year !== null && financialYear === null) {
    return Response.json(
      { status: 422, message: 'The financial year was not accepted.', fieldErrors: ['year: a start year from 2000 to 2100'] },
      { status: 422, headers: NO_STORE },
    );
  }
  const result = await loadAuthorityDashboard(loadConfig(), gate.session.accessToken, authorityId, financialYear);
  if (!result.ok) {
    const { status, message, fieldErrors } = result;
    return Response.json({ status, message, fieldErrors }, { status, headers: NO_STORE });
  }
  return Response.json({ view: result.view }, { headers: NO_STORE });
}
