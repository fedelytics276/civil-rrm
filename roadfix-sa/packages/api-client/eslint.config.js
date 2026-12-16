import { createConfig } from '@roadfix/config/eslint';
import { defineConfig } from 'eslint/config';

// src/generated is written by scripts/generate.mjs from the OpenAPI documents; it is type-checked, not linted.
export default defineConfig({ ignores: ['src/generated/**'] }, createConfig({ tsconfigRootDir: import.meta.dirname }));
