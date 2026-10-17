'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer;
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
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
function fail(error) { el('error').textContent = error.message || String(error); }
// 不把取消请求当成任务终态；请求排空之前保留任务身份。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId; polling = true; el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    const progress = task.result || task.progress || {};
    el('progress').value = Math.max(0, Math.min(100, Number(progress.progress) || 0));
    el('status').textContent = progress.message || progress.status || '准备中';
    const hints = { login_failed: '请从抖音网页版重新复制 Cookie 后重试', sign_failed: '请稍后重试，或更新 Cookie', no_stickers: '请确认收藏的自定义表情存在' };
    el('error').textContent = progress.error ? '[' + (progress.error_code || 'exception') + '] ' + progress.error + (hints[progress.error_code] ? '；' + hints[progress.error_code] : '') : '';
    if (terminal.has(task.state)) { if (task.state === 'cancelled') el('status').textContent = '已取消，请求已退出'; if (task.error && !el('error').textContent) fail(new Error(task.error)); taskId = null; el('cookie').value = ''; }
    else timer = setTimeout(poll, 300);
  } catch (error) { fail(error); el('reconnect').hidden = false; }
  finally { polling = false; controls(); }
}
el('start').addEventListener('click', async () => {
  if (busy || taskId || !initialized) return;
  busy = true; el('error').textContent = ''; controls();
  let cookie = el('cookie').value.trim(); el('cookie').value = '';
  try { if (!cookie) throw new Error('请先填写抖音 Cookie'); const task = await call('import', { cookie }); taskId = task.task_id; el('progress').value = 0; void poll(); }
  catch (error) { fail(error); }
  finally { cookie = ''; el('cookie').value = ''; busy = false; controls(); }
});
el('cancel').addEventListener('click', async () => { if (!taskId) return; try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在取消，等待请求退出…'; } catch (error) { fail(error); } finally { clearTimeout(timer); void poll(); } });
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
// 只接受当前父窗口，不信任 sandbox 的 null origin。
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 2 && !initialized) { initialized = true; document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark'; el('status').textContent = '准备就绪'; controls(); return; }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 2 }, '*');
