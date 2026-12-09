import { defineConfig } from 'vite'

export default defineConfig({
  build: {
    lib: { entry: 'src/bundle.ts', formats: ['es'], fileName: 'index', cssFileName: 'style' },
    rollupOptions: { external: ['vue', 'naive-ui', '@openuidev/vue-lang', 'zod'] },
  },
})
