import { expect, test } from 'vitest';
import { suggestedAuthorities, triageDetail } from './operations-view';

test('routing-blocked items name the owner and its missing SLA values (18.7)', () => {
  const item = {
    reason: 'routing blocked' as const,
    detail: { authority_id: 'JRA', missing: [{ field: 'acknowledgement_sla_hours', label: 'acknowledgement SLA' }], road_segment_id: 'R1' },
  };
  expect(triageDetail(item)).toBe('JRA has no acknowledgement SLA');
  expect(suggestedAuthorities(item)).toEqual(['JRA']);
});

test('ambiguous ownership lists the equally near owners first in the assignment choices (6.3)', () => {
  const item = {
    reason: 'ambiguous ownership' as const,
    detail: {
      radius_m: 30,
      candidates: [
        { road_segment_id: 'R1', owner_authority_id: 'SANRAL', distance_m: 4.2 },
        { road_segment_id: 'R2', owner_authority_id: 'JRA', distance_m: 4.9 },
      ],
    },
  };
  expect(triageDetail(item)).toBe('Equally near: SANRAL (4.2 m), JRA (4.9 m)');
  expect(suggestedAuthorities(item)).toEqual(['SANRAL', 'JRA']);
});

test('no road match states the search radius and suggests no owner (6.4)', () => {
  const item = { reason: 'no road match' as const, detail: { radius_m: 30, candidates: [] } };
  expect(triageDetail(item)).toBe('No Road_Segment within 30 m');
  expect(suggestedAuthorities(item)).toEqual([]);
});
