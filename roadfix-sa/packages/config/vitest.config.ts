import { defineConfig, mergeConfig } from 'vitest/config';

import { vitestPreset } from './vitest/index.js';

export default mergeConfig(vitestPreset, defineConfig({}));
