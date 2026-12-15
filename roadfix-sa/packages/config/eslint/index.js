// RoadFix SA shared ESLint flat-config preset (ESLint 10 + typescript-eslint, type-checked).
import js from '@eslint/js';
import { defineConfig } from 'eslint/config';
import globals from 'globals';
import tseslint from 'typescript-eslint';

/**
 * Build the shared flat config for one workspace package.
 *
 * @param {{ tsconfigRootDir: string }} options
 *   `tsconfigRootDir` is the consuming package directory (pass `import.meta.dirname`).
 */
export function createConfig({ tsconfigRootDir }) {
  return defineConfig(
    {
      ignores: ['**/dist/**', '**/.next/**', '**/.turbo/**', '**/coverage/**', '**/node_modules/**'],
    },
    js.configs.recommended,
    tseslint.configs.strictTypeChecked,
    tseslint.configs.stylisticTypeChecked,
    {
      languageOptions: {
        globals: { ...globals.es2024 },
        parserOptions: {
          // Root-level config files (eslint.config.js, vitest.config.ts) sit outside
          // the package tsconfig and are linted with the default project.
          projectService: { allowDefaultProject: ['*.config.js', '*.config.ts'] },
          tsconfigRootDir,
        },
      },
      rules: {
        '@typescript-eslint/consistent-type-imports': 'error',
        'no-console': ['warn', { allow: ['warn', 'error'] }],
      },
    },
    {
      files: ['**/*.{js,mjs,cjs}'],
      extends: [tseslint.configs.disableTypeChecked],
      languageOptions: { globals: { ...globals.node } },
    },
  );
}

export default createConfig;
