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
