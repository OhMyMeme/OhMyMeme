'use strict';
const el = id => document.getElementById(id);
const pending = new Map();
let sequence = 0, initialized = false, busy = false, taskId = null, polling = false, timer;
const terminal = new Set(['completed', 'failed', 'cancelled', 'succeeded', 'done', 'error']);
// SDK2 每个请求绑定当前父窗口和自己的 request_id。
function request(type, values = {}) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时，请重试')); }, 60000);
    pending.set(request_id, { resolve, reject, timeout });
    parent.postMessage({ type, request_id, ...values }, '*');
  });
}
const call = (name, args = {}) => request('call', { name, arguments: args });
function controls() {
  el('config').disabled = !initialized || busy || taskId !== null;
  el('stop').disabled = taskId === null;
  el('secret').disabled = el('secret-operation').value !== 'set';
}
function fail(error) { el('error').textContent = error.message || String(error); }
// 密钥变更显式 keep/set/clear；输入值绝不复制到进度/配置显示。
async function save() {
  const operation = el('secret-operation').value;
  let secret = el('secret').value; el('secret').value = '';
  try {
    const port = Number(el('port').value);
    if (!Number.isInteger(port) || port < 0 || port > 65535) throw new Error('端口必须是 0..65535 的整数');
    const patch = { port, hostname: el('hostname').value, secret: operation === 'set' ? { operation, value: secret } : { operation } };
    await call('save-settings', patch);
    if (operation !== 'keep') el('secret-state').textContent = operation === 'set' && secret ? '已配置共享密钥' : '未配置共享密钥（仅限可信网络）';
    el('secret-operation').value = 'keep';
  } finally { secret = ''; el('secret').value = ''; controls(); }
}
async function configured(operation) {
  if (!initialized || busy || taskId) return;
  busy = true; el('error').textContent = ''; controls();
  try { await operation(); } catch (error) { fail(error); } finally { busy = false; controls(); }
}
// 只展示设备公开字段，不提供 iframe 批准按钮，实际授权来自 native dialog。
function devices(id, list) {
  el(id).replaceChildren();
  for (const device of Array.isArray(list) ? list : []) {
    const row = document.createElement('li'); row.textContent = [device.name, device.model, device.os, device.ver, device.addr].filter(v => typeof v === 'string').join(' · '); el(id).appendChild(row);
  }
}
function progress(value) {
  const labels = { starting: '正在启动服务', running: '服务运行中', cancelling: '正在取消并排空会话', stopped: '服务已停止', error: '服务失败' };
  el('status').textContent = labels[value.status] || value.status || '准备中';
  el('address').textContent = value.port ? '连接地址：' + value.ip + ':' + value.port + (value.allow_secret_config ? ' · 本次已开启配置密钥传输（每次操作仍需确认）' : ' · 不传配置密钥') : '';
  devices('pending', value.pending_devices); devices('peers', value.approved_peers);
  el('error').textContent = value.last_error || '';
}
// 取消请求不等于退出；连接失败也保留 task_id，防止重复监听。
async function poll() {
  if (!taskId || polling) return;
  const current = taskId; polling = true; el('reconnect').hidden = true;
  try {
    const task = await request('task.get', { task_id: current });
    if (current !== taskId) return;
    progress(task.result || task.progress || {});
    if (terminal.has(task.state)) {
      if (task.state === 'cancelled') el('status').textContent = '服务已停止，会话已退出';
      if (task.error && !el('error').textContent) fail(new Error(task.error));
      taskId = null; devices('pending', []); devices('peers', []); el('address').textContent = '';
    } else timer = setTimeout(poll, 300);
  } catch (error) { fail(error); el('reconnect').hidden = false; }
  finally { polling = false; controls(); }
}
el('secret-operation').addEventListener('change', controls);
el('inspect').addEventListener('click', () => configured(async () => { const r = await call('inspect'); el('status').textContent = r.available ? 'LAN v' + r.protocol + ' 可用 · ' + r.hostname : '缺少 cryptography，不能启动'; }));
el('save').addEventListener('click', () => configured(async () => { await save(); el('status').textContent = '配置已保存，下次启动生效'; }));
el('start').addEventListener('click', () => configured(async () => { await save(); const task = await call('serve', { allow_secret_config: el('transfer').checked }); taskId = task.task_id; el('status').textContent = '准备启动'; void poll(); }));
el('stop').addEventListener('click', async () => { if (!taskId) return; try { await request('task.cancel', { task_id: taskId }); el('status').textContent = '正在停止，等待连接及审批请求退出…'; } catch (error) { fail(error); } finally { clearTimeout(timer); void poll(); } });
el('reconnect').addEventListener('click', () => { clearTimeout(timer); void poll(); });
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 3 && !initialized) {
    initialized = true; const settings = data.settings || {};
    el('port').value = settings.port ?? 17852; el('hostname').value = settings.hostname || '';
    el('secret').value = ''; el('secret-operation').value = 'keep'; el('transfer').checked = false;
    el('secret-state').textContent = settings.secret?.configured ? '已配置共享密钥（不回显）' : '未配置共享密钥（仅限可信网络）';
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    el('status').textContent = '准备就绪'; controls(); return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result); else entry.reject(new Error(data.error || '操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
