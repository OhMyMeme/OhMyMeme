'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer;
let accounts = [];
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
// 请求身份只与当前父窗口配对，不使用旧 Bridge。
function request(type, values = {}) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时，请重试')); }, 60000);
    pending.set(request_id, { resolve, reject, timeout });
    parent.postMessage({ type, request_id, ...values }, '*');
  });
}
const call = (name, args = {}) => request('call', { name, arguments: args });
function controls() { el('config').disabled = !initialized || busy || taskId !== null; el('cancel').disabled = taskId === null; }
function fail(error) { el('error').textContent = error.message || String(error); }
// 工具设置跟随当前账号的本地索引状态。
function updateToolVisibility() {
  const account = accounts.length === 1 ? accounts[0] : accounts.find(a => a.id === el('account').value);
  const settings = el('tool-settings');
  settings.hidden = account?.status !== 'encrypted_index';
  if (settings.hidden) settings.open = false;
}
// 账号来自本次检测，更新根目录时清除旧选择。
function environment(result) {
  accounts = (result.accounts || []).filter(a => ['supported', 'encrypted_index'].includes(a.status));
  const select = el('account');
  const empty = document.createElement('option');
  empty.value = '';
  empty.textContent = '请先检测环境';
  if (accounts.length === 1) empty.textContent = `${accounts[0].id}（自动选择）`;
  if (accounts.length > 1) empty.textContent = '检测到多个账号，请选择';
  select.replaceChildren(empty);
  if (accounts.length > 1) {
    for (const account of accounts) {
      const option = document.createElement('option');
      option.value = account.id;
      option.textContent = account.id + (account.status === 'encrypted_index' ? '（加密）' : '');
      select.appendChild(option);
    }
  }
  select.value = '';
  updateToolVisibility();
  const hints = { unsupported_platform: '仅支持 Windows', not_found: '未找到微信目录，请手动指定', no_accounts: '目录中没有 wxid_ 账号', no_database: '未找到支持的表情索引' };
  el('status').textContent = accounts.length ? '检测到 ' + accounts.length + ' 个可用账号' : (hints[result.status] || result.reason || '未检测到可用账号');
}
async function configured(operation) {
  if (busy || taskId) return;
  busy = true; el('error').textContent = ''; controls();
  try { await operation(); } catch (error) { fail(error); } finally { busy = false; controls(); }
}
// 终态前保留任务身份；轮询失败提供重连而不误放行重复启动。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId; polling = true; el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    const progress = task.result || task.progress || {};
    el('progress').value = Math.max(0, Math.min(100, Number(progress.progress) || 0));
    el('status').textContent = progress.message || progress.status || '准备中';
    const showTools = !el('tool-settings').hidden;
    const hints = {
      no_key: '请确认微信已登录且为受支持版本',
      helper_hash_missing: showTools ? '请填写真实 SHA-256' : '请检测环境并选择账号，再填写真实 SHA-256',
      no_binary: showTools ? '请选择有效工具文件或可信下载地址' : '请检测环境并选择账号，再设置辅助工具',
      multiple_accounts: '请先检测环境并选择账号',
    };
    el('error').textContent = progress.error ? '[' + (progress.error_code || 'import_failed') + '] ' + progress.error + (hints[progress.error_code] ? '；' + hints[progress.error_code] : '') : '';
    if (terminal.has(task.state)) { if (task.state === 'cancelled') el('status').textContent = '已取消，辅助工具已退出'; if (task.error && !el('error').textContent) fail(new Error(task.error)); taskId = null; }
    else timer = setTimeout(poll, 300);
  } catch (error) { fail(error); el('reconnect').hidden = false; }
  finally { polling = false; controls(); }
}
el('pick').addEventListener('click', () => configured(async () => { const r = await call('pick-path'); if (!r.cancelled) { el('root').value = r.display_path || '已授权'; environment(r.environment); } }));
el('account').addEventListener('change', updateToolVisibility);
el('inspect').addEventListener('click', () => configured(async () => environment(await call('inspect'))));
el('tool').addEventListener('click', () => configured(async () => { const r = await call('pick-tool'); if (r.grant_id) el('helper').value = r.display_path || '已授权'; }));
async function start(action) {
  if (accounts.length > 1 && !el('account').value) throw new Error('检测到多个账号，请先选择');
  await call('save-settings', { helper_sha256: el('hash').value.trim(), helper_url: el('url').value.trim() });
  const task = await call(action, { account_path: el('account').value });
  taskId = task.task_id; el('progress').value = 0; void poll();
}
el('start').addEventListener('click', () => configured(() => start('import')));
el('scan').addEventListener('click', () => configured(() => start('scan')));
el('cancel').addEventListener('click', async () => { if (!taskId) return; try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在取消，等待工具和请求退出…'; } catch (error) { fail(error); } finally { clearTimeout(timer); void poll(); } });
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
// sandbox 的 null origin 不作认证，只接收父窗口及 SDK2 初始化。
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 3 && !initialized) {
    initialized = true; const settings = data.settings || {};
    for (const [id, key] of [['root', 'user_root'], ['helper', 'helper_path']]) el(id).value = settings[key] ? '已选择，重新选择可更改' : '';
    for (const [id, key] of [['hash', 'helper_sha256'], ['url', 'helper_url']]) el(id).value = settings[key] || '';
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark'; el('status').textContent = '准备就绪'; controls(); return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
