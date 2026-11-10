const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

// 独立插件 UI 的内存 DOM/消息桩，不导入邻包。
function harness() {
  const elements = new Map();
  for (const id of ['config', 'cancel', 'adb', 'download', 'inspect', 'tool', 'help', 'export', 'progress', 'status', 'error', 'reconnect', 'instructions']) elements.set(id, {
    value: '', checked: false, textContent: '', disabled: false, hidden: false, listeners: new Map(),
    addEventListener(name, callback) { this.listeners.set(name, callback); }
  });
  const messages = [], timers = new Map(); let receive, next = 0;
  const parent = { postMessage(value) { messages.push(JSON.parse(JSON.stringify(value))); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/ohmymeme_plugin_qq_mobile/ui/index.js'), 'utf8'), {
    parent, document: { getElementById: id => elements.get(id), documentElement: { style: {} } },
    window: { addEventListener(name, callback) { receive = callback; } },
    setTimeout(callback, delay) { const id = ++next; timers.set(id, { callback, delay }); return id; }, clearTimeout(id) { timers.delete(id); }
  });
  const send = (data, source = parent) => receive({ data, source });
  return { elements, messages, timers, send,
    initialize: settings => send({ type: 'init', sdk: 3, settings }),
    click: id => elements.get(id).listeners.get('click')(),
    latest: (type, name) => messages.findLast(value => value.type === type && (!name || value.name === name)),
    reply: (request, result, source = parent) => send({ type: 'result', request_id: request.request_id, result }, source),
    reject: (request, error) => send({ type: 'error', request_id: request.request_id, error })
  };
}
async function settle() { for (let i = 0; i < 10; i++) await Promise.resolve(); }
async function start(h) {
  const operation = h.click('export'); h.reply(h.latest('call', 'save-settings'), {}); await settle();
  h.reply(h.latest('call', 'export'), { task_id: 'owned' }); await operation; await settle(); return h.latest('task.get');
}
test('SDK2 初始化父窗口绑定且不能重复覆写', async () => {
  const h = harness(); assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.send({ type: 'init', sdk: 1, settings: { adb_path: 'old' } });
  h.send({ type: 'init', sdk: 3, settings: { adb_path: 'forged' } }, {});
  await h.click('inspect'); assert.equal(h.messages.length, 1);
  h.initialize({ adb_path: 'chosen', allow_download: true }); h.initialize({ adb_path: 'duplicate' });
  assert.equal(h.elements.get('adb').value, '已选择，重新选择可更改'); assert.equal(h.elements.get('download').checked, true);
});
test('帮助使用文本返回，错误请求归属和失败保存不启动', async () => {
  const h = harness(); h.initialize({}); const help = h.click('help'); const request = h.latest('call', 'help');
  h.reply(request, { text: '<script>not executable</script>' }, {}); await settle(); assert.equal(h.elements.get('instructions').textContent, '');
  h.reply(request, { text: '<script>not executable</script>' }); await help; assert.match(h.elements.get('instructions').textContent, /<script>/);
  const operation = h.click('export'); h.reject(h.latest('call', 'save-settings'), '配置失败'); await operation;
  assert.equal(h.latest('call', 'export'), undefined); assert.equal(h.elements.get('config').disabled, false);
});
test('ZIP 任务取消在确认终态前锁定，完成显示保存路径', async () => {
  const h = harness(); h.initialize({}); const get = await start(h);
  assert.deepEqual(h.latest('call', 'export').arguments, {}); assert.equal(h.elements.get('config').disabled, true);
  const operation = h.click('cancel'); const cancel = h.latest('task.cancel'); assert.equal(cancel.task_id, 'owned');
  h.reply(cancel, {}); await operation; assert.equal(h.elements.get('config').disabled, true);
  h.reply(get, { state: 'completed', result: { message: 'ZIP 导出完成', progress: 100, zip_path: 'fixture.zip' } }); await settle();
  assert.match(h.elements.get('status').textContent, /fixture.zip/); assert.equal(h.elements.get('config').disabled, false);
});
test('轮询失败保留任务，重连能收到取消终态', async () => {
  const h = harness(); h.initialize({}); const get = await start(h);
  h.reject(get, '断线'); await settle(); assert.equal(h.elements.get('reconnect').hidden, false);
  const before = h.messages.length; await h.click('export'); assert.equal(h.messages.length, before);
  const reconnect = h.click('reconnect'); h.reply(h.latest('task.get'), { state: 'cancelled' }); await reconnect; await settle();
  assert.equal(h.elements.get('status').textContent, '已取消'); assert.equal(h.elements.get('cancel').disabled, true);
});
test('缺工具诊断优先于 worker 通用错误', async () => {
  const h = harness(); h.initialize({}); const get = await start(h);
  h.reply(get, { state: 'failed', error: 'plugin action failed', progress: { status: 'error', error_code: 'adb_missing_or_changed', error: '请显式选择 ADB' } });
  await settle(); assert.equal(h.elements.get('error').textContent, '[adb_missing_or_changed] 请显式选择 ADB');
  assert.equal(h.elements.get('config').disabled, false);
});
test('下载授权仅随显式导出保存，状态检查不启动导出', async () => {
  const h = harness(); h.initialize({ allow_download: false });
  h.elements.get('download').checked = true;
  assert.equal(h.messages.length, 1);
  const checking = h.click('inspect'); h.reply(h.latest('call', 'inspect'), { message: '缺工具' }); await checking;
  assert.equal(h.latest('call', 'save-settings'), undefined);
  assert.equal(h.latest('call', 'export'), undefined);
  const get = await start(h);
  assert.equal(h.latest('call', 'save-settings').arguments.allow_download, true);
  h.reply(get, { state: 'completed', result: { message: 'ZIP 导出完成', tool_notice: '运行时下载不代表正式发布验证' } });
  await settle(); assert.match(h.elements.get('status').textContent, /不代表正式发布验证/);
});
