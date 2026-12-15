import * as fc from 'fast-check';
import { describe, expect, test } from 'vitest';

import { PROPERTY_NUM_RUNS } from '../vitest/setup.js';

describe('shared Vitest preset', () => {
  test('registers fast-check with 100 runs per property by default', () => {
    expect(PROPERTY_NUM_RUNS).toBe(100);
    expect(fc.readConfigureGlobal().numRuns).toBe(100);
  });

  test('a property without explicit numRuns executes 100 times', () => {
    let runs = 0;
    fc.assert(
      fc.property(fc.integer(), () => {
        runs += 1;
      }),
    );
    expect(runs).toBe(100);
  });
});
