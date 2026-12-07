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
      // the Ajv alias applies inside @rjsf's own files too
      server: { deps: { inline: [/@rjsf\//] } },
    },
  }),
)
