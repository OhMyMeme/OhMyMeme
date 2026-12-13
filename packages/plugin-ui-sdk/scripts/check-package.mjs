import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const require = createRequire(import.meta.url)
const sdk = fileURLToPath(new URL('..', import.meta.url))
const fixtureRoot = join(tmpdir(), 'opencode')
const fixture = mkdtempSync(join(existsSync(fixtureRoot) ? fixtureRoot : tmpdir(), 'ohmymeme-ui-sdk-'))
try {
  const localModules = join(fixture, 'node_modules')
  const installed = join(localModules, '@ohmymeme', 'plugin-ui-sdk')
  mkdirSync(installed, { recursive: true })
  const pack = execFileSync(process.execPath, [process.env.npm_execpath, 'pack', '--ignore-scripts', '--json', '--pack-destination', fixture], { cwd: sdk, encoding: 'utf8' })
  const [{ filename }] = JSON.parse(pack)
  execFileSync('tar', ['-xzf', join(fixture, filename), '--strip-components=1', '-C', installed], { stdio: 'inherit' })

  // 用锁定且已就绪的依赖验证 tarball，避免联网、安装脚本和根工作区的模块别名。
  for (const name of ['@openuidev/vue-lang', 'naive-ui', 'vue', 'zod']) {
    const modules = require.resolve.paths(name)?.find(candidate => existsSync(join(candidate, name, 'package.json')))
    if (!modules) throw new Error(`缺少构建依赖 ${name}`)
    const target = join(localModules, name)
    mkdirSync(dirname(target), { recursive: true })
    symlinkSync(join(modules, name), target, 'junction')
  }
  writeFileSync(join(fixture, 'package.json'), '{"type":"module"}\n')
  writeFileSync(join(fixture, 'consumer.ts'), `
import { Stack, ActionButton, createFrameClient, createPanelLibrary, mountPanel,
  type FrameInit, type JsonObject, type PanelOptions } from '@ohmymeme/plugin-ui-sdk'
import '@ohmymeme/plugin-ui-sdk/style.css'

const arguments_: JsonObject = { sample: true }
const initialize = ({ settings }: FrameInit) => settings
const client = createFrameClient({ timeoutMs: 50 })
const options: PanelOptions = { source: 'root = Stack([])', library: createPanelLibrary(Stack, ActionButton), client, initialState: initialize }
const dispose: () => void = mountPanel(document.createElement('div'), options)
void client.call<boolean>('sample', arguments_)
// @ts-expect-error The published client must reject non-JSON inputs.
void client.call('sample', { invalid: () => {} })
void dispose
`)

  for (const [module, resolution] of [['NodeNext', 'NodeNext'], ['ESNext', 'Bundler']]) {
    execFileSync(process.execPath, [require.resolve('typescript/bin/tsc'), '--noEmit', '--strict', '--noUncheckedSideEffectImports',
      '--target', 'ES2022', '--lib', 'ES2022,DOM,DOM.Iterable', '--module', module, '--moduleResolution', resolution,
      'consumer.ts'], { cwd: fixture, stdio: 'inherit' })
    console.log(`${resolution} 通过 npm tarball 声明消费检查。`)
  }
} finally {
  rmSync(fixture, { recursive: true, force: true })
}
