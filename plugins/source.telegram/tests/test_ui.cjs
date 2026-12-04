const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// 仅用内存 DOM、消息与时钟桩执行插件脚本，不启动浏览器或子进程。
function harness() {
  const elements = new Map();
  for (const id of ['config', 'cancel', 'tdata', 'passcode', 'convert', 'ffmpeg',
    'status', 'error', 'progress', 'elapsed', 'reconnect', 'pick',
    'inspect', 'tool', 'start', 'suggestions', 'candidates', 'tool-settings']) {
    elements.set(id, { value: '', textContent: '', checked: true, disabled: false,
      hidden: true, listeners: new Map(), children: [],
      addEventListener(name, callback) { this.listeners.set(name, callback); },
      replaceChildren() { this.children = []; },
      appendChild(item) { this.children.push(item); } });
  }
  const messages = [];
  const timers = new Map();
  let timerId = 0;
  let receive;
  const parent = { postMessage(value) { messages.push(JSON.parse(JSON.stringify(value))); } };
  const sandbox = {
    parent,
    document: { getElementById: id => elements.get(id), createElement: () => ({}), documentElement: { style: {} } },
    window: { addEventListener(name, callback) { assert.equal(name, 'message'); receive = callback; } },
    setTimeout(callback, delay) { const id = ++timerId; timers.set(id, { callback, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,
    '../src/ohmymeme_plugin_telegram/ui/index.js'), 'utf8'), sandbox);
  const deliver = (data, source = parent) => receive({ data, source });
  const latest = (type, name) => messages.findLast(m => m.type === type && (!name || m.name === name));
  const reply = (request, result, source = parent) => deliver({ type: 'result', request_id: request.request_id, result }, source);
  const reject = (request, error) => deliver({ type: 'error', request_id: request.request_id, error });
  const click = id => elements.get(id).listeners.get('click')();
  const initialize = (settings = {}) => deliver({ type: 'init', sdk: 3, settings });
  const pollTick = () => {
    const entry = [...timers.entries()].find(([, timer]) => timer.delay === 300);
    assert.ok(entry, '应仅为活动任务安排后续轮询');
    timers.delete(entry[0]);
    return entry[1].callback();
  };
  return { elements, messages, timers, parent, deliver, latest, reply, reject,
    click, initialize, pollTick };
}

// 等待跨 vm 的 Promise 微任务，不使用实际延时或网络。
async function settle() { for (let index = 0; index < 8; index++) await Promise.resolve(); }
async function ready(h, settings = {}) {
  h.initialize({ tdata_path: 'saved-grant', ...settings });
  h.reply(h.latest('call', 'inspect'), { path: 'authorized-tdata', valid: true, candidates: [] });
  await settle();
}

// 模拟父 ExtensionSlot 的任务信封，身份和代次由父窗口校验。
function task(task_id, values = {}) {
  return { task_id, plugin_id: 'source.telegram', action_id: 'import', generation: 7,
    state: 'running', result: null, progress: {}, error: '', ...values };
}

async function start(h, id = 'task-one', password = 'once') {
  h.elements.get('passcode').value = password;
  const starting = h.click('start');
  const saved = h.latest('call', 'save-settings');
  assert.ok(saved);
  assert.equal(h.elements.get('passcode').value, '');
  assert.equal(Object.hasOwn(saved.arguments, 'passcode'), false);
  h.reply(saved, {});
  await settle();
  const imported = h.latest('call', 'import');
  assert.equal(imported.arguments.passcode, password);
  h.reply(imported, task(id));
  await starting;
  await settle();
  return h.latest('task.get');
}

test('SDK2 ready/init 仅接受当前父窗口，错误版本不初始化', () => {
  const h = harness();
  assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.deliver({ type: 'init', sdk: 3, settings: { tdata_path: 'forged' } }, {});
  h.deliver({ type: 'init', sdk: 1, settings: { tdata_path: 'old' } });
  assert.equal(h.elements.get('tdata').value, '');
  h.initialize({ tdata_path: 'fixture-tdata', convert_webm: false, ffmpeg_path: 'chosen-tool' });
  assert.equal(h.elements.get('tdata').value, '已选择，重新选择可更改');
  assert.equal(h.elements.get('convert').checked, false);
  assert.equal(h.elements.get('ffmpeg').value, '已选择，重新选择可更改');
  assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('tool-settings').hidden, true);
  assert.deepEqual(h.latest('call', 'inspect').arguments, {});
  h.initialize({ tdata_path: 'duplicate' });
  assert.equal(h.elements.get('tdata').value, '已选择，重新选择可更改');
});

