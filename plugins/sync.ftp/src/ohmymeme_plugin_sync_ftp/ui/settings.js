'use strict';
const controls = [...document.querySelectorAll('[data-setting]')];
const pending = new Map();
let sequence = 0, initialized = false, busy = false;
const status = document.getElementById('status');
const fields = document.getElementById('fields');

// 只使用 ExtensionSlot SDK2 协议，不访问宿主专属 Bridge 或网络。
function call(name, arguments_ = {}) {
  const request_id = String(++sequence);
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(request_id); reject(new Error('宿主响应超时')); }, 60000);
    pending.set(request_id, { resolve, reject, timeout });
    parent.postMessage({ type: 'call', request_id, name, arguments: arguments_ }, '*');
  });
}

// 初始化只显示 configured 掩码，绝不把密钥填回密码输入框。
function apply(settings) {
  for (const input of controls) {
    const key = input.dataset.setting;
    if (input.dataset.type === 'secret') {
      input.value = '';
      input.disabled = true;
      document.querySelector(`[data-secret-op="${key}"]`).value = 'keep';
      document.getElementById('secret-state-' + key).textContent = settings[key]?.configured ? '已配置' : '未配置';
    } else {
      const value = settings[key] ?? JSON.parse(input.dataset.default);
      if (input.dataset.type === 'boolean') input.checked = value === true;
      else input.value = value;
    }
  }
}

// 密钥 set/clear/keep 不与普通字符串值混用。
function patch() {
  const values = {};
  for (const input of controls) {
    const key = input.dataset.setting;
    if (input.dataset.type === 'secret') {
      const operation = document.querySelector(`[data-secret-op="${key}"]`).value;
      values[key] = operation === 'set' ? { operation, value: input.value } : { operation };
    } else if (input.dataset.type === 'boolean') values[key] = input.checked;
    else if (input.dataset.type === 'integer') {
      if (!input.value.trim() || !Number.isSafeInteger(Number(input.value))) throw new Error('请输入有效整数');
      values[key] = Number(input.value);
    } else values[key] = input.value;
  }
  return values;
}

// 保存完成后再测试，避免用旧配置或未持久化密码建立连接。
async function submit(test) {
  if (!initialized || busy || !document.getElementById('form').reportValidity()) return;
  busy = true; fields.disabled = true; status.textContent = '正在保存…';
  try {
    apply(await call('save-settings', patch()));
    if (test) {
      status.textContent = '正在测试连接…';
      const result = await call('test');
      status.textContent = result.ok ? '连接测试成功' : result.error || '连接测试失败';
    } else status.textContent = '设置已保存';
  } catch (_) { status.textContent = '操作失败，请检查配置、密钥操作和网络后重试'; }
  finally { busy = false; fields.disabled = !initialized; }
}
document.getElementById('form').addEventListener('submit', event => event.preventDefault());
document.getElementById('save').addEventListener('click', () => void submit(false));
document.getElementById('form').addEventListener('keydown', event => {
  const target = event.target;
  if (event.key !== 'Enter' || event.isComposing || event.repeat || event.ctrlKey || event.altKey || event.shiftKey || event.metaKey ||
      target.tagName !== 'INPUT' || !['text', 'password', 'number'].includes(target.type)) return;
  event.preventDefault(); void submit(false);
});
document.getElementById('test').addEventListener('click', () => void submit(true));
for (const select of document.querySelectorAll('[data-secret-op]')) {
  select.addEventListener('change', () => {
    const input = controls.find(item => item.dataset.setting === select.dataset.secretOp);
    input.value = ''; input.disabled = select.value !== 'set';
  });
}

// sandbox 的 null origin 通过父窗口身份和 sdk 版本校验，不接收其他窗口消息。
window.addEventListener('message', event => {
  if (event.source !== parent || !event.data || typeof event.data !== 'object') return;
  const data = event.data;
  if (data.type === 'init' && data.sdk === 3 && !initialized) {
    initialized = true; apply(data.settings || {}); fields.disabled = false;
    document.documentElement.style.colorScheme = data.theme?.colorScheme === 'light' ? 'light' : 'dark';
    status.textContent = '准备就绪'; return;
  }
  const entry = pending.get(data.request_id);
  if (!entry || !['result', 'error'].includes(data.type)) return;
  pending.delete(data.request_id); clearTimeout(entry.timeout);
  if (data.type === 'result') entry.resolve(data.result);
  else entry.reject(new Error('宿主操作失败'));
});
parent.postMessage({ type: 'ready', sdk: 3 }, '*');
