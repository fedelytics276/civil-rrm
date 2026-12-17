import type { AuthorityOption, RoleBindingView } from '@roadfix/api-client';
import { describe, expect, test } from 'vitest';

import {
  authoritySearchParams,
  defaultAuthorityId,
  financialYearChoices,
  financialYearLabel,
  parseAuthoritySelection,
  rankText,
} from './authority-dashboard';
import { formatCountOrNoData, formatDate, formatHours } from './format';

const OPTIONS: AuthorityOption[] = [
  { authority_id: 'DCA', name: 'DCA roads', authority_type: 'district municipality' },
  { authority_id: 'JRA', name: 'JRA roads', authority_type: 'metro road agency' },
];

function binding(role: RoleBindingView['role'], authority: string | null): RoleBindingView {
  return { role, authority_id: authority, contractor_id: null };
}

describe('selection', () => {
  test('parses the Authority and financial year from the address and drops invalid values', () => {
    expect(parseAuthoritySelection(new URLSearchParams('authority=JRA&year=2025'))).toEqual({ authorityId: 'JRA', financialYear: 2025 });
    expect(parseAuthoritySelection({ authority: 'a/b', year: '1999' })).toEqual({ authorityId: null, financialYear: null });
    expect(parseAuthoritySelection({ authority: ['JRA', 'X'], year: '20x5' })).toEqual({ authorityId: 'JRA', financialYear: null });
  });

  test('round-trips through search parameters', () => {
    const selection = { authorityId: 'LM481', financialYear: 2024 };
    expect(parseAuthoritySelection(authoritySearchParams(selection))).toEqual(selection);
    expect(authoritySearchParams({ authorityId: null, financialYear: null }).toString()).toBe('');
  });

  test("defaults to the Roads_Manager's own Authority, else the first offered", () => {
    expect(defaultAuthorityId(OPTIONS, [binding('roads_manager', 'JRA')])).toBe('JRA');
    expect(defaultAuthorityId(OPTIONS, [binding('war_room_operator', null)])).toBe('DCA');
    expect(defaultAuthorityId([], [binding('roads_manager', 'JRA')])).toBeNull();
  });
});

describe('financial years', () => {
  test('labels and offers the current year first with earlier years after it', () => {
    expect(financialYearLabel(2025)).toBe('2025/26');
    expect(financialYearLabel(2099)).toBe('2099/00');
    expect(financialYearChoices(2025, 2025)).toEqual([2025, 2024, 2023, 2022, 2021]);
    expect(financialYearChoices(2025, 2015, 2)).toEqual([2025, 2024, 2015]);
  });
});

describe('display', () => {
  test('describes the Campaign rank, an unranked Authority and metrics still being prepared', () => {
    expect(rankText({ metrics_available: true, rank: 2, ranked_participants: 2, participants: 3 })).toBe(
      'Rank 2 of 2 ranked by SLA compliance rate (3 participating Authorities).',
    );
    expect(rankText({ metrics_available: true, rank: null, ranked_participants: 1, participants: 1 })).toMatch(
      /^Not ranked.*\(1 participating Authority\)\.$/,
    );
    expect(rankText({ metrics_available: false, rank: null, ranked_participants: 0, participants: 2 })).toMatch(/being prepared/);
  });

  test('formats "no data" counts and hours as the indicator (null) and dates in SAST', () => {
    expect(formatCountOrNoData('no data')).toBeNull();
    expect(formatCountOrNoData(1200)).toMatch(/^1[\s\u00a0]?200$/);
    expect(formatHours('no data')).toBeNull();
    expect(formatHours('30')).toMatch(/^30[.,]0 h$/);
    expect(formatDate('2025-07-01')).toMatch(/1 Jul 2025/);
  });
});