test('仅匹配父窗口 request_id，读取 task.progress 的数字和中文 message', async () => {
  const h = harness();
  await ready(h);
  h.elements.get('passcode').value = 'ephemeral';
  const starting = h.click('start');
  const saved = h.latest('call', 'save-settings');
  h.reply(saved, {}, {});
  h.deliver({ type: 'result', request_id: 'unknown', result: {} });
  await settle();
  assert.equal(h.latest('call', 'import'), undefined);
  h.reply(saved, {});
  await settle();
  h.reply(h.latest('call', 'import'), task('owned'));
  await starting;
  const get = h.latest('task.get');
  assert.equal(get.task_id, 'owned');
  h.reply(get, task('owned', { progress: { status: 'decrypting', progress: 42,
    message: '正在解密: 42/100', elapsed_s: 5 } }));
  await settle();
  assert.equal(h.elements.get('progress').value, 42);
  assert.equal(h.elements.get('status').textContent, '正在解密: 42/100');
  assert.match(h.elements.get('elapsed').textContent, /已用 5秒/);
  assert.equal(h.elements.get('config').disabled, true);
  const polling = h.pollTick();
  h.reply(h.latest('task.get'), task('owned', { state: 'failed', error: 'RemoteError',
    progress: { status: 'error', progress: 42, error_code: 'no_ffmpeg', error: '请选择工具文件' } }));
  await polling;
  assert.equal(h.elements.get('error').textContent, '[no_ffmpeg] 请选择工具文件');
  assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('tool-settings').hidden, false);
  assert.equal(h.latest('call', 'pick-tool'), undefined);
  const picking = h.click('tool');
  h.reply(h.latest('call', 'pick-tool'), { grant_id: 'ffmpeg-grant', display_path: 'fixture-tool' });
  await picking;
  const next = await start(h, 'tool-retry', '');
  assert.equal(next.task_id, 'tool-retry');
  assert.deepEqual(h.latest('call', 'save-settings').arguments, { ffmpeg_path: 'ffmpeg-grant', convert_webm: true });
});

test('缺目录时提示候选位置，选择后自动检测且旧结果无法覆盖', async () => {
  const h = harness();
  h.initialize();
  h.reply(h.latest('call', 'inspect'), { valid: false, error: '请选择 tdata 目录。', candidates: ['<fixture>'] });
  await settle();
  assert.equal(h.elements.get('candidates').children[0].textContent, '<fixture>');
  assert.equal(h.elements.get('suggestions').hidden, false);
  assert.equal(h.elements.get('start').disabled, true);
  assert.equal(h.latest('call', 'pick-path'), undefined);
  const checking = h.click('inspect');
  const old = h.latest('call', 'inspect');
  h.elements.get('passcode').value = 'old-directory-only';
  const picking = h.click('pick');
  h.reply(h.latest('call', 'pick-path'), { grant_id: 'new-grant', display_path: 'new' });
  await picking;
  assert.equal(h.elements.get('passcode').value, '');
  const current = h.latest('call', 'inspect');
  assert.deepEqual(current.arguments, { tdata_path: 'new-grant' });
  h.reply(current, { valid: true, path: 'new', candidates: [] });
  h.reply(old, { valid: true, path: 'old', candidates: [] });
  await checking;
  assert.equal(h.elements.get('tdata').value, 'new');
  assert.equal(h.elements.get('suggestions').hidden, true);
  assert.equal(h.latest('call', 'save-settings'), undefined);
  assert.equal(h.latest('call', 'pick-tool'), undefined);
  await start(h);
  assert.deepEqual(h.latest('call', 'save-settings').arguments, { tdata_path: 'new-grant', convert_webm: true });
});

test('连续保存/开始使用当前选项，任务密码及时清空且不复用于下次', async () => {
  const h = harness();
  await ready(h, { tdata_path: 'first', convert_webm: true });
  const first = await start(h);
  h.reply(first, task('task-one', { state: 'completed', result: {
    status: 'done', progress: 100, message: '导入完成', imported: 1 } }));
  await settle();
  h.elements.get('tdata').value = 'second';
  h.elements.get('convert').checked = false;
  h.elements.get('ffmpeg').value = 'chosen-file';
  const second = await start(h, 'task-two', '');
  const saved = h.latest('call', 'save-settings');
  assert.deepEqual(saved.arguments, { convert_webm: false });
  assert.equal(second.task_id, 'task-two');
  assert.equal(h.elements.get('passcode').value, '');
  const ids = h.messages.filter(m => m.request_id).map(m => m.request_id);
  assert.equal(new Set(ids).size, ids.length);
});

test('保存或启动失败均清空瞬时密码且不提前启动导入', async () => {
  for (const failure of ['save-settings', 'import']) {
    const h = harness();
    await ready(h);
    h.elements.get('passcode').value = 'do-not-retain';
    const starting = h.click('start');
    const saved = h.latest('call', 'save-settings');
    if (failure === 'save-settings') h.reject(saved, '配置保存失败');
    else {
      h.reply(saved, {});
      await settle();
      h.reject(h.latest('call', 'import'), '任务启动失败');
    }
    await starting;
    assert.equal(h.elements.get('passcode').value, '');
    assert.equal(h.elements.get('config').disabled, false);
    assert.match(h.elements.get('error').textContent, /失败/);
    if (failure === 'save-settings') assert.equal(h.latest('call', 'import'), undefined);
  }
});

test('task.cancel 保持当前任务归属，直到 task.get 确认取消后才允许新任务', async () => {
  const h = harness();
  await ready(h);
  const get = await start(h, 'cancel-owned');
  const cancelling = h.click('cancel');
  const cancel = h.latest('task.cancel');
  assert.equal(cancel.task_id, 'cancel-owned');
  h.reply(cancel, task('cancel-owned', { cancel_requested: true }));
  await cancelling;
  assert.equal(h.elements.get('config').disabled, true);
  assert.equal(h.messages.filter(m => m.type === 'task.get').length, 1);
  h.reply(get, task('cancel-owned', { cancel_requested: true,
    progress: { status: 'converting', progress: 10, message: '正在取消' } }));
  await settle();
  const polling = h.pollTick();
  h.reply(h.latest('task.get'), task('cancel-owned', { state: 'cancelled' }));
  await polling;
  assert.equal(h.elements.get('status').textContent, '已取消');
  assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('cancel').disabled, true);
});
