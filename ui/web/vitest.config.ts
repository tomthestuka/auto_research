import { defineConfig, mergeConfig } from 'vitest/config'
import viteConfig from './vite.config.ts'

export default mergeConfig(
  viteConfig,
  defineConfig({
    test: {
      environment: 'jsdom',
      globals: true,
      setupFiles: ['./src/test/polyfills.ts', './src/test/setup.ts'],
      css: false,
      restoreMocks: true,
      // per test: worst measured 2.6 s idle, 4.3 s with 6 cores busy, 5.05 s (timed out at 5 s) beside the full suite
      testTimeout: 15000,
      // the Ajv alias applies inside @rjsf's own files too
      server: { deps: { inline: [/@rjsf\//] } },
    },
  }),
)
