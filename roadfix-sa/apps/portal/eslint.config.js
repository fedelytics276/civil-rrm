import nextPlugin from '@next/eslint-plugin-next';
import { createConfig } from '@roadfix/config/eslint';
import { defineConfig } from 'eslint/config';

export default defineConfig(
  { ignores: ['next-env.d.ts'] },
  createConfig({ tsconfigRootDir: import.meta.dirname }),
  {
    plugins: { '@next/next': nextPlugin },
    rules: { ...nextPlugin.configs.recommended.rules, ...nextPlugin.configs['core-web-vitals'].rules },
  },
);
