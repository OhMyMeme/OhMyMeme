import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'

// 设置独立预览入口，生成 settings-vue.js。
export default defineConfig({
  plugins: [vue()],
  base: './',
  build: {
    outDir: resolve(__dirname, 'src/webui/dist'),
    emptyOutDir: false,
    rollupOptions: {
      input: resolve(__dirname, 'src/ohmymeme/presentation/frontend/settings-vue/app/main.ts'),
      output: {
        entryFileNames: 'settings-vue.js',
        inlineDynamicImports: true,
        format: 'iife',
      },
    },
    minify: 'esbuild',
    sourcemap: false,
  },
})
