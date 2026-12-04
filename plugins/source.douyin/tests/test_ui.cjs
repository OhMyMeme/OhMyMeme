const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// 仅在内存 DOM 与时钟桩执行脚本，禁止浏览器、网络和子进程。
function harness() {
  const elements = new Map();
  for (const id of ['config', 'cookie', 'cookie-format', 'start', 'cancel', 'reconnect', 'status', 'error', 'progress']) {
    elements.set(id, { value: '', textContent: '', disabled: false, hidden: false, focused: false, attributes: new Map(),
      focus() { this.focused = true; }, setAttribute(name, value) { this.attributes.set(name, value); },
      listeners: new Map(), addEventListener(name, callback) { this.listeners.set(name, callback); } });
  }
  const messages = [], timers = new Map();
  let receive, timerId = 0;
  const parent = { postMessage(value) { messages.push(JSON.parse(JSON.stringify(value))); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/ohmymeme_plugin_douyin/ui/index.js'), 'utf8'), {
    parent, document: { getElementById: id => elements.get(id), documentElement: { style: {} } },
    window: { addEventListener(name, callback) { receive = callback; } },
    setTimeout(callback, delay) { const id = ++timerId; timers.set(id, { callback, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
  });
  const deliver = (data, source = parent) => receive({ data, source });
  const latest = (type, name) => messages.findLast(m => m.type === type && (!name || m.name === name));
  const reply = (request, result, source = parent) => deliver({ type: 'result', request_id: request.request_id, result }, source);
  const click = id => elements.get(id).listeners.get('click')();
  const initialize = () => deliver({ type: 'init', sdk: 3, settings: {} });
  const input = (value, inputType) => { const field = elements.get('cookie'); field.value = value; field.listeners.get('input')({ inputType }); };
  const tick = () => { const [id, timer] = [...timers.entries()].find(([, t]) => t.delay === 300); timers.delete(id); return timer.callback(); };
  return { elements, messages, timers, parent, deliver, latest, reply, click, initialize, input, tick };
}
async function settle() { for (let index = 0; index < 8; index++) await Promise.resolve(); }
function task(state = 'running', values = {}) { return { task_id: 'owned', plugin_id: 'source.douyin', action_id: 'import', generation: 7, state, progress: {}, ...values }; }
async function start(h) { const cookie = 'fixture=once==; empty=;'; h.input(cookie, 'insertFromPaste'); const starting = h.click('start'); const request = h.latest('call', 'import'); assert.equal(request.arguments.cookie, cookie); assert.equal(h.elements.get('cookie').value, ''); h.reply(request, task()); await starting; return h.latest('task.get'); }

test('ready/init 绑定父窗口和 SDK2，错误来源/版本不放行', () => {
  const h = harness(); assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.deliver({ type: 'init', sdk: 3 }, {}); h.deliver({ type: 'init', sdk: 1 });
  assert.equal(h.elements.get('status').textContent, '');
  h.initialize(); assert.equal(h.elements.get('config').disabled, false);
});

test('Cookie 仅 actionarguments，进度与中文错误提示通过 task.get', async () => {
  const h = harness(); h.initialize(); const get = await start(h);
  h.reply(get, task('running', { progress: { progress: 42, message: '下载中 42/100' } })); await settle();
  assert.equal(h.elements.get('progress').value, 42); assert.equal(h.elements.get('config').disabled, true);
  const polling = h.tick(); h.reply(h.latest('task.get'), task('completed', { result: { status: 'error', error_code: 'login_failed', error: 'fixture=once==', message: 'fixture=once==' } })); await polling;
  assert.equal(h.elements.get('error').textContent, '登录失败，请重新粘贴 Cookie'); assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('status').textContent, '下载失败');
  assert.equal(h.messages.some(m => m.name === 'save-settings'), false);
});

test('只在粘贴后显示本地格式结果，错误内容不提交也不回显', async () => {
  const h = harness(); h.initialize();
  const hint = h.elements.get('cookie-format'), field = h.elements.get('cookie');
  h.input('private fixture', 'insertText'); assert.equal(hint.textContent, '');
  h.input('private fixture', 'insertFromPaste');
  assert.equal(hint.textContent, '请粘贴「名称=值」格式的 Cookie');
  assert.equal(field.attributes.get('aria-invalid'), 'true');
  await h.click('start'); assert.equal(field.focused, true);
  assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.input('sample=value==; empty=;', 'insertFromPaste');
  assert.equal(hint.textContent, 'Cookie 格式正确');
  h.input('', 'deleteContentBackward'); assert.equal(hint.textContent, '');
});

test('忽略错误 request_id/来源，轮询失败保留任务、取消排空后才放行', async () => {
  const h = harness(); h.initialize(); const get = await start(h);
  h.reply(get, task('completed'), {}); h.deliver({ type: 'result', request_id: 'forged', result: task('completed') }); await settle();
  assert.equal(h.elements.get('config').disabled, true);
  h.deliver({ type: 'error', request_id: get.request_id, error: '连接中断' }); await settle();
  assert.equal(h.elements.get('reconnect').hidden, false); assert.equal(h.elements.get('config').disabled, true);
  h.click('reconnect'); const next = h.latest('task.get');
  const cancelling = h.click('cancel'); assert.equal(h.latest('task.cancel').task_id, 'owned');
  h.reply(h.latest('task.cancel'), task('running', { cancel_requested: true })); await cancelling;
  assert.equal(h.elements.get('config').disabled, true);
  h.reply(next, task('cancelled')); await settle(); assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('cancel').disabled, true);
});

test('启动失败也清空 Cookie 并恢复表单', async () => {
  const h = harness(); h.initialize(); h.input('fixture=private', 'insertFromPaste');
  const starting = h.click('start'); const request = h.latest('call', 'import');
  h.deliver({ type: 'error', request_id: request.request_id, error: 'fixture=private' }); await starting;
  assert.equal(h.elements.get('cookie').value, ''); assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('error').textContent, '无法开始下载，请重新粘贴 Cookie 后重试');
});
