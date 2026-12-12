import { expect, test } from '@playwright/test'
import { createServer } from 'node:http'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../../src/webui/', import.meta.url))
// 现用两窗口入口：主窗口 vue.html/dist/ohmymeme.js，设置窗口 vue-settings.html/dist/settings-vue.js
const files = new Map([
  ['/vue.html', ['vue.html', 'text/html; charset=utf-8']],
  ['/dist/ohmymeme.js', ['dist/ohmymeme.js', 'text/javascript; charset=utf-8']],
  ['/settings/', ['vue-settings.html', 'text/html; charset=utf-8']],
  ['/dist/settings-vue.js', ['dist/settings-vue.js', 'text/javascript; charset=utf-8']],
])

function startServer() {
  const server = createServer((request, response) => {
    const asset = files.get(new URL(request.url ?? '/', 'http://127.0.0.1').pathname)
    if (!asset) {
      response.writeHead(404)
      response.end()
      return
    }
    response.writeHead(200, { 'Content-Type': asset[1] })
    response.end(readFileSync(`${root}${asset[0]}`))
  })
  return new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => resolve(server))
  })
}

test('main bridge rejects malformed init payload without breaking the shell', async ({ page }) => {
  const server = await startServer()
  const address = server.address()
  if (address === null || typeof address === 'string') throw new Error('server address unavailable')
  try {
    await page.addInitScript(() => {
      const success = data => ({ ok: true, status: 'success', data, failures: [] })
      window.pywebview = { api: {
        get_init_data: async () => [],
        count_memes: async () => success(0),
        search_memes: async () => success([]),
        get_tags: async () => success([]),
        get_collections: async () => success([]),
        rescan_cache: async () => success(true),
        log: async () => success(null),
        check_update: async () => success({ pending: false, has_update: false }),
      } }
    })
    await page.goto(`http://127.0.0.1:${address.port}/vue.html`)
    await expect(page.locator('#app-mount')).toBeVisible()
    await expect(page.locator('.sidebar-toggle')).toBeVisible()
    await expect(page.getByRole('button', { name: '重新加载表情包' })).toBeEnabled()
  } finally {
    await page.close()
    server.closeAllConnections()
    await new Promise((resolve, reject) => server.close(error => (error ? reject(error) : resolve())))
  }
})

// 使用未知插件和真实 Naive 弹窗检查窗口高度、键盘入口与隔离握手。
test('plugin panel fits a short settings window and can be closed from the keyboard', async ({ page }) => {
  const server = await startServer()
  const address = server.address()
  if (address === null || typeof address === 'string') throw new Error('server address unavailable')
  try {
    const view = { kind: 'iframe', entry: 'ui/index.html', assets_root: 'ui' }
    const point = { id: 'demo', label: '示例导入', point: 'import.dialog', view, actions: [] }
    const plugin = {
      id: 'test.demo', version: '1.0', schema_version: 3, can_use: true,
      descriptor: { actions: [], contributes: [point] },
      point_projection: { points: [{ ...point, renderer: 'imports' }], diagnostics: [] },
    }
    const success = data => ({ json: { ok: true, status: 'success', failures: [], data } })
    await page.route('**/api/extensions', route => route.fulfill(success({ api_version: 3, plugins: [plugin] })))
    await page.route('**/api/extensions/test.demo/settings', route => route.fulfill(success({ values: {}, migration_required: [] })))
    await page.route('**/api/extensions/test.demo/ui/ui/index.html', route => route.fulfill({
      contentType: 'text/html',
      body: `<body><script>
        window.onmessage = e => { if (e.data.type === 'init') document.body.textContent = e.data.plugin.id }
        parent.postMessage({ type: 'ready', sdk: 3 }, '*')
      </script></body>`,
    }))
    await page.addInitScript(() => {
      const reply = data => async () => ({ ok: true, status: 'success', data, failures: [] })
      window.pywebview = { api: {
        get_settings: reply({ hotkey: 'Ctrl+Alt+N' }),
        get_storage_info: reply({ file_count: 0, total_size: 0, custom: false }),
        backup_get_info: reply({ ok: true, directory: '', custom: false, backups: [] }),
        get_current_version: reply('0.0.0'),
        check_connectivity: reply({ ok: false }),
      } }
    })
    await page.setViewportSize({ width: 540, height: 380 })
    await page.goto(`http://127.0.0.1:${address.port}/settings/`)
    await page.locator('[data-group="import"]').click()
    const entry = page.getByRole('button', { name: '示例导入' })
    await entry.press('Enter')
    const frame = page.locator('iframe')
    await expect(frame).toHaveAttribute('sandbox', 'allow-scripts')
    await expect(frame.contentFrame().locator('body')).toHaveText('test.demo')
    await expect(page.locator('.frame-actions')).toBeInViewport({ ratio: 1 })
    await expect(frame).toBeInViewport({ ratio: 1 })
    await page.locator('.frame-actions').getByRole('button', { name: '关闭' }).press('Enter')
    await expect(frame).toHaveCount(0)
    await expect(entry).toBeVisible()
  } finally {
    await page.close()
    server.closeAllConnections()
    await new Promise((resolve, reject) => server.close(error => (error ? reject(error) : resolve())))
  }
})

test('settings decoder turns a malformed bridge result into a fail-closed UI state', async ({ page }) => {
  const server = await startServer()
  const address = server.address()
  if (address === null || typeof address === 'string') throw new Error('server address unavailable')
  try {
    await page.addInitScript(() => {
      const success = data => ({ ok: true, status: 'success', data, failures: [] })
      window.__connectivityChecks = 0
      window.pywebview = { api: {
        get_settings: async () => success({ hotkey: 'Ctrl+Alt+N' }),
        get_storage_info: async () => success({ file_count: 0, total_size: 0, custom: false }),
        backup_get_info: async () => success({ ok: true, directory: '', custom: false, backups: [] }),
        get_current_version: async () => success('0.0.0'),
        check_connectivity: async () => {
          window.__connectivityChecks += 1
          return { ok: true, latency: '1 ms' }
        },
      } }
    })
    await page.goto(`http://127.0.0.1:${address.port}/settings/`)

    await expect(page.locator('#settings-nav [data-group="base"]')).toBeVisible()
    await expect(page.locator('#s-hotkey')).toHaveValue('Ctrl+Alt+N')
    const status = page.locator('.s-net-status.status-error')
    await expect(status).toHaveText('● 检查失败')
    const readChecks = () => page.evaluate(() => window.__connectivityChecks)
    expect(await readChecks()).toBe(1)

    await page.getByRole('checkbox', { name: '浏览器来源尝试获取原图' }).click()
    await expect.poll(readChecks).toBe(2)
    await expect(status).toHaveText('● 检查失败')
    await expect(page.locator('#settings-nav [data-group="base"]')).toBeVisible()
  } finally {
    await page.close()
    server.closeAllConnections()
    await new Promise((resolve, reject) => server.close(error => (error ? reject(error) : resolve())))
  }
})
