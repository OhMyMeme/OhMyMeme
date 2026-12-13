import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { build, defineConfig, type Plugin } from 'vite'

const virtual = 'virtual:ohmymeme-example'
const resolvedVirtual = '\0' + virtual

function entry(name: string, title: string): Plugin {
  return {
    name: 'ohmymeme-offline-entry',
    resolveId(id) { if (id === virtual) return resolvedVirtual },
    load(id) {
      if (id === resolvedVirtual) return `import '@ohmymeme/plugin-ui-sdk/style.css';
import { mount } from ${JSON.stringify(resolve('examples', name + '.ts').replaceAll('\\', '/'))};
mount(document.getElementById('app'));`
    },
    generateBundle() {
      const styles = readFileSync(resolve('examples/.styles', `${name}.html`), 'utf8')
      this.emitFile({ type: 'asset', fileName: 'index.html', source: `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>${title}</title>
  <link rel="stylesheet" href="./style.css">
  ${styles}
</head>
<body>
  <div id="app"></div>
  <script src="./panel.js" defer></script>
</body>
</html>
` })
    },
  }
}

function config(name: string, title: string) {
  return defineConfig({
    base: './',
    define: { 'process.env.NODE_ENV': JSON.stringify('production') },
    plugins: [entry(name, title)],
    build: {
      outDir: `examples/dist/${name}`,
      lib: { entry: virtual, name: 'OhMyMemePluginPanel', formats: ['iife'], fileName: () => 'panel.js', cssFileName: 'style' },
      rollupOptions: { input: virtual },
    },
  })
}

export default defineConfig(async () => {
  await build({ configFile: false, ...config('connection', '连接设置') })
  return config('import', '导入图片')
})
