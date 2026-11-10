const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// 内存 DOM、父窗口、时钟桩；不启动浏览器或网络。
function harness() {
  const elements = new Map();
  for (const id of ['config', 'port', 'hostname', 'secret', 'secret-operation', 'secret-state', 'transfer', 'inspect', 'save', 'start', 'status', 'error', 'address', 'pending', 'peers', 'stop', 'reconnect']) {
    elements.set(id, { value: '', textContent: '', disabled: false, hidden: false, checked: false, children: [], listeners: new Map(),
      addEventListener(name, callback) { this.listeners.set(name, callback); },
      replaceChildren() { this.children = []; }, appendChild(child) { this.children.push(child); } });
  }
  const messages = [], timers = new Map(); let receive, timerId = 0;
  const parent = { postMessage(value) { messages.push(JSON.parse(JSON.stringify(value))); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/ohmymeme_plugin_lan/ui/index.js'), 'utf8'), {
    parent, document: { getElementById: id => elements.get(id), documentElement: { style: {} }, createElement: () => ({ textContent: '' }) },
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
function task(state = 'running', values = {}) { return { task_id: 'owned', plugin_id: 'transport.lan', action_id: 'serve', generation: 7, state, progress: {}, ...values }; }
async function start(h) {
  const starting = h.click('start'); const saved = h.latest('call', 'save-settings'); assert.ok(saved);
  h.reply(saved, { ok: true }); await settle(); const serve = h.latest('call', 'serve'); assert.ok(serve);
  h.reply(serve, task()); await starting; return h.latest('task.get');
}

test('SDK2 ready/init 绑定父窗口，初始化只消费 masked secret 状态', () => {
  const h = harness(); assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.deliver({ type: 'init', sdk: 3, settings: { port: 1 } }, {}); h.deliver({ type: 'init', sdk: 1 });
  assert.equal(h.elements.get('port').value, '');
  h.initialize({ port: 17852, hostname: 'desktop', secret: { configured: true } });
  assert.equal(h.elements.get('port').value, 17852); assert.equal(h.elements.get('secret').value, '');
  assert.equal(h.elements.get('secret-operation').value, 'keep'); assert.equal(h.elements.get('transfer').checked, false);
  assert.match(h.elements.get('secret-state').textContent, /不回显/); assert.equal(h.elements.get('config').disabled, false);
});

test('先保存显式 secretpatch 再启动 task；传输开关仅作为运行参数', async () => {
  const h = harness(); h.initialize(); h.elements.get('secret-operation').value = 'set'; h.elements.get('secret').value = 'once-secret'; h.elements.get('transfer').checked = true;
  const get = await start(h);
  assert.deepEqual(h.latest('call', 'save-settings').arguments, { port: 17852, hostname: '', secret: { operation: 'set', value: 'once-secret' } });
  assert.deepEqual(h.latest('call', 'serve').arguments, { allow_secret_config: true });
  assert.equal(h.elements.get('secret').value, ''); assert.equal(h.elements.get('config').disabled, true);
  h.reply(get, task('running', { progress: { status: 'running', port: 17852, ip: '192.168.1.2', allow_secret_config: true, pending_devices: [{ name: '<untrusted>', addr: '10.0.0.1' }], approved_peers: [{ name: 'phone' }] } })); await settle();
  assert.match(h.elements.get('address').textContent, /192.168.1.2:17852/);
  assert.equal(h.elements.get('pending').children[0].textContent, '<untrusted> · 10.0.0.1');
  assert.equal(h.elements.get('peers').children[0].textContent, 'phone');
  assert.equal(h.messages.some(m => m.name === 'confirm-device'), false);
});

test('停止保留 task_id，直到线程排空终态才恢复配置表单', async () => {
  const h = harness(); h.initialize(); const get = await start(h);
  const stopping = h.click('stop'); assert.equal(h.latest('task.cancel').task_id, 'owned');
  h.reply(h.latest('task.cancel'), task('running', { cancel_requested: true })); await stopping;
  assert.equal(h.elements.get('config').disabled, true);
  h.reply(get, task('running', { progress: { status: 'cancelling' } })); await settle();
  const polling = h.tick(); h.reply(h.latest('task.get'), task('cancelled')); await polling;
  assert.equal(h.elements.get('config').disabled, false); assert.equal(h.elements.get('stop').disabled, true);
  assert.match(h.elements.get('status').textContent, /会话已退出/);
});

test('错误来源和 request_id 无效；轮询中断保留服务任务、支持重连', async () => {
  const h = harness(); h.initialize(); const get = await start(h);
  h.reply(get, task('completed'), {}); h.deliver({ type: 'result', request_id: 'forged', result: task('completed') }); await settle();
  assert.equal(h.elements.get('config').disabled, true);
  h.deliver({ type: 'error', request_id: get.request_id, error: '连接中断' }); await settle();
  assert.equal(h.elements.get('reconnect').hidden, false); assert.equal(h.elements.get('config').disabled, true);
  h.click('reconnect'); h.reply(h.latest('task.get'), task('failed', { error: 'worker 已退出' })); await settle();
  assert.equal(h.elements.get('config').disabled, false); assert.match(h.elements.get('error').textContent, /已退出/);
});

test('保存失败也清空密钥，不启动服务；clear 与 keep 不附带 value', async () => {
  for (const operation of ['set', 'clear', 'keep']) {
    const h = harness(); h.initialize(); h.elements.get('secret-operation').value = operation; h.elements.get('secret').value = 'secret';
    const starting = h.click('start'); const saved = h.latest('call', 'save-settings');
    if (operation !== 'set') assert.deepEqual(saved.arguments.secret, { operation });
    h.deliver({ type: 'error', request_id: saved.request_id, error: '保存失败' }); await starting;
    assert.equal(h.elements.get('secret').value, ''); assert.equal(h.latest('call', 'serve'), undefined); assert.equal(h.elements.get('config').disabled, false);
  }
});

test('能力检测不启动 serve，缺 crypto 显示明确提示', async () => {
  const h = harness(); h.initialize(); const inspecting = h.click('inspect');
  h.reply(h.latest('call', 'inspect'), { available: false, protocol: 1 }); await inspecting;
  assert.match(h.elements.get('status').textContent, /缺少 cryptography/); assert.equal(h.latest('call', 'serve'), undefined);
});
