'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer = null;
let nicknameRevision = 0;
let accounts = [];
const manuallySelected = {};
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
// 消息绑定父窗口及请求编号，初始化前不放行任何动作。
function request(type, values = {}, timeoutMs = 60000) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时')); }, timeoutMs);
    pending.set(request_id, { resolve, reject, timeout });
    parent.postMessage({ type, request_id, ...values }, '*');
  });
}
const call = (name, args = {}, timeoutMs) => request('call', { name, arguments: args }, timeoutMs);
function controls() {
  el('config').disabled = !initialized || busy || taskId !== null;
  el('account').disabled = !accounts.length;
  const canStart = accounts.some(account => account.qq === el('account').value);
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
function renderAccounts(selected = '', detecting = false) {
  const select = el('account');
  const prompt = document.createElement('option');
  prompt.value = '';
  prompt.textContent = detecting ? '正在检测…' : accounts.length ? '请选择账号' : '未检测到账号';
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
function showCandidate(path) {
  const candidate = el('candidate');
  candidate.textContent = path ? `INI 中的自定义数据目录：${path}。请点击「选择目录」选择该路径。` : '';
  candidate.hidden = !path;
}
async function inspect(selected = '') {
  accounts = [];
  renderAccounts('', true);
  el('userdata').placeholder = '正在检测默认目录…';
  el('ini').placeholder = '正在检测默认 INI…';
  el('status').textContent = '正在检测本地表情缓存…';
  controls();
  try {
    const result = await call('inspect');
    el('userdata').value = manuallySelected.userdata || result.userdata_save_path || '';
    el('ini').value = manuallySelected.ini || result.ini_path || '';
    showCandidate(result.candidate_path);
    accounts = result.ok && Array.isArray(result.accounts) ? result.accounts : [];
    if (accounts.length === 1) el('status').textContent = '已选中唯一检测到的账号。';
    else if (accounts.length) el('status').textContent = '请选择要提取的账号。';
    else el('status').textContent = result.message || '未检测到可用账号。请选择 QQ 用户数据目录，或登录 QQ 后重新检测。';
  } catch (value) {
    el('status').textContent = '无法检测当前目录。';
    throw new Error((value.message || String(value)) + ' 可重新检测或选择 QQ 用户数据目录。');
  } finally {
    renderAccounts(accounts.length === 1 ? accounts[0].qq : selected);
    el('userdata').placeholder = '可选择 QQ 用户数据目录';
    el('ini').placeholder = '可选择配置 INI';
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
    let result;
    try { result = await call('pick-path', { field }, 150000); }
    catch (failure) {
      const target = field === 'userdata_path' ? 'QQ 用户数据目录' : 'INI 文件';
      throw new Error(`未能选择 ${target}。${failure.message || '请关闭其他选择窗口后重试。'}`);
    }
    if (result.cancelled) return;
    if (result.error) throw new Error(result.error);
    manuallySelected[input] = result.display_path;
    el(input).value = result.display_path;
    if (field === 'userdata_path') {
      showCandidate('');
      await inspect();
    } else {
      showCandidate(result.candidate_path);
    }
  }));
}
el('inspect').addEventListener('click', () => configured(() => inspect(el('account').value)));
el('account').addEventListener('change', () => { ++nicknameRevision; controls(); });
el('nicknames').addEventListener('click', () => configured(async () => {
  const qq_number = el('account').value;
  const account = accounts.find(item => item.qq === qq_number);
  if (!account) return;
  const current = ++nicknameRevision;
  const result = await call('inspect', { qq_number, fetch_nicknames: true });
  if (current !== nicknameRevision) return;
  account.nickname = result.nickname;
  renderAccounts(qq_number);
  if (!result.nickname) error('未查到昵称。可以直接使用 QQ 号提取。');
}));
for (const name of ['import', 'export']) el(name).addEventListener('click', () => configured(async () => {
  const qq_number = el('account').value;
  const account = accounts.find(item => item.qq === qq_number);
  if (!account) throw new Error('请先检测并选择账号');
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
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    void configured(inspect);
    return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
