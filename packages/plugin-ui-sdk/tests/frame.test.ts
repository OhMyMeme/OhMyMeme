import { describe, expect, it, vi } from 'vitest'
import { createFrameClient } from '../src/client'

function frameHarness() {
  const send = vi.fn()
  const parent = { postMessage: send } as unknown as Window
  const frame = Object.assign(new EventTarget(), { parent, crypto, setTimeout: window.setTimeout.bind(window),
    clearTimeout: window.clearTimeout.bind(window) }) as unknown as Window
  const client = createFrameClient({ frame })
  function reply(data: object, source: Window = parent, origin = 'http://localhost') {
    const event = new MessageEvent('message', { origin, data })
    Object.defineProperty(event, 'source', { value: source })
    frame.dispatchEvent(event)
  }
  function init() {
    reply({ type: 'init', sdk: 3, plugin: {}, contribution: {}, settings: {}, migration_required: [],
      actions: [{ id: 'start' }], theme: { colorScheme: 'dark' } })
  }
  return { client, frame, send, reply, init, dispose() { client.close() } }
}

describe('SDK3 iframe', () => {
  it('matches request, frame, origin and lifecycle for actions and both task calls', async () => {
    const h = frameHarness()
    try {
      expect(h.send).toHaveBeenCalledWith({ type: 'ready', sdk: 3 }, '*')
      h.init()
      await expect(h.client.ready).resolves.toMatchObject({ theme: { version: 1, colorScheme: 'dark' } })
      await expect(h.client.call('other')).rejects.toThrow('未授权')
      const started = h.client.call('start', { root: 'example' })
      const request = h.send.mock.lastCall![0]
      expect(h.send.mock.lastCall).toEqual([{ type: 'call', name: 'start', arguments: { root: 'example' }, request_id: request.request_id }, 'http://localhost'])
      const result = { type: 'result', request_id: request.request_id, result: { task_id: 'task' } }
      h.reply({ ...result, result: 'wrong window' }, h.frame)
      h.reply({ ...result, result: 'wrong origin' }, undefined, 'https://example.com')
      h.reply(result)
      await expect(started).resolves.toEqual({ task_id: 'task' })
      const snapshot = h.client.getTask('task')
      expect(h.send.mock.lastCall![0]).toMatchObject({ type: 'task.get', task_id: 'task' })
      h.reply({ type: 'error', request_id: h.send.mock.lastCall![0].request_id, error: 'worker_exited' })
      await expect(snapshot).rejects.toThrow('worker_exited')
      const cancelled = h.client.cancelTask('task')
      expect(h.send.mock.lastCall![0]).toMatchObject({ type: 'task.cancel', task_id: 'task' })
      h.frame.dispatchEvent(new Event('pagehide'))
      await expect(cancelled).rejects.toThrow('已关闭')
    } finally { h.dispose() }
  })

  it('updates versioned, allowlisted theme tokens after init', async () => {
    const h = frameHarness()
    try {
      const listener = vi.fn()
      h.client.onTheme(listener)
      h.init()
      expect(listener).toHaveBeenCalledWith({ version: 1, colorScheme: 'dark', reducedMotion: false, tokens: {} })
      listener.mockClear()
      const theme = { version: 1, colorScheme: 'light', reducedMotion: true, tokens: { '--blue-9': '#123456', color: 'red' } }
      h.reply({ type: 'theme', sdk: 3, theme })
      expect(listener).toHaveBeenCalledExactlyOnceWith({ ...theme, tokens: { '--blue-9': '#123456' } })
    } finally { h.dispose() }
  })

  it('rejects malformed initialization', async () => {
    const h = frameHarness()
    try {
      h.reply({ type: 'init', sdk: 3, settings: [] })
      await expect(h.client.ready).rejects.toThrow('初始化数据无效')
    } finally { h.dispose() }
  })
})
