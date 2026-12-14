const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

// 内存 DOM 与消息桩，无浏览器或真实计时器。
function harness() {
  const elements = new Map();
  for (const id of ['config', 'cancel', 'ini', 'userdata', 'nicknames', 'inspect', 'account', 'images', 'overwrite', 'import', 'export', 'progress', 'status', 'error', 'reconnect', 'pick-ini', 'pick-userdata', 'candidate']) elements.set(id, {
    value: '', placeholder: '', checked: false, textContent: '', disabled: false, hidden: false, listeners: new Map(), children: [],
    addEventListener(name, callback) { this.listeners.set(name, callback); },
    replaceChildren() { this.children = []; this.value = ''; }, appendChild(value) { this.children.push(value); this.value ||= value.value; }
  });
  const messages = [], timers = new Map(); let receive, next = 0;
  const parent = { postMessage(value) { messages.push(JSON.parse(JSON.stringify(value))); } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src/ohmymeme_plugin_qqnt/ui/index.js'), 'utf8'), {
    parent, document: { getElementById: id => elements.get(id), createElement: () => ({}), documentElement: { style: {} } },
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
const account = (qq) => ({ qq, nickname: '', count: 2 });
async function start(h, action = 'import') {
  h.initialize({ userdata_path: 'saved-grant' });
  h.reply(h.latest('call', 'inspect'), { ok: true, accounts: [account('10001')] });
  await settle();
  const operation = h.click(action);
  const call = h.latest('call', action); h.reply(call, { task_id: 'owned' }); await operation; await settle();
  return h.latest('task.get');
}

test('SDK3 init 仅接受父窗口，旧协议与重复初始化拒绝', async () => {
  const h = harness(); assert.deepEqual(h.messages, [{ type: 'ready', sdk: 3 }]);
  h.send({ type: 'init', sdk: 3, settings: { ini_path: 'forged' } }, {});
  h.send({ type: 'init', sdk: 1, settings: { ini_path: 'old' } });
  assert.equal(h.elements.get('ini').value, '');
  await h.click('inspect'); assert.equal(h.messages.length, 1);
  h.initialize({ ini_path: 'fixture', userdata_path: 'data-root' });
  h.initialize({ ini_path: 'duplicate' });
  assert.equal(h.messages.filter(m => m.name === 'inspect').length, 1);
  assert.equal(h.elements.get('ini').value, '');
  assert.equal(h.elements.get('userdata').value, '');
  assert.match(h.elements.get('ini').placeholder, /正在检测默认 INI/);
  assert.equal(h.elements.get('account').children[0].textContent, '正在检测…');
  h.reply(h.latest('call', 'inspect'), { ok: true, ini_path: 'selected.ini', userdata_save_path: 'selected directory', accounts: [account('10001')] });
  await settle();
  assert.equal(h.elements.get('ini').value, 'selected.ini');
  assert.equal(h.elements.get('userdata').value, 'selected directory');
  assert.equal(h.elements.get('account').value, '10001');
});
test('等待初次检测后才能选择目录，取消或保存失败保留旧值', async () => {
  const h = harness(); h.initialize({ userdata_path: 'old' });
  const old = h.latest('call', 'inspect');
  assert.deepEqual(old.arguments, {});
  await h.click('pick-userdata');
  assert.equal(h.latest('call', 'pick-path'), undefined);
  h.reply(old, { ok: true, userdata_save_path: 'old directory', accounts: [account('99999')] });
  await settle();
  let picking = h.click('pick-userdata');
  h.reply(h.latest('call', 'pick-path'), { cancelled: true });
  await picking;
  assert.equal(h.elements.get('userdata').value, 'old directory');
  assert.equal(h.elements.get('account').value, '99999');
  picking = h.click('pick-userdata');
  h.reject(h.latest('call', 'pick-path'), '扩展请求超时，请稍后重试。');
  await picking;
  assert.equal(h.elements.get('userdata').value, 'old directory');
  assert.match(h.elements.get('error').textContent, /QQ 用户数据目录.*扩展请求超时，请稍后重试。/);
  picking = h.click('pick-userdata');
  h.reply(h.latest('call', 'pick-path'), { display_path: 'new directory' });
  await settle();
  const current = h.latest('call', 'inspect');
  assert.deepEqual(current.arguments, {});
  h.reply(current, { ok: true, userdata_save_path: 'different default directory', accounts: [account('10001')] });
  await picking;
  assert.equal(h.elements.get('userdata').value, 'new directory');
  assert.equal(h.elements.get('account').value, '10001');
  assert.equal(h.latest('call', 'save-settings'), undefined);
  assert.equal(h.elements.get('config').disabled, false);
});
test('首次检测缺省目录时展示已知路径和普通引导，可在未选择目录时重新检测', async () => {
  const h = harness(); h.initialize({});
  const first = h.latest('call', 'inspect');
  assert.deepEqual(first.arguments, {});
  assert.match(h.elements.get('userdata').placeholder, /正在检测默认目录/);
  assert.equal(h.elements.get('account').children[0].textContent, '正在检测…');
  await h.click('inspect');
  assert.equal(h.latest('call', 'inspect'), first);
  h.reply(first, { ok: false, userdata_save_path: 'missing default directory', ini_path: 'default.ini', accounts: [], message: '默认目录不存在，请选择 QQ 用户数据目录。', candidate_path: 'custom directory' });
  await settle();
  assert.equal(h.elements.get('userdata').value, 'missing default directory');
  assert.equal(h.elements.get('ini').value, 'default.ini');
  assert.equal(h.elements.get('status').textContent, '默认目录不存在，请选择 QQ 用户数据目录。');
  assert.equal(h.elements.get('error').textContent, '');
  assert.equal(h.elements.get('candidate').hidden, false);
  assert.match(h.elements.get('candidate').textContent, /custom directory.*点击「选择目录」/);
  assert.equal(h.elements.get('account').children[0].textContent, '未检测到账号');
  assert.equal(h.elements.get('import').disabled, true);
  assert.deepEqual(h.messages.filter(m => m.type === 'call'), [first]);

  const retry = h.click('inspect');
  const current = h.latest('call', 'inspect');
  assert.notEqual(current, first);
  h.reply(current, { ok: true, userdata_save_path: 'default directory', ini_path: 'default.ini', accounts: [account('10001')], candidate_path: '' });
  await retry;
  assert.equal(h.elements.get('userdata').value, 'default directory');
  assert.equal(h.elements.get('account').value, '10001');
  assert.equal(h.elements.get('candidate').hidden, true);
});
test('手动选择 INI 只更新 INI 路径和候选提示', async () => {
  const h = harness(); h.initialize({ userdata_path: 'data-grant' });
  const inspect = h.latest('call', 'inspect');
  h.reply(inspect, { ok: true, userdata_save_path: 'chosen directory', accounts: [account('10001')] });
  await settle();
  const picking = h.click('pick-ini');
  const pick = h.latest('call', 'pick-path');
  assert.deepEqual(pick.arguments, { field: 'ini_path' });
  h.reply(pick, { display_path: 'chosen.ini', candidate_path: 'another directory' });
  await picking;
  assert.equal(h.elements.get('ini').value, 'chosen.ini');
  assert.equal(h.elements.get('userdata').value, 'chosen directory');
  assert.match(h.elements.get('candidate').textContent, /another directory.*点击「选择目录」/);
  assert.equal(h.elements.get('candidate').hidden, false);
  assert.equal(h.elements.get('account').value, '10001');
  assert.deepEqual(h.messages.filter(m => m.type === 'call'), [inspect, pick]);
});
test('多个账号需选择，昵称只在点击后查询', async () => {
  const h = harness(); h.initialize({});
  h.reply(h.latest('call', 'inspect'), { ok: true, accounts: [account('10001'), account('10002')] });
  await settle();
  const select = h.elements.get('account');
  assert.equal(select.value, '');
  assert.equal(h.elements.get('import').disabled, true);
  select.value = '10001'; select.listeners.get('change')();
  const querying = h.click('nicknames');
  const lookup = h.latest('call', 'inspect');
  assert.deepEqual(lookup.arguments, { fetch_nicknames: true, qq_number: '10001' });
  select.value = '10002'; select.listeners.get('change')();
  h.reply(lookup, { nickname: '过期昵称' }); await querying;
  assert.equal(select.value, '10002');
  assert.doesNotMatch(select.children[1].textContent, /过期昵称/);
  const queryingCurrent = h.click('nicknames');
  h.reply(h.latest('call', 'inspect'), { nickname: '<img>' }); await queryingCurrent;
  assert.match(select.children[2].textContent, /<img>/);
  assert.equal(h.latest('call', 'save-settings'), undefined);
});
test('库内导入/外部导出仅使用插件动作，进度结果与取消归属正确', async () => {
  for (const action of ['import', 'export']) {
    const h = harness(); const get = await start(h, action);
    assert.equal(h.elements.get('config').disabled, true);
    const call = h.latest('call', action); assert.equal(call.arguments.qq_number, '10001'); assert.equal(Object.hasOwn(call.arguments, 'output_dir'), false);
    assert.equal(call.arguments.image_only, false);
    if (action === 'export') assert.equal(call.arguments.overwrite, false);
    const cancelling = h.click('cancel'); const cancel = h.latest('task.cancel'); assert.equal(cancel.task_id, 'owned');
    h.reply(cancel, {}); await cancelling; assert.equal(h.elements.get('config').disabled, true);
    h.reply(get, { state: 'cancelled', progress: { message: '已取消', progress: 42 } }); await settle();
    assert.equal(h.elements.get('config').disabled, false); assert.equal(h.elements.get('cancel').disabled, true);
  }
});
test('断线保留任务身份，重连到完成后放行', async () => {
  const h = harness(); const get = await start(h);
  h.reject(get, '进度连接失败'); await settle(); assert.equal(h.elements.get('reconnect').hidden, false);
  await h.click('export'); assert.equal(h.latest('call', 'export'), undefined);
  const poll = h.click('reconnect'); h.reply(h.latest('task.get'), { state: 'completed', result: { message: '导入完成', progress: 100, imported_ids: [1], skipped: 2 } });
  await poll; await settle(); assert.match(h.elements.get('status').textContent, /导入 1，跳过 2/);
  assert.equal(h.elements.get('config').disabled, false);
});
test('优先显示插件诊断，不被 worker 通用错误覆盖', async () => {
  const h = harness(); const get = await start(h);
  h.reply(get, { state: 'failed', error: 'plugin action failed', progress: { status: 'error', error_code: 'qqnt_import_failed', error: '源目录不存在' } });
  await settle(); assert.equal(h.elements.get('error').textContent, '[qqnt_import_failed] 源目录不存在');
  assert.equal(h.elements.get('config').disabled, false);
});
