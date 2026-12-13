import { expect, test } from '@playwright/test'
import { createServer } from 'node:http'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../../src/webui/', import.meta.url))
// 桌面入口只需要主窗口 bundle，设置由同一 WebView 的面板打开。
const files = new Map([
  ['/vue.html', ['vue.html', 'text/html; charset=utf-8']],
  ['/dist/ohmymeme-desktop.js', ['dist/ohmymeme-desktop.js', 'text/javascript; charset=utf-8']],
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
        get_init_data: async () => success([]),
        count_memes: async () => success(0),
        search_memes: async () => success([]),
        get_tags: async () => success([]),
        get_collections: async () => success([]),
        rescan_cache: async () => success(true),
        run_auto_sync: async () => success({ fetched: false, synced: false, error: '' }),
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

// 使用合成插件验证窄窗口中的键盘入口、iframe 握手和关闭按钮。
test('plugin panel fits a short window and can be closed from the keyboard', async ({ page }) => {
  const server = await startServer()
  const address = server.address()
  if (address === null || typeof address === 'string') throw new Error('server address unavailable')
  try {
    const view = { kind: 'iframe', entry: 'ui/index.html', assets_root: 'ui' }
    const point = { id: 'demo', label: '示例设置', point: 'settings.section', view, actions: [] }
    const plugin = {
      id: 'test.demo', version: '1.0', schema_version: 3, generation: 0, can_use: true,
      descriptor: { actions: [], contributes: [point] },
      point_projection: { points: [{ ...point, renderer: 'settings' }], diagnostics: [] },
    }
    const success = data => ({ json: { ok: true, status: 'success', failures: [], data } })
    await page.route('**/api/extensions', route => route.fulfill(success({ api_version: 3, plugins: [plugin] })))
    await page.route('**/api/extensions/repositories', route => route.fulfill(success({ repositories: [] })))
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
        get_init_data: reply({ memes: [], tags: [], collections: [], show_startup_animation: false, startup_bg_color: '#000000' }),
        count_memes: reply(0),
        search_memes: reply([]),
        get_tags: reply([]),
        get_collections: reply([]),
        rescan_cache: reply(true),
        log: reply(null),
        check_update: reply({ pending: false, has_update: false }),
      } }
    })
    await page.setViewportSize({ width: 540, height: 380 })
    await page.goto(`http://127.0.0.1:${address.port}/vue.html`)
    await page.getByRole('button', { name: '更多操作' }).click()
    await page.getByText('插件', { exact: true }).click()
    await page.getByRole('button', { name: /test\.demo/ }).click()
    const entry = page.getByRole('button', { name: '示例设置' })
    await entry.press('Enter')
    const frame = page.locator('iframe[title="示例设置"]')
    await expect(frame).toHaveAttribute('sandbox', 'allow-scripts')
    await expect(frame.contentFrame().locator('body')).toHaveText('test.demo')
    await expect(page.locator('.frame-actions')).toBeInViewport({ ratio: 1 })
    await expect(frame).toBeInViewport({ ratio: 1 })
    await page.locator('.frame-actions').getByRole('button', { name: '关闭', exact: true }).press('Enter')
    await expect(frame).toHaveCount(0)
    await expect(entry).toBeVisible()
  } finally {
    await page.close()
    server.closeAllConnections()
    await new Promise((resolve, reject) => server.close(error => (error ? reject(error) : resolve())))
  }
})

test('settings loads without a browser image toggle or connectivity probe', async ({ page }) => {
  const server = await startServer()
  const address = server.address()
  if (address === null || typeof address === 'string') throw new Error('server address unavailable')
  try {
    await page.addInitScript(() => {
      const success = data => ({ ok: true, status: 'success', data, failures: [] })
      window.connectivityProbes = 0
      window.pywebview = { api: {
        get_init_data: async () => success({ memes: [], tags: [], collections: [], show_startup_animation: false, startup_bg_color: '#000000' }),
        count_memes: async () => success(0),
        search_memes: async () => success([]),
        get_tags: async () => success([]),
        get_collections: async () => success([]),
        rescan_cache: async () => success(true),
        log: async () => success(null),
        check_update: async () => success({ pending: false, has_update: false }),
        get_settings: async () => success({ hotkey: 'Ctrl+Alt+N' }),
        check_connectivity: async () => { window.connectivityProbes++; return success({ ok: true }) },
      } }
    })
    await page.goto(`http://127.0.0.1:${address.port}/vue.html`)
    await page.getByRole('button', { name: '更多操作' }).click()
    await page.getByText('设置', { exact: true }).click()

    await expect(page.locator('#settings-nav [data-group="base"]')).toBeVisible()
    await expect(page.locator('#s-hotkey')).toHaveValue('Ctrl+Alt+N')
    await expect(page.getByText('复制处理', { exact: true })).toBeVisible()
    await expect(page.getByText('图片来源', { exact: true })).toHaveCount(0)
    await expect(page.locator('#settings-nav [data-group="plugins"], #settings-nav [data-group="import"], #settings-nav [data-group="network"]')).toHaveCount(0)
    await expect(page.getByRole('checkbox', { name: '上传时显示进度条' })).toBeChecked()
    await expect(page.getByRole('checkbox', { name: '上传完成时显示提示' })).toBeChecked()
    await expect(page.getByRole('checkbox', { name: '下载时显示进度条' })).toBeChecked()
    await expect(page.getByRole('checkbox', { name: '下载完成时显示提示' })).toBeChecked()
    await page.getByRole('button', { name: '危险操作' }).click()
    await expect(page.getByRole('button', { name: '删除本地所有表情包' })).toBeVisible()
    expect(await page.evaluate(() => window.connectivityProbes)).toBe(0)
  } finally {
    await page.close()
    server.closeAllConnections()
    await new Promise((resolve, reject) => server.close(error => (error ? reject(error) : resolve())))
  }
})
