// Display helpers of the operations pages. Pure functions only.
import type { RoutingTriageItem, TriageReason } from '@roadfix/api-client';

export const TRIAGE_REASON_LABELS: Record<TriageReason, string> = {
  unlocated: 'Unlocated',
  'ambiguous ownership': 'Ambiguous ownership',
  'no road match': 'No road match',
  'routing blocked': 'Routing blocked',
};

/** The reasons of the routing triage queue (unlocated Incidents have their own queue). */
export const ROUTING_TRIAGE_REASONS: readonly TriageReason[] = ['ambiguous ownership', 'no road match', 'routing blocked'];

function record(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined;
}

function metres(value: unknown): string {
  return typeof value === 'number' ? `${value.toFixed(1)} m` : 'distance unknown';
}

/**
 * Why an Incident is in the War_Room triage queue, from the Routing_Engine's detail: the equally
 * near owners (ambiguous ownership), the search radius (no road match), or the blocked owner and
 * its missing SLA values (routing blocked, 18.7).
 */
export function triageDetail(item: Pick<RoutingTriageItem, 'reason' | 'detail'>): string {
  const { detail } = item;
  switch (item.reason) {
    case 'routing blocked': {
      const owner = typeof detail.authority_id === 'string' ? detail.authority_id : 'the owning Authority';
      const missing = Array.isArray(detail.missing)
        ? detail.missing.flatMap((entry) => {
            const label = record(entry)?.label;
            return typeof label === 'string' ? [label] : [];
          })
        : [];
      return missing.length > 0 ? `${owner} has no ${missing.join(' and ')}` : `${owner} cannot receive Incidents yet`;
    }
    case 'ambiguous ownership': {
      const candidates = Array.isArray(detail.candidates)
        ? detail.candidates.flatMap((entry) => {
            const candidate = record(entry);
            return typeof candidate?.owner_authority_id === 'string'
              ? [`${candidate.owner_authority_id} (${metres(candidate.distance_m)})`]
              : [];
          })
        : [];
      return candidates.length > 0 ? `Equally near: ${candidates.join(', ')}` : 'Road_Segments of different Authorities are equally near';
    }
    case 'no road match':
      return `No Road_Segment within ${typeof detail.radius_m === 'number' ? String(detail.radius_m) : '30'} m`;
    case 'unlocated':
      return 'Outside every Municipality boundary or inside more than one';
  }
}

/** The owners named in a triage item's detail, offered first when assigning an Authority. */
export function suggestedAuthorities(item: Pick<RoutingTriageItem, 'detail'>): string[] {
  const { detail } = item;
  const owners = new Set<string>();
  if (typeof detail.authority_id === 'string') {
    owners.add(detail.authority_id);
  }
  if (Array.isArray(detail.candidates)) {
    for (const entry of detail.candidates) {
      const owner = record(entry)?.owner_authority_id;
      if (typeof owner === 'string') {
        owners.add(owner);
      }
    }
  }
  return [...owners];
}
