'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer;
let pasted = false;
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
const downloadErrors = new Map([
  ['login_failed', '登录失败，请重新粘贴 Cookie'],
  ['sign_failed', '下载验证失败，请稍后重试'],
  ['no_stickers', '未找到自定义表情，请检查收藏'],
]);
// 每个调用与 request_id 配对，Cookie 只进入本次 action arguments。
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
// 检查输入结构，反馈只使用固定文案。
function checkCookieFormat() {
  const field = el('cookie');
  const text = field.value.trim();
  const valid = !pasted || text.replace(/;$/, '').split(';').every(pair =>
    /^[!#$%&'*+.^_`|~0-9A-Za-z-]+=[^\r\n]*$/.test(pair.trim())
  );
  field.setAttribute('aria-invalid', String(!valid));
  el('cookie-format').textContent = pasted
    ? (valid ? 'Cookie 格式正确' : '请粘贴「名称=值」格式的 Cookie') : '';
  return valid;
}
el('cookie').addEventListener('input', event => {
  pasted = Boolean(el('cookie').value) && (pasted || event.inputType === 'insertFromPaste');
  checkCookieFormat();
});
// 不把取消请求当成任务终态；请求排空之前保留任务身份。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId; polling = true; el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    const progress = task.result || task.progress || {};
    el('progress').value = Math.max(0, Math.min(100, Number(progress.progress) || 0));
    const failed = ['error', 'failed'].includes(task.state) || progress.status === 'error' || progress.error || task.error;
    el('status').textContent = failed ? '下载失败' : (progress.message || '准备中');
    el('error').textContent = failed ? (downloadErrors.get(progress.error_code) || '请检查 Cookie 或稍后重试') : '';
    if (terminal.has(task.state)) { if (task.state === 'cancelled') el('status').textContent = '已取消，请求已退出'; taskId = null; }
    else timer = setTimeout(poll, 300);
  } catch { el('error').textContent = '无法获取进度，请重新连接任务'; el('reconnect').hidden = false; }
  finally { polling = false; controls(); }
}
el('start').addEventListener('click', async () => {
  if (busy || taskId || !initialized) return;
  el('error').textContent = '';
  if (!checkCookieFormat()) { el('cookie').focus(); return; }
  if (!el('cookie').value.trim()) { el('error').textContent = '请先粘贴抖音 Cookie'; el('cookie').focus(); return; }
  busy = true; controls();
  const starting = call('import', { cookie: el('cookie').value.trim() });
  el('cookie').value = ''; pasted = false; checkCookieFormat();
  try { const task = await starting; if (!task.task_id) throw new Error(); taskId = task.task_id; el('progress').value = 0; void poll(); }
  catch { el('error').textContent = '无法开始下载，请重新粘贴 Cookie 后重试'; }
  finally { busy = false; controls(); }
});
el('cancel').addEventListener('click', async () => { if (!taskId) return; try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在取消，等待请求退出…'; } catch { el('error').textContent = '无法取消，请重试'; } finally { clearTimeout(timer); void poll(); } });
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
// 只接受当前父窗口，不信任 sandbox 的 null origin。
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 3 && !initialized) { initialized = true; document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark'; el('status').textContent = '准备就绪'; controls(); return; }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
