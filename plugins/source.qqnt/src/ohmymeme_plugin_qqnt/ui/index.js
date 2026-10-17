'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer = null;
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
function controls() { el('config').disabled = !initialized || busy || taskId !== null; el('cancel').disabled = taskId === null; }
function error(value) { el('error').textContent = value.message || String(value); }
// 所有配置请求串行，启动任务后保留任务身份直至确认终态。
async function configured(action) {
  if (!initialized || busy || taskId) return;
  busy = true; el('error').textContent = ''; controls();
  try { await action(); } catch (value) { error(value); }
  finally { busy = false; controls(); }
}
function settings() { return { ini_path: el('ini').value, userdata_path: el('userdata').value }; }
async function inspect() {
  await call('save-settings', settings());
  const result = await call('inspect', { fetch_nicknames: el('nicknames').checked });
  el('account').replaceChildren();
  for (const account of result.accounts || []) {
    const option = document.createElement('option'); option.value = account.qq;
    option.textContent = (account.nickname ? account.nickname + ' · ' : '') + account.qq + '（' + account.count + ' 个文件）';
    el('account').appendChild(option);
  }
  el('status').textContent = result.ok ? ((result.accounts || []).length ? '请选择账号和提取用途' : '未发现含表情缓存的账号') : result.message;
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
    const result = await call('pick-path', { field });
    if (result.path) { el(input).value = result.path; el('account').replaceChildren(); }
    if (result.error) error(result.error);
  }));
}
el('inspect').addEventListener('click', () => configured(inspect));
for (const id of ['ini', 'userdata']) el(id).addEventListener('input', () => el('account').replaceChildren());
for (const name of ['import', 'export']) el(name).addEventListener('click', () => configured(async () => {
  const qq_number = el('account').value;
  if (!qq_number) throw new Error('请先检测并选择账号');
  await call('save-settings', settings());
  const args = { qq_number, image_only: el('images').checked };
  if (name === 'export') Object.assign(args, { overwrite: el('overwrite').checked, fetch_nickname: el('nicknames').checked });
  const task = await call(name, args);
  if (!task.task_id) throw new Error('宿主未返回任务编号');
  taskId = task.task_id; el('progress').value = 0; void poll();
}));
el('cancel').addEventListener('click', async () => {
  if (!taskId) return;
  try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在取消…'; }
  catch (value) { error(value); }
  finally { clearTimeout(timer); void poll(); }
});
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 2 && !initialized) {
    initialized = true; el('ini').value = data.settings?.ini_path || ''; el('userdata').value = data.settings?.userdata_path || '';
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    el('status').textContent = '准备就绪，请检测环境'; controls(); return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 2 }, '*');
