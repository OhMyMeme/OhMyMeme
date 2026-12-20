import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { compilePage } from './library.mjs'

test('OpenUI resolves references and escapes text and attributes', () => {
  const { html, script } = compilePage(`root = Page("<Title>", "index.js", [Config([field])])
field = Field("path", "<label>", [Input("path", {placeholder: "a&b"})])`)
  assert.match(html, /<label for="path">&lt;label&gt;<\/label>/)
  assert.match(html, /placeholder="a&amp;b"/)
  assert.match(html, /<fieldset id="config" disabled>/)
  assert.equal(script, 'index.js')
})

test('incomplete, dynamic, invalid and duplicate controls cannot ship', () => {
  for (const page of [
    'Page("test", "index.js", [missing])',
    'Page("test", "index.js", [])\nextra Note("ignored")',
    'Page("test", "index.js", [])\nroot = Page("duplicate", "index.js", [])',
    'Page("test", "../index.js", [])',
    'Page("test", "index.js", [Input("a", {onclick: "x"})])',
    'Page("test", "index.js", [Note($external)])',
    'Page("test", "index.js", [Input("a"), Button("a", "ok")])',
    'Page("test", "index.js", [Button("go", "Go")',
  ]) assert.throws(() => compilePage(`root = ${page}`), undefined, page)
})

test('secret changes require an explicit operation and no initial value', () => {
  const { html } = compilePage('root = Page("test", "app.js", [Secret("key", "操作", "新值")])')
  assert.match(html, /data-secret-op="key"[^>]*><option value="keep"/)
  assert.match(html, /type="password" autocomplete="new-password" disabled>/)
  assert.doesNotMatch(html, /<input[^>]+ value=/)
})

test('secret input exposes direct actions and no initial value', () => {
  const { html } = compilePage('root = Page("test", "app.js", [SecretInput("key", "操作", "新值")])')
  assert.match(html, /data-secret-action="key" data-operation="keep" aria-pressed="true"/)
  assert.match(html, /data-secret-action="key" data-operation="set" aria-pressed="false"/)
  assert.match(html, /data-secret-action="key" data-operation="clear" aria-pressed="false"/)
  assert.match(html, /type="password" autocomplete="new-password"/)
  assert.doesNotMatch(html, /<input[^>]+ value=/)
})

test('theme accepts one SDK3 parent snapshot and only known color properties', () => {
  const parent = {}
  const properties = new Map()
  const window = { addEventListener(_, fn) { this.receive = fn }, removeEventListener() { delete this.receive } }
  const document = { documentElement: { style: properties } }
  properties.setProperty = properties.set
  runInNewContext(readFileSync(new URL('theme.js', import.meta.url), 'utf8'), { parent, window, document })
  const colors = { '--blue-9': '#123456', '--gray-1': 'url(unsafe)', '--other': '#123456', '--red-13': '#abcdef' }
  const data = { type: 'init', sdk: 3, theme: { colors } }
  window.receive({ source: {}, data })
  window.receive({ source: parent, data: { ...data, sdk: 2 } })
  assert.equal(properties.size, 0)
  window.receive({ source: parent, data })
  assert.deepEqual([...properties], [['--blue-9', '#123456']])
  assert.equal(window.receive, undefined)
})

test('an older init without colors keeps defaults and reports only changed body heights', () => {
  const heights = []
  const parent = { postMessage(data) { heights.push([data.type, data.sdk, data.height]) } }
  const window = { addEventListener(_, fn) { this.receive = fn }, removeEventListener() {} }
  const document = { body: { querySelector: () => null, getBoundingClientRect: () => ({ height: document.body.height }) } }
  class ResizeObserver {
    constructor(callback) { this.notify = callback }
    observe(target) {
      assert.equal(target, document.body)
      for (target.height of [0, 216.25, 216.75, 398, 0, 216.5]) this.notify()
    }
  }
  runInNewContext(readFileSync(new URL('theme.js', import.meta.url), 'utf8'), { parent, window, document, ResizeObserver })
  assert.deepEqual(heights, [])
  window.receive({ source: parent, data: { type: 'init', sdk: 3, theme: { colorScheme: 'dark' } } })
  assert.deepEqual(heights, [217, 398, 217].map(height => ['ui.resize', 3, height]))
})

test('sync controls follow a separate connection form and start hidden', () => {
  const form = 'Form([SaveBar("保存", "测试", "连接说明")])'
  const { html, syncService } = compilePage(`root = Page("同步", "settings.js", [${form}, SyncControls("store")])`)
  assert.equal(syncService, 'store')
  assert.match(html, /<\/form>\s*<section id="sync-panel" data-service="store" aria-labelledby="sync-title" hidden>/)
  assert.match(html, /<fieldset id="sync-controls" disabled>/)
  assert.deepEqual([...html.matchAll(/<option value="(\d+)">/g)].map(match => Number(match[1])), [1, 2, 3, 4, 5, 6, 7, 8])
  assert.throws(() => compilePage(`root = Page("同步", "settings.js", [SyncControls("store"), ${form}])`), /must follow/)
})

