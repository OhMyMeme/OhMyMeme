'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer = null;
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
// 消息只接受父窗口和匹配请求，不使用宿主品牌 Bridge。
function request(type, values = {}) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时')); }, 60000);
    pending.set(request_id, { resolve, reject, timeout }); parent.postMessage({ type, request_id, ...values }, '*');
  });
}
const call = (name, args = {}) => request('call', { name, arguments: args });
function controls() { el('config').disabled = !initialized || busy || taskId !== null; el('cancel').disabled = taskId === null; }
function error(value) { el('error').textContent = value.message || String(value); }
async function configured(action) {
  if (!initialized || busy || taskId) return;
  busy = true; el('error').textContent = ''; controls();
  try { await action(); } catch (value) { error(value); }
  finally { busy = false; controls(); }
}
// 任务终态前保持身份；断线时提供重连而非重复执行。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId; polling = true; el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    const value = task.result || task.progress || {};
    el('progress').value = Math.max(0, Math.min(100, Number(value.progress) || 0));
    let status = value.message || value.status || '准备中';
    if (value.zip_path) status += `：${value.zip_path}`;
    if (value.tool_notice) status += `。${value.tool_notice}`;
    if (el('status').textContent !== status) el('status').textContent = status;
    if (value.error) {
      const prefix = `${value.error_code}: `;
      const message = String(value.error);
      const detail = value.error_code && message.startsWith(prefix) ? message.slice(prefix.length) : message;
      error(value.error_code ? `[${value.error_code}] ${detail}` : detail);
    }
    else if (task.error) error(task.error);
    if (terminal.has(task.state)) { if (task.state === 'cancelled') el('status').textContent = '已取消'; taskId = null; }
    else timer = setTimeout(poll, 300);
  } catch (value) { error(value); el('reconnect').hidden = false; }
  finally { polling = false; controls(); }
}
el('tool').addEventListener('click', () => configured(async () => { const result = await call('pick-tool'); if (result.grant_id) el('adb').value = result.display_path || '已授权'; if (result.error) error(result.error); }));
function inspectTool() {
  return configured(async () => {
    el('status').textContent = '正在检查 ADB 文件';
    try {
      const result = await call('inspect');
      el('status').textContent = result.message;
    } catch {
      el('status').textContent = '无法检查 ADB 文件';
      throw new Error('请重试检查工具文件');
    }
  });
}
el('inspect').addEventListener('click', inspectTool);
el('help').addEventListener('click', () => configured(async () => { const result = await call('help'); el('instructions').textContent = result.text || ''; }));
el('export').addEventListener('click', () => configured(async () => {
  await call('save-settings', { allow_download: el('download').checked });
  const task = await call('export'); if (!task.task_id) throw new Error('宿主未返回任务编号');
  taskId = task.task_id; el('progress').value = 0; void poll();
}));
el('cancel').addEventListener('click', async () => {
  if (!taskId) return;
  try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在取消并等待进程退出…'; }
  catch (value) { error(value); }
  finally { clearTimeout(timer); void poll(); }
});
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 3 && !initialized) {
    initialized = true; el('adb').value = data.settings?.adb_path ? '已选择，重新选择可更改' : ''; el('download').checked = data.settings?.allow_download === true;
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    void inspectTool(); return;
  }
  const entry = pending.get(data.request_id); if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
