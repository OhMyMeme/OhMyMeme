import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { fileURLToPath } from 'node:url'

const staticAssets = new Map([
  [
    '/vue.html',
    [
      fileURLToPath(new URL('../../src/webui/vue.html', import.meta.url)),
      'text/html; charset=utf-8',
    ],
  ],
  [
    '/dist/ohmymeme-desktop.js',
    [
      fileURLToPath(
        new URL('../../src/webui/dist/ohmymeme-desktop.js', import.meta.url),
      ),
      'text/javascript; charset=utf-8',
    ],
  ],
])

const extensionResponses = new Map([
  ['GET /api/extensions', { api_version: 3, plugins: [] }],
  ['GET /api/extensions/connections', { ok: true, connections: [], selected: null }],
  ['POST /api/extensions/connections/migrate', { ok: true, selected: {} }],
])

async function startMainServer() {
  const server = createServer((request, response) => {
    const pathname = new URL(
      request.url ?? '/',
      'http://127.0.0.1',
    ).pathname
    const extensions = extensionResponses.get(`${request.method} ${pathname}`)
    if (extensions !== undefined) {
      response.writeHead(200, { 'Content-Type': 'application/json' })
      response.end(JSON.stringify({ ok: true, status: 'success', data: extensions, failures: [] }))
      return
    }
    if (pathname.startsWith('/api/thumb/') || pathname.startsWith('/api/original/')) {
      response.writeHead(200, { 'Content-Type': 'image/png' })
      response.end(tinyPng)
      return
    }
    const asset = staticAssets.get(pathname)
    if (asset === undefined) {
      response.writeHead(404)
      response.end()
      return
    }
    response.writeHead(200, { 'Content-Type': asset[1] })
    response.end(readFileSync(asset[0]))
  })

  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  if (address === null || typeof address === 'string') {
    throw new Error('The static browser test server has no TCP address')
  }
  return { server, url: `http://127.0.0.1:${address.port}/vue.html` }
}

async function closeMainServer(page, server) {
  try {
    await page.close()
  } finally {
    await new Promise((resolve, reject) => {
      server.close(error => (error ? reject(error) : resolve()))
      server.closeAllConnections()
    })
  }
}

function installMainBridge(page, memes) {
  return page.addInitScript(items => {
    const success = data => ({ ok: true, status: 'success', data, failures: [] })
    const calls = []
    window.__ohmymemeCalls = calls
    window.pywebview = {
      api: {
        get_init_data: async () => success({
          memes: items,
          tags: [],
          collections: [],
          show_startup_animation: false,
          startup_bg_color: '#000000',
        }),
        count_memes: async () => success(items.length),
        search_memes: async (_keyword, _tags, _collectionId, offset, limit) => {
          calls.push('search_memes')
          return success(items.slice(offset, offset + limit))
        },
        get_tags: async () => success([]),
        get_collections: async () => {
          calls.push('get_collections')
          return success([])
        },
        rescan_cache: async () => {
          calls.push('rescan_cache')
          return success(true)
        },
        run_auto_sync: async () => {
          calls.push('run_auto_sync')
          return success({ fetched: false, synced: false, error: '' })
        },
        check_update: async () => success({ pending: false, has_update: false }),
      },
    }
  }, memes)
}

test('collapses the real Vue main-window sidebar after its toggle is clicked', async ({ page }, testInfo) => {
  const { server, url } = await startMainServer()
  try {
    await installMainBridge(page, [])
    await page.goto(url)
    const sidebar = page.locator('#sidebar')
    await expect(page.locator('.sidebar-toggle')).toBeVisible()
    await expect(sidebar).not.toHaveClass(/collapsed/)

    await page.locator('.sidebar-toggle').click()

    await expect(sidebar).toHaveClass(/collapsed/)
    await page.screenshot({ path: testInfo.outputPath('main-window.png') })
  } finally {
    await closeMainServer(page, server)
  }
})

// 小数据真实渲染：3 条完整 fixture 经虚拟行渲染为真卡（不声称大数据 DOM 上限）
const memeFixtures = [
  {
    id: 1,
    name: 'meme one',
    filename: 'one.png',
    file_hash: 'hash-one',
    width: 16,
    height: 16,
    mime_type: 'image/png',
  },
  {
    id: 2,
    name: 'meme two',
    filename: 'two.png',
    file_hash: 'hash-two',
    width: 16,
    height: 16,
    mime_type: 'image/png',
  },
  {
    id: 3,
    name: 'meme three',
    filename: 'three.png',
    file_hash: 'hash-three',
    width: 16,
    height: 16,
    mime_type: 'image/png',
  },
]

// 1x1 PNG：为缩略图/原图请求提供固定小图，避免无关 404
const tinyPng = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64',
)

