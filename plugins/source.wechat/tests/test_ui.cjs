const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// 手工 DOM/消息桩不启动浏览器；账号、取消与任务归属按 SDK2 流程测试。
function harness() {
  const elements = new Map();
  for (const id of ['config', 'root', 'account', 'helper', 'hash', 'url', 'pick', 'inspect', 'tool-settings', 'tool', 'scan', 'start', 'cancel', 'reconnect', 'status', 'error', 'progress']) {
    elements.set(id, { value: '', textContent: '', disabled: false, hidden: id === 'tool-settings', open: false, children: [],
      listeners: new Map(), addEventListener(name, callback) { this.listeners.set(name, callback); },
      replaceChildren(...children) { this.children = children; this.value = ''; }, appendChild(child) { this.children.push(child); } });
  }
  const messages = [], timers = new Map(); let receive, timerId = 0;
  const parent = { postMessage(value) { messages.push(JSON.parse(JSON.stringify(value))); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/ohmymeme_plugin_wechat/ui/index.js'), 'utf8'), {
    parent, document: { getElementById: id => elements.get(id), documentElement: { style: {} }, createElement: () => ({ value: '', textContent: '' }) },
    window: { addEventListener(name, callback) { receive = callback; } },
    setTimeout(callback, delay) { const id = ++timerId; timers.set(id, { callback, delay }); return id; }, clearTimeout(id) { timers.delete(id); },
  });
  const deliver = (data, source = parent) => receive({ data, source });
  const latest = (type, name) => messages.findLast(m => m.type === type && (!name || m.name === name));
  const reply = (request, result, source = parent) => deliver({ type: 'result', request_id: request.request_id, result }, source);
  const click = id => elements.get(id).listeners.get('click')();
  const initialize = (settings = {}) => deliver({ type: 'init', sdk: 3, settings });
  const tick = () => { const [id, timer] = [...timers.entries()].find(([, t]) => t.delay === 300); timers.delete(id); return timer.callback(); };
  return { elements, messages, parent, deliver, latest, reply, click, initialize, tick };
}
async function settle() { for (let i = 0; i < 8; i++) await Promise.resolve(); }
function task(state = 'running', values = {}) { return { task_id: 'owned', plugin_id: 'source.wechat', action_id: 'import', generation: 7, state, progress: {}, ...values }; }
async function start(h, action = 'start') {
  const starting = h.click(action); const saved = h.latest('call', 'save-settings'); assert.ok(saved);
  h.reply(saved, {}); await settle(); const request = h.latest('call', action === 'scan' ? 'scan' : 'import');
  h.reply(request, task()); await starting; return h.latest('task.get');
}

test('ready/init 校验来源及 SDK，根目录与工具设置由插件消费', () => {
  const h = harness(); assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.deliver({ type: 'init', sdk: 3, settings: { user_root: 'forged' } }, {}); h.deliver({ type: 'init', sdk: 1 });
  assert.equal(h.elements.get('root').value, '');
  h.initialize({ user_root: 'fixture', helper_path: 'tool.exe', helper_sha256: 'a'.repeat(64), helper_url: 'https://example.com/helper' });
  assert.equal(h.elements.get('root').value, '已选择，重新选择可更改'); assert.equal(h.elements.get('helper').value, '已选择，重新选择可更改'); assert.equal(h.elements.get('config').disabled, false);
});

