import { vitestPreset } from '@roadfix/config/vitest';
import { defineConfig, mergeConfig } from 'vitest/config';

export default mergeConfig(vitestPreset, defineConfig({}));
