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
        check_update: async () => success({ pending: false, has_update: false }),
      } }
    })
    await page.goto(`http://127.0.0.1:${address.port}/vue.html`)
    await expect(page.locator('#app-mount')).toBeVisible()
    await expect(page.locator('.sidebar-toggle')).toBeVisible()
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
        check_update: async () => success({ pending: false, has_update: false }),
        get_settings: async () => success({ hotkey: 'Ctrl+Alt+N' }),
        check_connectivity: async () => { window.connectivityProbes++; return success({ ok: true }) },
      } }
    })
    await page.goto(`http://127.0.0.1:${address.port}/vue.html`)
    await page.getByRole('button', { name: '更多操作' }).click()
    await page.getByText('设置', { exact: true }).click()

    await expect(page.locator('#settings-nav [data-group="base"]')).toBeVisible()
    await expect(page.getByText('复制处理', { exact: true })).toBeVisible()
    await expect(page.getByText('图片来源', { exact: true })).toHaveCount(0)
    await expect(page.locator('#settings-nav [data-group="plugins"], #settings-nav [data-group="network"], #settings-nav [data-group="import"]')).toHaveCount(0)
    expect(await page.evaluate(() => window.connectivityProbes)).toBe(0)
  } finally {
    await page.close()
    server.closeAllConnections()
    await new Promise((resolve, reject) => server.close(error => (error ? reject(error) : resolve())))
  }
})