const policy = {
  sync_threads: 3,
  sync_delete_remote: false,
  sync_remove_local: false,
  sync_auto_fetch_index: true,
  sync_auto_sync: false,
  sync_auto_remove_local: true,
}

function syncFixture() {
  const messages = []
  const elements = new Map()
  const timers = new Map()
  let timer = 0
  const parent = { postMessage(message) { messages.push(JSON.parse(JSON.stringify(message))) } }
  const window = { addEventListener(_, callback) { this.receive = callback } }
  function element(id) {
    if (!elements.has(id)) {
      elements.set(id, {
        id,
        dataset: { service: 'store' },
        hidden: true,
        disabled: true,
        addEventListener(_, callback) { this.click = callback },
      })
    }
    return elements.get(id)
  }
  runInNewContext(readFileSync(new URL('sync.js', import.meta.url), 'utf8'), {
    document: { getElementById: element }, window, parent,
    setTimeout(callback) { timers.set(++timer, callback); return timer },
    clearTimeout(id) { timers.delete(id) },
  })
  return {
    element, messages,
    init(sync_services) { window.receive({ source: parent, data: { type: 'init', sdk: 3, sync_services } }) },
    reply(data, fromParent = true) { window.receive({ source: fromParent ? parent : {}, data }) },
    expire() { timers.values().next().value() },
  }
}

test('older hosts and unrelated services leave the sync block hidden', () => {
  for (const services of [undefined, [], [{ service_id: 'other', policy }]]) {
    const fixture = syncFixture()
    fixture.init(services)
    fixture.element('sync-read').click()
    fixture.element('sync-push').click()
    assert.equal(fixture.element('sync-panel').hidden, true)
    assert.deepEqual(fixture.messages, [])
  }
})

test('only saving sends all six policy fields and requests are matched to the parent and ID', () => {
  const { element, init, messages, reply } = syncFixture()
  init([{ service_id: 'other', policy: {} }, { service_id: 'store', policy }])
  assert.equal(element('sync-panel').hidden, false)
  assert.equal(element('sync-controls').disabled, false)
  assert.equal(element('sync_threads').value, '3')
  assert.equal(element('sync_auto_fetch_index').checked, true)
  assert.equal(element('sync_auto_sync').checked, false)
  assert.equal(element('sync_auto_remove_local').checked, true)

  element('sync_threads').value = '9'
  element('sync-save').click()
  assert.deepEqual(messages, [])
  element('sync_threads').value = '8'
  element('sync-save').click()
  element('sync-push').click()
  assert.deepEqual(messages, [{ type: 'sync.request', request_id: 'sync-1', service_id: 'store', operation: 'save', policy: { ...policy, sync_threads: 8 } }])

  const result = { type: 'result', request_id: 'sync-1', result: { policy: { ...policy, sync_threads: 7 }, message: '已保存' } }
  reply(result, false)
  reply({ ...result, request_id: '1' })
  assert.equal(element('sync-controls').disabled, true)
  reply(result)
  assert.equal(element('sync_threads').value, '7')
  assert.equal(element('sync-status').textContent, '已保存')
  assert.equal(element('sync-controls').disabled, false)

  for (const [index, operation] of ['push', 'pull', 'compare', 'cleanup'].entries()) {
    const request_id = `sync-${index + 2}`
    element(`sync-${operation}`).click()
    assert.deepEqual(messages.at(-1), { type: 'sync.request', request_id, service_id: 'store', operation })
    reply({ type: 'result', request_id, result: {} })
  }
})

test('missing policy triggers a read and timeout, errors and malformed results permit a retry', () => {
  const { element, init, messages, reply, expire } = syncFixture()
  init([{ service_id: 'store' }])
  assert.deepEqual(messages, [{ type: 'sync.request', request_id: 'sync-1', service_id: 'store', operation: 'read' }])
  expire()
  assert.equal(element('sync-read').hidden, false)
  assert.equal(element('sync-controls').disabled, true)
  element('sync-read').click()
  reply({ type: 'result', request_id: 'sync-1', result: { policy } })
  assert.equal(element('sync-controls').disabled, true)
  reply({ type: 'error', request_id: 'sync-2', error: '暂时不可用' })
  assert.equal(element('sync-error').textContent, '暂时不可用')
  element('sync-read').click()
  reply({ type: 'result', request_id: 'sync-3', result: { policy: { ...policy, sync_auto_remove_local: 1 } } })
  assert.equal(element('sync-read').hidden, false)
  element('sync-read').click()
  reply({ type: 'result', request_id: 'sync-4', result: { policy } })
  assert.equal(element('sync-read').hidden, true)
  assert.equal(element('sync-controls').disabled, false)
  assert.equal(element('sync-error').textContent, '')
})
