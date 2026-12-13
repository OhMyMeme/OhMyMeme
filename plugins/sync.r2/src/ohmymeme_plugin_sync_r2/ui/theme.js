// 旧宿主没有色板时保留包内默认主题，只接受当前父窗口的 SDK3 颜色。
window.addEventListener('message', function applyTheme(event) {
  if (event.source !== parent || event.data?.type !== 'init' || event.data.sdk !== 3) return
  window.removeEventListener('message', applyTheme)
  // 只测量正文，避免视口高度阻止短表单收缩。
  if (typeof ResizeObserver === 'function' && !document.body.querySelector('.form-body')) {
    let lastHeight = 0
    new ResizeObserver(() => {
      const height = Math.ceil(document.body.getBoundingClientRect().height)
      if (height > 0 && height !== lastHeight) {
        parent.postMessage({ type: 'ui.resize', sdk: 3, height }, '*')
        lastHeight = height
      }
    }).observe(document.body)
  }
  const colors = event.data.theme?.colors
  if (!colors || typeof colors !== 'object') return
  for (const [name, value] of Object.entries(colors)) {
    if (/^--(gray|blue|red|green)-([1-9]|1[0-2])$/.test(name) && typeof value === 'string' && /^#[\da-f]{6}$/i.test(value)) {
      document.documentElement.style.setProperty(name, value)
    }
  }
})

// 同步控件只使用宿主指定的服务与策略。
{
  const panel = document.getElementById('sync-panel');
  const service_id = panel.dataset.service;
  const controls = document.getElementById('sync-controls');
  const status = document.getElementById('sync-status');
  const feedback = document.getElementById('sync-error');
  const retry = document.getElementById('sync-read');
  const threads = document.getElementById('sync_threads');
  const flags = [
    'sync_delete_remote', 'sync_remove_local', 'sync_auto_fetch_index', 'sync_auto_sync', 'sync_auto_remove_local',
  ].map(key => document.getElementById(key));
  let initialized = false;
  let loaded = false;
  let sequence = 0;
  let pending;

  // 只使用完整、可展示的策略，加载失败后可重新读取。
  function applyPolicy(policy) {
    if (!policy || !Number.isInteger(policy.sync_threads) || policy.sync_threads < 1 || policy.sync_threads > 8 ||
        flags.some(input => typeof policy[input.id] !== 'boolean')) return false;
    threads.value = String(policy.sync_threads);
    for (const input of flags) input.checked = policy[input.id];
    loaded = true;
    controls.disabled = false;
    return true;
  }

  // 结束当前请求并恢复可用控件，读失败时保留重试入口。
  function finish({ message = '', error = '' }) {
    clearTimeout(pending.timeout);
    pending = undefined;
    controls.disabled = !loaded;
    retry.hidden = loaded;
    status.textContent = message;
    feedback.textContent = error;
  }

  // 每次仅发送一个请求，只有保存操作附带策略草稿。
  function request(operation) {
    if (panel.hidden || pending || (!loaded && operation !== 'read')) return;
    let policy;
    if (operation === 'save') {
      const count = Number(threads.value);
      if (!Number.isInteger(count) || count < 1 || count > 8) {
        feedback.textContent = '请选择 1 到 8 的传输并发数。';
        return;
      }
      policy = { sync_threads: count };
      for (const input of flags) policy[input.id] = input.checked;
    }
    const request_id = `sync-${++sequence}`;
    const data = { type: 'sync.request', request_id, service_id, operation };
    if (policy) data.policy = policy;
    pending = { request_id, operation };
    controls.disabled = true;
    retry.hidden = true;
    feedback.textContent = '';
    status.textContent = operation === 'read' ? '正在加载同步策略…' : '正在等待宿主响应…';
    if (operation === 'read' || operation === 'save') {
      pending.timeout = setTimeout(() => finish({ error: '宿主响应超时，请重试。' }), 60000);
    }
    parent.postMessage(data, '*');
  }

  for (const operation of ['read', 'save', 'push', 'pull', 'compare', 'cleanup']) {
    document.getElementById(`sync-${operation}`).addEventListener('click', () => request(operation));
  }

  // 只接收父窗口的 SDK3 初始化和当前请求的结果。
  window.addEventListener('message', event => {
    if (event.source !== parent) return;
    const data = event.data;
    if (data?.type === 'init' && data.sdk === 3 && !initialized) {
      initialized = true;
      if (!Array.isArray(data.sync_services)) return;
      const entry = data.sync_services.find(item => item?.service_id === service_id);
      if (!entry) return;
      panel.hidden = false;
      if (!applyPolicy(entry.policy)) request('read');
      return;
    }
    if (!pending || data?.request_id !== pending.request_id) return;
    if (data.type === 'error') {
      const error = typeof data.error === 'string' ? data.error : data.error?.message;
      finish({ error: typeof error === 'string' && error ? error : '同步请求失败，请重试。' });
    } else if (data.type === 'result') {
      const { operation } = pending;
      const result = data.result;
      if ((operation === 'read' || (operation === 'save' && result?.policy !== undefined)) && !applyPolicy(result?.policy)) {
        finish({ error: '无法读取同步策略，请重试。' });
      } else {
        const message = typeof result?.message === 'string' ? result.message : '';
        finish({ message: message || (operation === 'save' ? '同步策略已保存。' : '') });
      }
    }
  });
}
