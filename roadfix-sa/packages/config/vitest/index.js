// RoadFix SA shared Vitest preset. Consumers merge it with `mergeConfig` from 'vitest/config'.
import { fileURLToPath } from 'node:url';

/** @type {import('vitest/config').ViteUserConfig} */
export const vitestPreset = {
  test: {
    include: ['src/**/*.test.{ts,tsx}', 'test/**/*.test.{ts,tsx}'],
    environment: 'node',
    passWithNoTests: true,
    restoreMocks: true,
    // Registers the fast-check global defaults (numRuns: 100), mirroring the Hypothesis `ci` profile.
    setupFiles: [fileURLToPath(new URL('./setup.js', import.meta.url))],
  },
};

export default vitestPreset;
