import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createContext, runInContext } from 'node:vm'
import { expect, it, vi } from 'vitest'

it('delegates source values to the plugin instead of touching source DOM in the SDK', async () => {
  // SDK 只传递初始化数据，Telegram 自己消费其路径字段。
  const handlers = {}
  const parent = { postMessage: vi.fn() }
  const elements = new Map()
  const getElementById = vi.fn((id) => {
    if (!elements.has(id)) elements.set(id, { style: {}, focus: vi.fn(), value: '' })
    return elements.get(id)
  })
  const context = createContext({
    parent,
    window: { addEventListener: (name, callback) => { handlers[name] = callback } },
    document: { addEventListener: vi.fn(), getElementById, documentElement: { style: { setProperty: vi.fn() } } },
    rememberSettingsFocus: vi.fn(), setTimeout, clearTimeout,
  })
  runInContext(readFileSync(resolve('src/webui/import-frame.js'), 'utf8'), context)
  const start = vi.fn()
  context.registerImportFrame(start)
  const data = { type: 'init', actions: [], values: { tg_tdata_path: 'selected-tdata' } }
  await handlers.message({ source: parent, data })
  expect(start).toHaveBeenCalledWith(data)
  expect(getElementById).not.toHaveBeenCalled()
  runInContext(readFileSync(resolve('plugins/source.telegram/src/ohmymeme_plugin_telegram/ui.js'), 'utf8'), context)
  context.openTGImportDialog(data)
  expect(elements.get('s-tg-tdata').value).toBe('selected-tdata')
})