test('目录选择及多账号选择，缺少选择拒绝启动', async () => {
  const h = harness(); h.initialize(); const picking = h.click('pick');
  h.reply(h.latest('call', 'pick-path'), { grant_id: 'opaque', display_path: 'chosen', environment: { status: 'supported', accounts: [{ id: 'one', path: 'p1', status: 'supported' }, { id: 'two', path: 'p2', status: 'encrypted_index' }] } }); await picking;
  assert.equal(h.elements.get('root').value, 'chosen'); assert.equal(h.elements.get('account').children.length, 3);
  const account = h.elements.get('account'), tools = h.elements.get('tool-settings');
  assert.equal(tools.hidden, true);
  await h.click('start'); assert.equal(h.latest('call', 'save-settings'), undefined); assert.match(h.elements.get('error').textContent, /选择/);
  account.value = 'two'; account.listeners.get('change')(); assert.equal(tools.hidden, false);
  tools.open = true;
  account.value = 'one'; account.listeners.get('change')(); assert.equal(tools.hidden, true); assert.equal(tools.open, false);
  account.value = 'two'; account.listeners.get('change')(); const get = await start(h);
  assert.equal(h.latest('call', 'import').arguments.account_path, 'two');
  h.reply(get, task('completed', { result: { status: 'done', message: '导入完成', progress: 100 } })); await settle();
  assert.equal(h.elements.get('config').disabled, false);
});

test('唯一账号沿用自动选择，重新选择目录后清除工具设置展示', async () => {
  const h = harness(); h.initialize();
  const account = h.elements.get('account'), tools = h.elements.get('tool-settings');
  assert.equal(tools.hidden, true);
  const inspecting = h.click('inspect');
  h.reply(h.latest('call', 'inspect'), { accounts: [{ id: 'fixture', status: 'encrypted_index' }] });
  await inspecting;
  assert.equal(account.value, ''); assert.match(account.children[0].textContent, /fixture.*自动选择/);
  assert.equal(tools.hidden, false);
  const picking = h.click('pick');
  h.reply(h.latest('call', 'pick-path'), { display_path: 'new', environment: { accounts: [{ id: 'plain', status: 'supported' }] } });
  await picking;
  assert.match(account.children[0].textContent, /plain.*自动选择/);
  assert.equal(tools.hidden, true);
  const get = await start(h, 'scan');
  assert.equal(h.latest('call', 'scan').arguments.account_path, '');
  h.reply(get, task('completed')); await settle();
});

test('仅扫描、工具路径与哈希保存，错误进度保留中文处理建议', async () => {
  const h = harness(); h.initialize();
  const inspecting = h.click('inspect');
  h.reply(h.latest('call', 'inspect'), { accounts: [{ id: 'fixture', status: 'encrypted_index' }] }); await inspecting;
  const tool = h.click('tool'); h.reply(h.latest('call', 'pick-tool'), { grant_id: 'opaque-tool', display_path: 'selected.exe' }); await tool;
  h.elements.get('hash').value = 'b'.repeat(64); const get = await start(h, 'scan');
  assert.equal(h.latest('call', 'save-settings').arguments.helper_path, undefined);
  assert.equal(h.latest('call', 'save-settings').arguments.helper_sha256, 'b'.repeat(64));
  h.reply(get, task('completed', { result: { status: 'error', error: '缺少哈希', error_code: 'helper_hash_missing' } })); await settle();
  assert.match(h.elements.get('error').textContent, /真实 SHA-256/); assert.equal(h.elements.get('config').disabled, false);
});

test('轮询失败重连保留归属，取消请求不是终态', async () => {
  const h = harness(); h.initialize(); const get = await start(h);
  h.reply(get, task('completed'), {}); h.deliver({ type: 'result', request_id: 'forged', result: task('completed') }); await settle();
  assert.equal(h.elements.get('config').disabled, true);
  h.deliver({ type: 'error', request_id: get.request_id, error: '中断' }); await settle(); assert.equal(h.elements.get('reconnect').hidden, false);
  h.click('reconnect'); const next = h.latest('task.get'); const cancelling = h.click('cancel');
  h.reply(h.latest('task.cancel'), task('running', { cancel_requested: true })); await cancelling;
  assert.equal(h.elements.get('config').disabled, true); h.reply(next, task('running', { progress: { progress: 30, message: '正在退出' } })); await settle();
  assert.equal(h.elements.get('progress').value, 30); const polling = h.tick(); h.reply(h.latest('task.get'), task('cancelled')); await polling;
  assert.equal(h.elements.get('config').disabled, false); assert.equal(h.elements.get('cancel').disabled, true);
});
