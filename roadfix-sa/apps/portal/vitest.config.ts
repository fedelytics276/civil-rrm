import { vitestPreset } from '@roadfix/config/vitest';
import { defineConfig, mergeConfig } from 'vitest/config';

export default mergeConfig(
  vitestPreset,
  defineConfig({
    test: { include: ['lib/**/*.test.{ts,tsx}', 'components/**/*.test.{ts,tsx}'] },
  }),
);
