import type { Linter } from 'eslint';

export interface CreateConfigOptions {
  /** Directory of the consuming package; pass `import.meta.dirname`. */
  tsconfigRootDir: string;
}

export declare function createConfig(options: CreateConfigOptions): Linter.Config[];
export default createConfig;
