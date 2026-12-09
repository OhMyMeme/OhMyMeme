import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { JSDOM, VirtualConsole } from 'jsdom'

for (const name of ['connection', 'import']) {
  const root = new URL(`../examples/dist/${name}/`, import.meta.url)
  const read = relative => readFileSync(new URL(relative, root), 'utf8')
  const errors = []
  const virtualConsole = new VirtualConsole()
  virtualConsole.on('jsdomError', error => errors.push(error.message))
  virtualConsole.on('error', error => errors.push(String(error)))
  const dom = new JSDOM(read('index.html'), { runScripts: 'outside-only', pretendToBeVisual: true,
    url: 'http://localhost/ui/index.html', virtualConsole })
  const window = dom.window
  const requests = []
  const parent = { postMessage: (message, origin) => requests.push({ message, origin }) }
  const send = data => {
    const event = new window.MessageEvent('message', { data, origin: 'http://localhost' })
    Object.defineProperty(event, 'source', { value: parent })
    window.dispatchEvent(event)
  }
  Object.defineProperty(window, 'parent', { value: parent })
  Object.defineProperty(window, 'fetch', { value() { throw new Error('示例请求了网络。') } })
  window.matchMedia = () => ({ matches: false })
  window.HTMLElement.prototype.scrollTo = () => {}
  const findButton = label => [...window.document.querySelectorAll('button')].find(button => button.textContent.trim() === label)
  const flush = () => new Promise(resolve => setImmediate(resolve))
  const tags = () => [...window.document.querySelectorAll('style[cssr-id]')]
  async function replyToClick(label, expected, result) {
    const button = findButton(label)
    assert.ok(button && !button.disabled, label)
    const count = requests.length
    button.click()
    await flush()
    assert.equal(requests.length, count + 1)
    const { message, origin } = requests.at(-1)
    const { request_id, ...payload } = JSON.parse(JSON.stringify(message))
    assert.deepEqual(payload, expected)
    assert.equal(origin, 'http://localhost')
    assert.equal(typeof request_id, 'string')
    send({ type: 'result', request_id, result })
    await flush()
  }
  try {
    const accepted = new Set(tags())
    assert.ok(accepted.size > 5)
    assert.equal(window.document.querySelector('script').getAttribute('src'), './panel.js')
    assert.equal(window.document.querySelector('link[rel="stylesheet"]').getAttribute('href'), './style.css')
    assert.match(read('style.css'), /\.oom-panel/)
    window.eval(read('panel.js'))
    assert.equal(requests[0]?.message.type, 'ready')
    send({ type: 'init', sdk: 3, plugin: {}, contribution: {}, settings: {}, migration_required: [],
      theme: { version: 1, colorScheme: 'dark' }, actions: [{ id: 'test-connection' }, { id: 'pick-path' }, { id: 'import' }] })
    await flush()
    assert.equal(requests.length, 1)
    if (name === 'connection') {
      await replyToClick('测试连接', { type: 'call', name: 'test-connection',
        arguments: { endpoint: '', port: 443, protocol: 'https', password: '' } }, { ok: true })
      assert.match(window.document.body.textContent, /连接成功/)
      window.document.querySelector('.n-base-selection').click()
      await flush()
      assert.ok(window.document.querySelector('.oom-overlay .n-base-select-menu'))
    } else {
      const task = { task_id: 'fixture-task', state: 'running' }
      await replyToClick('选择图片目录', { type: 'call', name: 'pick-path', arguments: {} }, { path: 'sample-path' })
      await replyToClick('开始导入', { type: 'call', name: 'import', arguments: { path: 'sample-path', selected: [] } }, task)
      await replyToClick('刷新进度', { type: 'task.get', task_id: task.task_id }, { ...task, progress: { percent: 50 } })
      assert.ok(window.document.querySelector('.n-progress'))
      await replyToClick('取消导入', { type: 'task.cancel', task_id: task.task_id }, { ...task, state: 'cancelled' })
      assert.match(window.document.body.textContent, /导入已取消/)
      findButton('查看导入说明').click()
      await flush()
      assert.ok(window.document.querySelector('.oom-overlay .n-modal'))
      assert.match(window.document.body.textContent, /导入后会保留原文件/)
    }
    const missing = tags().filter(tag => !accepted.has(tag)).map(tag => tag.getAttribute('cssr-id'))
    assert.deepEqual(missing, [], `${name} 缺少预收集样式`)
    assert.deepEqual(errors, [], `${name} 产生运行时错误`)
    console.log(`${name} 通过离线装包检查，复用 ${accepted.size} 个静态样式块。`)
  } finally { window.close() }
}
