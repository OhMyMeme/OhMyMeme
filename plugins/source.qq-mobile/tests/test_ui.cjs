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
async function initialize(h) {
  h.initialize({}); h.reply(h.latest('call', 'inspect'), { message: 'ADB 文件已校验' }); await settle();
}
async function start(h, taskId = 'owned') {
  const operation = h.click('export'); h.reply(h.latest('call', 'save-settings'), {}); await settle();
  h.reply(h.latest('call', 'export'), { task_id: taskId }); await operation; await settle(); return h.latest('task.get');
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
  const h = harness(); await initialize(h); const help = h.click('help'); const request = h.latest('call', 'help');
  h.reply(request, { text: '<script>not executable</script>' }, {}); await settle(); assert.equal(h.elements.get('instructions').textContent, '');
  h.reply(request, { text: '<script>not executable</script>' }); await help; assert.match(h.elements.get('instructions').textContent, /<script>/);
  const operation = h.click('export'); h.reject(h.latest('call', 'save-settings'), '配置失败'); await operation;
  assert.equal(h.latest('call', 'export'), undefined); assert.equal(h.elements.get('config').disabled, false);
});
test('ZIP 任务取消在确认终态前锁定，完成显示保存路径', async () => {
  const h = harness(); await initialize(h); const get = await start(h);
  assert.deepEqual(h.latest('call', 'export').arguments, {}); assert.equal(h.elements.get('config').disabled, true);
  const operation = h.click('cancel'); const cancel = h.latest('task.cancel'); assert.equal(cancel.task_id, 'owned');
  h.reply(cancel, {}); await operation; assert.equal(h.elements.get('config').disabled, true);
  h.reply(get, { state: 'completed', result: { message: 'ZIP 导出完成', progress: 100, zip_path: 'fixture.zip' } }); await settle();
  assert.match(h.elements.get('status').textContent, /fixture.zip/); assert.equal(h.elements.get('config').disabled, false);
});
test('轮询失败保留任务，重连能收到取消终态', async () => {
  const h = harness(); await initialize(h); const get = await start(h);
  h.reject(get, '断线'); await settle(); assert.equal(h.elements.get('reconnect').hidden, false);
  const before = h.messages.length; await h.click('export'); assert.equal(h.messages.length, before);
  const reconnect = h.click('reconnect'); h.reply(h.latest('task.get'), { state: 'cancelled' }); await reconnect; await settle();
  assert.equal(h.elements.get('status').textContent, '已取消'); assert.equal(h.elements.get('cancel').disabled, true);
});
test('缺工具诊断优先于 worker 通用错误', async () => {
  const h = harness(); await initialize(h); const get = await start(h);
  h.reply(get, { state: 'failed', error: 'plugin action failed', progress: { status: 'error', error_code: 'adb_missing_or_changed', error: '请显式选择 ADB' } });
  await settle(); assert.equal(h.elements.get('error').textContent, '[adb_missing_or_changed] 请显式选择 ADB');
  assert.equal(h.elements.get('config').disabled, false);
});
test('ZIP 临时文件失败后等到任务终态，再允许重新导出', async () => {
  const h = harness(); await initialize(h); const get = await start(h);
  const progress = { status: 'error', message: 'ZIP 导出失败', error_code: 'qq_mobile_export_failed', error: 'ZIP 临时文件不可写' };
  h.reply(get, { state: 'running', result: null, progress }); await settle();
  assert.equal(h.elements.get('config').disabled, true);
  const [timerId, timer] = [...h.timers].find(([, timer]) => timer.delay === 300);
  h.timers.delete(timerId); timer.callback();
  const next = h.latest('task.get'); assert.notEqual(next.request_id, get.request_id);
  h.reply(next, { state: 'failed', result: null, error: 'WorkerError', progress }); await settle();
  assert.equal(h.elements.get('status').textContent, 'ZIP 导出失败');
  assert.equal(h.elements.get('error').textContent, '[qq_mobile_export_failed] ZIP 临时文件不可写');
  assert.equal(h.elements.get('config').disabled, false);
  assert.equal(h.elements.get('cancel').disabled, true);
  assert.equal(h.timers.size, 0);
  const previousSave = h.latest('call', 'save-settings');
  const retry = start(h, 'retry');
  assert.notEqual(h.latest('call', 'save-settings').request_id, previousSave.request_id);
  const retryGet = await retry;
  assert.equal(retryGet.task_id, 'retry');
  h.reply(retryGet, { state: 'completed', result: { message: 'ZIP 导出完成' } }); await settle();
  assert.equal(h.elements.get('error').textContent, '');
});
test('打开页面仅启动静态工具检查，下载授权仅随显式导出保存', async () => {
  const h = harness(); h.initialize({ allow_download: false });
  assert.deepEqual(h.messages.filter(m => m.type === 'call').map(m => m.name), ['inspect']);
  h.reply(h.latest('call', 'inspect'), { message: '缺工具' }); await settle();
  assert.equal(h.elements.get('status').textContent, '缺工具');
  h.elements.get('download').checked = true;
  const checking = h.click('inspect'); h.reply(h.latest('call', 'inspect'), { message: '缺工具' }); await checking;
  assert.equal(h.latest('call', 'save-settings'), undefined);
  assert.equal(h.latest('call', 'export'), undefined);
  const get = await start(h);
  assert.equal(h.latest('call', 'save-settings').arguments.allow_download, true);
  h.reply(get, { state: 'completed', result: { message: 'ZIP 导出完成', tool_notice: '运行时下载不代表正式发布验证' } });
  await settle(); assert.match(h.elements.get('status').textContent, /不代表正式发布验证/);
});

test('导出任务轮询显示设备变化和多设备终态', async () => {
  const h = harness(); await initialize(h); let get = await start(h);
  const states = [
    ['adb_no_device', '未连接手机，请连接 USB'],
    ['adb_unauthorized', '等待授权，请在手机上允许 USB 调试'],
    ['adb_offline', '设备离线，请重新连接 USB'],
    ['adb_device_ready', '设备已就绪'],
  ];
  for (const [status, message] of states) {
    h.reply(get, { state: 'running', progress: { status, message, progress: 20 } }); await settle();
    assert.equal(h.elements.get('status').textContent, message);
    assert.equal(h.elements.get('config').disabled, true);
    const [id, timer] = [...h.timers].find(([, value]) => value.delay === 300);
    h.timers.delete(id); timer.callback(); get = h.latest('task.get');
  }
  h.reply(get, { state: 'failed', progress: { error_code: 'adb_multiple_devices', error: '检测到多台设备，请只连接一台' } }); await settle();
  assert.match(h.elements.get('error').textContent, /只连接一台/);
  assert.equal(h.elements.get('config').disabled, false);
});
