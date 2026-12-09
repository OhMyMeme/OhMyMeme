import { defineConfig } from 'vitest/config'
import { fileURLToPath } from 'node:url'

export default defineConfig({
  resolve: { alias: { '@ohmymeme/plugin-ui-sdk': fileURLToPath(new URL('src/index.ts', import.meta.url)) } },
  test: { environment: 'jsdom', include: ['tests/*.test.ts'] },
})
