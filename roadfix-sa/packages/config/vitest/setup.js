// Vitest setup file loaded by the shared preset.
// Every fast-check property runs at least 100 iterations (design: Testing Strategy).
import * as fc from 'fast-check';

export const PROPERTY_NUM_RUNS = 100;

fc.configureGlobal({ ...fc.readConfigureGlobal(), numRuns: PROPERTY_NUM_RUNS });
