'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer = null;
let revision = 0, nicknameRevision = 0, detecting = false, hasDirectory = false;
let accounts = [];
const changes = {};
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
// 消息绑定父窗口及请求编号，初始化前不放行任何动作。
function request(type, values = {}) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时')); }, 60000);
    pending.set(request_id, { resolve, reject, timeout });
    parent.postMessage({ type, request_id, ...values }, '*');
  });
}
const call = (name, args = {}) => request('call', { name, arguments: args });
function controls() {
  el('config').disabled = !initialized || busy || taskId !== null;
  el('inspect').disabled = !hasDirectory || detecting;
  el('account').disabled = detecting || !accounts.length;
  const canStart = !detecting && accounts.some(account => account.qq === el('account').value);
  for (const id of ['nicknames', 'import', 'export']) el(id).disabled = !canStart;
  el('cancel').disabled = taskId === null;
}
function error(value) { el('error').textContent = value.message || String(value); }
// 所有配置请求串行，启动任务后保留任务身份直至确认终态。
async function configured(action) {
  if (!initialized || busy || taskId) return;
  busy = true; el('error').textContent = ''; controls();
  try { await action(); } catch (value) { error(value); }
  finally { busy = false; controls(); }
}
function renderAccounts(selected = '') {
  const select = el('account');
  const prompt = document.createElement('option');
  prompt.value = '';
  prompt.textContent = accounts.length ? '请选择账号' : '未检测到账号';
  prompt.disabled = true;
  select.replaceChildren();
  select.appendChild(prompt);
  for (const account of accounts) {
    const option = document.createElement('option');
    option.value = account.qq;
    option.textContent = (account.nickname ? account.nickname + ' · ' : '') + account.qq + '（' + account.count + ' 个文件）';
    select.appendChild(option);
  }
  select.value = accounts.some(account => account.qq === selected) ? selected : '';
}
async function inspect(selected = '') {
  const current = ++revision;
  ++nicknameRevision;
  accounts = [];
  renderAccounts();
  detecting = true;
  el('status').textContent = '正在检测本地表情缓存…';
  el('error').textContent = '';
  controls();
  try {
    const result = await call('inspect', changes.userdata_path ? { userdata_path: changes.userdata_path } : {});
    if (current !== revision) return;
    if (result.ok && result.userdata_save_path) el('userdata').value = result.userdata_save_path;
    accounts = result.ok && Array.isArray(result.accounts) ? result.accounts : [];
    renderAccounts(accounts.length === 1 ? accounts[0].qq : selected);
    el('status').textContent = accounts.length === 1 ? '已选中唯一检测到的账号。' : accounts.length ? '请选择要提取的账号。' : '所选目录没有可用账号。';
    if (!accounts.length) error(result.message || '请选择 QQ 用户数据目录，或登录 QQ 后重新检测。');
  } catch {
    if (current !== revision) return;
    el('status').textContent = '无法检测当前目录。';
    error('请重新选择 QQ 用户数据目录。');
  } finally {
    if (current === revision) { detecting = false; controls(); }
  }
}
// 失败轮询保留 taskId，避免误启动第二个任务。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId; polling = true; el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    const value = task.result || task.progress || {};
    el('progress').value = Math.max(0, Math.min(100, Number(value.progress) || 0));
    el('status').textContent = (value.message || value.status || '准备中') + (value.output_dir ? '：' + value.output_dir : '') + (value.imported_ids ? '，导入 ' + value.imported_ids.length + '，跳过 ' + value.skipped : '');
    if (value.output_dir && typeof value.copied === 'number') el('status').textContent += '，复制 ' + value.copied + '/' + value.total + '，失败 ' + value.failed + '，跳过 ' + value.skipped + '，扩展名修正 ' + value.renamed;
    if (value.error) error((value.error_code ? '[' + value.error_code + '] ' : '') + value.error);
    else if (task.error) error(task.error);
    if (terminal.has(task.state)) { if (task.state === 'cancelled') el('status').textContent = '已取消'; taskId = null; }
    else timer = setTimeout(poll, 300);
  } catch (value) { error(value); el('reconnect').hidden = false; }
  finally { polling = false; controls(); }
}
for (const [button, field, input] of [['pick-ini', 'ini_path', 'ini'], ['pick-userdata', 'userdata_path', 'userdata']]) {
  el(button).addEventListener('click', () => configured(async () => {
    ++nicknameRevision;
    const result = await call('pick-path', { field });
    if (result.grant_id) {
      changes[field] = result.grant_id;
      el(input).value = result.display_path || '已授权';
      if (field === 'userdata_path') {
        hasDirectory = true;
        el('candidate').hidden = true;
        void inspect();
      } else {
        el('candidate').textContent = 'INI 中的候选数据目录：' + result.candidate_path;
        el('candidate').hidden = false;
      }
    }
    if (result.error) error(result.error);
  }));
}
el('inspect').addEventListener('click', () => {
  if (initialized && !busy && !taskId && hasDirectory) return inspect(el('account').value);
});
el('account').addEventListener('change', () => { ++nicknameRevision; controls(); });
el('nicknames').addEventListener('click', async () => {
  const qq_number = el('account').value;
  const account = accounts.find(item => item.qq === qq_number);
  if (!account || busy || taskId || detecting) return;
  const current = ++nicknameRevision;
  el('error').textContent = '';
  try {
    const result = await call('inspect', { qq_number, fetch_nicknames: true,
      ...(changes.userdata_path ? { userdata_path: changes.userdata_path } : {}) });
    if (current !== nicknameRevision || busy || taskId) return;
    account.nickname = result.nickname;
    renderAccounts(qq_number);
    if (!result.nickname) error('未查到昵称。可以直接使用 QQ 号提取。');
  } catch (value) {
    if (current === nicknameRevision && !busy && !taskId) error(value);
  }
});
for (const name of ['import', 'export']) el(name).addEventListener('click', () => configured(async () => {
  const qq_number = el('account').value;
  const account = accounts.find(item => item.qq === qq_number);
  if (!account || detecting) throw new Error('请先检测并选择账号');
  ++nicknameRevision;
  if (Object.keys(changes).length) {
    await call('save-settings', { ...changes });
    for (const key of Object.keys(changes)) delete changes[key];
  }
  const args = { qq_number, image_only: el('images').checked };
  if (name === 'export') Object.assign(args, { overwrite: el('overwrite').checked, fetch_nickname: !!account.nickname });
  const task = await call(name, args);
  if (!task.task_id) throw new Error('宿主未返回任务编号');
  taskId = task.task_id; el('progress').value = 0; void poll();
}));
el('cancel').addEventListener('click', async () => {
  if (!taskId) return;
  const current = taskId;
  try {
    await request('task.cancel', { task_id: current });
    if (current === taskId) el('status').textContent = '正在取消…';
  } catch (value) { if (current === taskId) error(value); }
  finally { if (current === taskId) { clearTimeout(timer); void poll(); } }
});
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 3 && !initialized) {
    initialized = true;
    hasDirectory = !!data.settings?.userdata_path;
    el('ini').value = data.settings?.ini_path ? '已选择，重新选择可更改' : '';
    el('userdata').value = hasDirectory ? '已选择，重新选择可更改' : '';
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    if (hasDirectory) void inspect();
    else el('status').textContent = '请选择并授权 QQ 用户数据目录。';
    controls();
    return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
