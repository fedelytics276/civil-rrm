import { describe, expect, test } from 'vitest';

import { ROLES } from '@roadfix/api-client';

import {
  canOpen,
  canOpenPath,
  hasPortalRole,
  OPERATIONS_PAGES,
  operationsPageForPath,
  operationsPagesFor,
  PORTAL_ROLES,
  safeReturnTo,
  sectionForPath,
  sectionsFor,
  SECTIONS,
} from './navigation';

describe('sectionsFor', () => {
  test('a War_Room_Operator sees every section', () => {
    expect(sectionsFor(['war_room_operator']).map((s) => s.id)).toEqual(['campaign', 'authority', 'operations']);
  });

  test('a Triage_Officer sees the Campaign dashboard and Operations but not the Authority dashboard', () => {
    expect(sectionsFor(['triage_officer']).map((s) => s.id)).toEqual(['campaign', 'operations']);
  });

  test('an Auditor sees the read-only dashboards only', () => {
    expect(sectionsFor(['auditor']).map((s) => s.id)).toEqual(['campaign', 'authority']);
  });

  test('roles whose pages come in later tasks see no section yet', () => {
    for (const role of ['inspector', 'contractor', 'drone_operator', 'information_officer', 'model_reviewer'] as const) {
      expect(sectionsFor([role])).toEqual([]);
    }
  });

  test('a public reporter sees nothing and has no portal role', () => {
    expect(sectionsFor(['public_reporter'])).toEqual([]);
    expect(hasPortalRole(['public_reporter'])).toBe(false);
  });
});

test('every role except public reporter may sign in to the portal', () => {
  expect([...PORTAL_ROLES].sort()).toEqual(ROLES.filter((role) => role !== 'public_reporter').sort());
});

describe('sectionForPath', () => {
  test('matches the section prefix and its sub-paths only', () => {
    expect(sectionForPath('/campaigns')?.id).toBe('campaign');
    expect(sectionForPath('/campaigns/42/units/za-gp')?.id).toBe('campaign');
    expect(sectionForPath('/authority')?.id).toBe('authority');
    expect(sectionForPath('/operations/triage')?.id).toBe('operations');
    expect(sectionForPath('/authorityx')).toBeUndefined();
    expect(sectionForPath('/')).toBeUndefined();
  });
});

test('canOpen agrees with the section role lists', () => {
  const operations = SECTIONS.find((s) => s.id === 'operations');
  expect(operations).toBeDefined();
  if (operations) {
    expect(canOpen(['platform_administrator'], operations)).toBe(true);
    expect(canOpen(['auditor'], operations)).toBe(false);
  }
});

describe('safeReturnTo', () => {
  test('keeps same-origin paths', () => {
    expect(safeReturnTo('/campaigns?unit=za-gp')).toBe('/campaigns?unit=za-gp');
  });

  test.each([null, undefined, '', 'https://evil.example', '//evil.example/x', '/\\evil.example'])(
    'replaces %s with the home page',
    (value) => {
      expect(safeReturnTo(value)).toBe('/');
    },
  );
});

describe('operations pages', () => {
  test('each operations role sees its own pages', () => {
    expect(operationsPagesFor(['war_room_operator']).map((p) => p.id)).toEqual(['war-room', 'disputes', 'campaigns']);
    expect(operationsPagesFor(['triage_officer']).map((p) => p.id)).toEqual(['triage']);
    expect(operationsPagesFor(['roads_manager']).map((p) => p.id)).toEqual(['campaigns', 'planning', 'budgets']);
    expect(operationsPagesFor(['platform_administrator']).map((p) => p.id)).toEqual(['configuration', 'users', 'geojson']);
    expect(operationsPagesFor(['auditor'])).toEqual([]);
  });

  test('every page role can open the operations section', () => {
    const operations = SECTIONS.find((s) => s.id === 'operations');
    for (const page of OPERATIONS_PAGES) {
      expect(operations && canOpen(page.roles, operations)).toBe(true);
    }
  });

  test('pages and their route handlers are gated by the page roles', () => {
    expect(operationsPageForPath('/operations/geojson/export')?.id).toBe('geojson');
    expect(operationsPageForPath('/operations')).toBeUndefined();
    expect(canOpenPath(['platform_administrator'], '/operations/geojson/export')).toBe(true);
    expect(canOpenPath(['triage_officer'], '/operations/geojson/export')).toBe(false);
    expect(canOpenPath(['triage_officer'], '/operations')).toBe(true);
    expect(canOpenPath(['roads_manager'], '/operations/triage')).toBe(false);
    expect(canOpenPath(['auditor'], '/operations')).toBe(false);
    expect(canOpenPath(['auditor'], '/campaigns')).toBe(true);
  });
});
