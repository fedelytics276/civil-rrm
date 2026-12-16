import 'server-only';

import { createServiceClient, type CommonClient, type common } from '@roadfix/api-client';

import type { PortalConfig } from './config';

/** Client for the platform (common) service, authenticated with the user's access token. */
export function commonClient(config: PortalConfig, accessToken: string): CommonClient {
  return createServiceClient<common.paths>({ baseUrl: config.commonApiUrl, getAccessToken: () => accessToken });
}
