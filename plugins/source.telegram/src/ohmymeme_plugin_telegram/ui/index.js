'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0;
let initialized = false;
let taskId = null;
let pollTimer = null;
let polling = false;
let busy = false;
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);

// 每个请求只匹配自己的返回值，不调用旧的专属 Bridge。
function request(type, values = {}) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时，请重试')); }, 60000);
    pending.set(request_id, { resolve, reject, timeout });
    parent.postMessage({ type, request_id, ...values }, '*');
  });
}
const call = (name, args = {}) => request('call', { name, arguments: args });

// 任务未确认结束前不允许再次启动，轮询失败保留任务身份。
function updateControls() {
  el('config').disabled = !initialized || busy || taskId !== null;
  el('cancel').disabled = taskId === null;
}

// 只将可信文本写入 textContent，密码不会放入配置或进度。
function failure(error) { el('error').textContent = error.message || String(error); }
function duration(seconds) {
  const value = Math.max(0, Math.round(seconds || 0));
  return value >= 60 ? Math.floor(value / 60) + '分' + value % 60 + '秒' : value + '秒';
}
function showProgress(progress) {
  const pct = Math.max(0, Math.min(100, Number(progress.progress) || 0));
  el('progress').value = pct;
  el('status').textContent = progress.message || progress.status || '准备中';
  el('error').textContent = progress.error ? (progress.error_code ? '[' + progress.error_code + '] ' : '') + progress.error : '';
  el('retry').hidden = !['no_tdata', 'invalid_tdata', 'no_cache'].includes(progress.error_code);
  const elapsed = Number(progress.elapsed_s) || 0;
  el('elapsed').textContent = elapsed ? '已用 ' + duration(elapsed) + (pct > 0 && pct < 100 && !['done', 'error', 'cancelled'].includes(progress.status) ? ' · 预计剩余 ' + duration((100 - pct) / pct * elapsed) : '') : '';
}

// 仅当前活动任务串行轮询；终态再释放启动按钮。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId;
  polling = true;
  el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    showProgress(task.result || task.progress || {});
    if (terminal.has(task.state)) {
      if (task.state === 'cancelled') el('status').textContent = '已取消';
      if (task.error && !el('error').textContent) failure(new Error('任务失败：' + task.error));
      taskId = null;
      el('passcode').value = '';
    } else {
      pollTimer = setTimeout(poll, 300);
    }
  } catch (error) {
    failure(error);
    el('reconnect').hidden = false;
  } finally {
    polling = false;
    updateControls();
  }
}

// 配置操作保持顺序，防止选择、保存与启动互相覆盖。
async function configured(operation) {
  if (busy || taskId) return;
  busy = true;
  el('error').textContent = '';
  updateControls();
  try { await operation(); } catch (error) { failure(error); }
  finally { busy = false; updateControls(); }
}
async function pickPath() {
  const result = await call('pick-path');
  if (result.cancelled) return;
  if (result.valid) { el('tdata').value = result.path; el('status').textContent = 'tdata 目录已验证并保存'; }
  else failure(new Error(result.error || '目录无效'));
}

el('pick').addEventListener('click', () => configured(pickPath));
el('retry').addEventListener('click', () => configured(pickPath));
el('inspect').addEventListener('click', () => configured(async () => {
  const result = await call('inspect', { tdata_path: el('tdata').value });
  if (result.valid) { el('tdata').value = result.path; el('status').textContent = '有效的 tdata 目录'; }
  else failure(new Error(result.error));
}));
el('tool').addEventListener('click', () => configured(async () => {
  const result = await call('pick-tool');
  if (result.path) el('ffmpeg').value = result.path;
  if (result.error) failure(new Error(result.error));
}));
el('start').addEventListener('click', () => configured(async () => {
  let passcode = el('passcode').value;
  el('passcode').value = '';
  try {
    await call('save-settings', { tdata_path: el('tdata').value, convert_webm: el('convert').checked, ffmpeg_path: el('ffmpeg').value });
    const task = await call('import', { passcode });
    taskId = task.task_id;
    el('status').textContent = '准备导入';
    el('retry').hidden = true;
    el('progress').value = 0;
    el('elapsed').textContent = '';
    void poll();
  } finally { passcode = ''; el('passcode').value = ''; }
}));
el('cancel').addEventListener('click', async () => {
  if (!taskId) return;
  el('cancel').disabled = true;
  try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在取消，等待转换进程退出…'; }
  catch (error) { failure(error); }
  finally { updateControls(); clearTimeout(pollTimer); void poll(); }
});
el('reconnect').addEventListener('click', () => { clearTimeout(pollTimer); void poll(); });

// sandbox 使用 null origin，以父窗口身份和协议版本绑定初始化。
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 2 && !initialized) {
    initialized = true;
    const settings = data.settings || {};
    el('tdata').value = settings.tdata_path || '';
    el('convert').checked = settings.convert_webm !== false;
    el('ffmpeg').value = settings.ffmpeg_path || '';
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    el('status').textContent = '准备就绪';
    updateControls();
    return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id);
  clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result);
  else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 2 }, '*');