test('renders a small meme result through virtual rows', async ({ page }) => {
  const { server, url } = await startMainServer()
  try {
    await installMainBridge(page, memeFixtures)
    await page.goto(url)
    await expect(page.locator('.grid-foot')).toHaveText(/共 3 项/)

    const cards = page.locator('#meme-grid .meme-card[data-meme-id]')
    await expect(cards).toHaveCount(3)
    expect(
      await cards.evaluateAll(elements => elements.map(element => element.dataset.memeId)),
    ).toEqual(['1', '2', '3'])
    expect(await page.locator('#meme-grid .meme-card[data-meme-id] img').count()).toBe(3)
    expect(await page.locator('#meme-grid .virtual-meme-row').count()).toBeGreaterThan(0)
    await expect(page.locator('#meme-grid .meme-card.skeleton')).toHaveCount(0)
    await expect(page.locator('.grid-spacer')).toHaveCount(0)
    await expect(page.locator('#empty')).toBeHidden()

    const gridWrapStyles = await page.locator('#grid-wrap').evaluate(element => {
      const style = getComputedStyle(element)
      return { overflowY: style.overflowY, overflowAnchor: style.overflowAnchor }
    })
    expect(gridWrapStyles.overflowY).toBe('auto')
    expect(gridWrapStyles.overflowAnchor).toBe('none')
  } finally {
    await closeMainServer(page, server)
  }
})

// 自研框选：从实测留白起手拖过两张卡，空白点击不清空，Escape 取消手势不退出整理
test('marquee selects rendered memes from blank space', async ({ page }) => {
  const { server, url } = await startMainServer()
  try {
    await installMainBridge(page, memeFixtures)
    await page.goto(url)
    // 无可用连接时，启动流程完成本地重扫、查询和分组刷新，跳过自动同步。
    const readCalls = () => page.evaluate(() => window.__ohmymemeCalls)
    await expect.poll(readCalls).toContain('get_collections')
    const calls = await readCalls()
    expect(calls).toContain('rescan_cache')
    expect(calls.indexOf('search_memes')).toBeGreaterThan(calls.indexOf('rescan_cache'))
    expect(calls).not.toContain('run_auto_sync')
    await expect(page.locator('.grid-foot')).toHaveText(/共 3 项/)
    // 成功加载空连接与请求失败都会跳过同步，后者还会出现重试菜单。
    await page.getByRole('button', { name: '更多操作' }).click()
    const settings = page.getByText('设置', { exact: true })
    await expect(settings).toBeVisible()
    await expect(page.getByText('连接状态加载失败，重试')).toHaveCount(0)
    await page.keyboard.press('Escape')
    await expect(settings).toBeHidden()
    await page.locator('button[title="整理模式"]').click()
    const cards = page.locator('#meme-grid .meme-card[data-meme-id]')
    await expect(cards).toHaveCount(3)

    const first = await cards.nth(0).boundingBox()
    const second = await cards.nth(1).boundingBox()
    if (!first || !second) throw new Error('marquee fixture cards must be laid out')
    // 起手点：首行上方留白（网格 padding 内、卡外）；收手点：第二张卡右下角
    const startX = first.x + 2
    const startY = Math.max(2, first.y - 4)
    const endX = second.x + second.width - 4
    const endY = second.y + second.height - 4

    await page.mouse.move(startX, startY)
    await page.mouse.down()
    await page.mouse.move(endX, endY, { steps: 4 })
    await page.mouse.up()
    await expect(page.locator('#organize-bar .count')).toHaveText(/已选 2 项/)
    await expect(cards.nth(0)).toHaveClass(/\bselected\b/)
    await expect(cards.nth(1)).toHaveClass(/\bselected\b/)
    await expect(cards.nth(2)).not.toHaveClass(/\bselected\b/)

    // 空白点击不清空既有选择（未过 8px 门槛）
    await page.mouse.click(startX, startY)
    await expect(page.locator('#organize-bar .count')).toHaveText(/已选 2 项/)

    // 再次框选后按 Escape：取消手势并回滚起手快照，第一次不退出整理
    await page.mouse.move(startX, startY)
    await page.mouse.down()
    await page.mouse.move(endX, endY, { steps: 3 })
    await expect(page.locator('.marquee-overlay')).toBeVisible()
    await expect(page.locator('#organize-bar .count')).toHaveText(/已选 0 项/)
    await page.keyboard.press('Escape')
    await page.mouse.up()
    await expect(page.locator('.marquee-overlay')).toBeHidden()
    await expect(page.locator('#organize-bar')).toBeVisible()
    await expect(page.locator('#organize-bar .count')).toHaveText(/已选 2 项/)
  } finally {
    await closeMainServer(page, server)
  }
})
