/* API helper */
function api(method, ...args) {
  if (typeof pywebview === 'undefined' || !pywebview.api || typeof pywebview.api[method] !== 'function') {
    return null;
  }
  try { return pywebview.api[method](...args); }
  catch(e) { console.error('api error', method, e); return null; }
}

/* Apply the saved theme to this window. */
function applyTheme(value) {
  const theme = value === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.background = theme === 'light' ? '#f8fafc' : '#0d0d0f';
  document.documentElement.style.colorScheme = theme;
  document.getElementById('s-theme').value = theme;
}

function esc(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderMarkdown(md) {
  if (!md) return '';
  let s = esc(md);
  s = s.replace(/```([\w+-]*)\n([\s\S]*?)```/g, (m, lang, code) => {
    return '<pre class="md-pre"><code>' + code + '</code></pre>';
  });
  s = s.replace(/`([^`\n]+)`/g, '<code class="md-code">$1</code>');
  s = s.replace(/^##### (.*)$/gm, '<h5 class="md-h">$1</h5>');
  s = s.replace(/^#### (.*)$/gm, '<h4 class="md-h">$1</h4>');
  s = s.replace(/^### (.*)$/gm, '<h3 class="md-h">$1</h3>');
  s = s.replace(/^## (.*)$/gm, '<h2 class="md-h">$1</h2>');
  s = s.replace(/^# (.*)$/gm, '<h1 class="md-h">$1</h1>');
  s = s.replace(/^&gt; (.*)$/gm, '<blockquote class="md-quote">$1</blockquote>');
  s = s.replace(/^[-*] (.*)$/gm, '<li class="md-li">$1</li>');
  s = s.replace(/^\d+\. (.*)$/gm, '<li class="md-li">$1</li>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<span class="md-link">$1</span>');
  s = s.replace(/^-{3,}$/gm, '<hr class="md-hr">');
  s = s.replace(/\n/g, '<br>');
  s = s.replace(/(<\/?(?:h[1-5]|pre|blockquote|li|hr)[^>]*>)\s*<br>/g, '$1');
  s = s.replace(/<br>\s*(<\/?(?:h[1-5]|pre|blockquote|li|hr)[^>]*>)/g, '$1');
  return s;
}

/* 覆盖层焦点管理（无障碍） */
let _settingsFocusTarget = null;
function rememberSettingsFocus() {
  _settingsFocusTarget = document.activeElement instanceof HTMLElement ? document.activeElement : null;
}
function restoreSettingsFocus() {
  const el = _settingsFocusTarget;
  _settingsFocusTarget = null;
  if (el && el.isConnected) el.focus();
}
// Tab 循环：把焦点限制在覆盖层 box 内
function trapSettingsFocus(box, e) {
  if (e.key !== 'Tab') return;
  const items = Array.from(box.querySelectorAll('button, input, select, textarea, [tabindex]:not([tabindex="-1"])')).filter(el => {
    if (el.disabled || el.getAttribute('type') === 'hidden') return false;
    for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
      if (node.hidden || node.style.display === 'none') return false;
    }
    return true;
  });
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  if (e.shiftKey && (active === first || !box.contains(active))) {
    e.preventDefault(); last.focus();
  } else if (!e.shiftKey && (active === last || !box.contains(active))) {
    e.preventDefault(); first.focus();
  }
}
// 找当前可见覆盖层（静态 HTML + 动态创建的 update/confirm 弹窗）
const _SETTINGS_OVERLAY_IDS = ['lan-confirm-overlay','danger-overlay','sync-progress-overlay','lan-progress-overlay','sync-done-overlay','storage-migrate-overlay','backup-progress-overlay','qq-import-overlay','qqnt-overlay','extraction-overlay','tg-import-overlay','dy-import-overlay','wechat-import-overlay','update-overlay'];
function visibleSettingsOverlay() {
  for (const id of _SETTINGS_OVERLAY_IDS) {
    const el = document.getElementById(id);
    if (el && el.style.display !== 'none') {
      return el.querySelector('[role="dialog"]') || el;
    }
  }
  return null;
}

/* Close settings window */
let _settingsDirty = false;
// 云端直接使用：记录已加载的存储类型，空→非空（首次配置云端）时询问是否开启
let _lastSyncType = '';
// 云端直接使用：记录已保存的开关值，本次保存刚开启时询问是否上传一次缩略图（默认开启）
let _lastCloudDirect = true;
function markSettingsDirty() { _settingsDirty = true; }

// 收集表单输入，未保存的修改在关闭/按 Esc 时提示
function initDirtyTracking() {
  const root = document.getElementById('settings-content');
  if (!root) return;
  const track = (e) => {
    const t = e.target;
    if (t && t.matches && t.matches('input, select, textarea')) {
      // 插件自管输入（data-plugin）单独保存，不计入宿主未保存状态
      if (t.closest && t.closest('[data-plugin]')) return;
      markSettingsDirty();
    }
  };
  root.addEventListener('input', track);
  root.addEventListener('change', track);
}

async function closeSettings() {
  if (_settingsDirty) {
    const ok = await showConfirm('有未保存的更改', '当前修改尚未保存，确定放弃并关闭设置窗口吗？');
    if (!ok) return;
  }
  try { pywebview.api.close_settings(); } catch(e) {}
}

/* Hotkey capture */
let hotkeyCapturing = false;
function startHotkeyCapture(input) {
  if (hotkeyCapturing) return;
  hotkeyCapturing = true;
  input.value = '';
  input.placeholder = '按下快捷键...';
  input.style.borderColor = 'var(--accent)';
  const handler = (e) => {
    e.preventDefault(); e.stopPropagation();
    const parts = [];
    if (e.ctrlKey) parts.push('Ctrl');
    if (e.altKey) parts.push('Alt');
    if (e.shiftKey) parts.push('Shift');
    if (e.metaKey) parts.push('Win');
    const key = e.key;
    if (['Control','Alt','Shift','Meta'].includes(key)) return;
    let mk = key;
    if (mk === ' ') mk = 'Space';
    if (mk.length === 1) mk = mk.toUpperCase();
    parts.push(mk);
    input.value = parts.join('+');
    input.placeholder = '';
    input.style.borderColor = 'var(--border)';
    hotkeyCapturing = false;
    document.removeEventListener('keydown', handler, true);
  };
  document.addEventListener('keydown', handler, true);
}

function toggleSilentStart() {
  const autoStart = document.getElementById('s-auto-start')?.checked === true;
  const row = document.getElementById('s-silent-row');
  if (row) row.style.display = autoStart ? '' : 'none';
}

async function exportLogs() {
  const status = document.getElementById('log-export-status');
  status.textContent = '正在导出...';
  const r = await api('export_logs');
  if (!r || !r.ok) {
    status.textContent = '导出失败：' + ((r && r.error) || '未知错误');
    return;
  }
  status.textContent = '已导出 ' + r.count + ' 条日志：' + r.path;
  showToast('日志已导出');
}

// 网络/LAN 状态色：统一走 CSS token 类，不在 JS 里写死颜色
function setStatusColor(el, mode) {
  if (!el) return;
  el.style.color = '';
  el.classList.remove('status-ok', 'status-error');
  if (mode === 'ok') el.classList.add('status-ok');
  else if (mode === 'error') el.classList.add('status-error');
}

async function checkConnectivity() {
  const el = document.getElementById('s-net-status');
  if (!el) return;
  el.textContent = '正在检查网络...';
  setStatusColor(el, '');
  el.style.color = 'var(--muted)';
  try {
    const r = await api('check_connectivity');
    if (r && r.ok) {
      el.innerHTML = '● 已连接 <span style="opacity:.6">(' + esc(r.latency || '') + ')</span>';
      setStatusColor(el, 'ok');
    } else {
      el.textContent = '● 无网络连接';
      setStatusColor(el, 'error');
    }
  } catch(_) {
    el.textContent = '● 检查失败';
    setStatusColor(el, 'error');
  }
}

/* 局域网互联 */
let lanPollTimer = null;

// 确认弹窗：确定/取消文案可定制（如「开启/关闭」）；Esc/点遮罩关闭返回 null（与点取消的 false 区分）
function showConfirm(title, message, okText = '确定', cancelText = '取消') {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;z-index:200;animation:fadeIn .15s';
    overlay.onclick = (e) => { if (e.target === overlay) { overlay.remove(); resolve(null); } };
    const box = document.createElement('div');
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.style.cssText = 'background:var(--surface);border-radius:var(--radius-lg);padding:24px 28px;width:400px;border:1px solid var(--border);box-shadow:var(--shadow-lg)';
    box.innerHTML = '<div style="margin-bottom:16px"><h2 style="font-size:15px;font-weight:600;color:var(--fg);margin-bottom:8px">' + esc(title) + '</h2><p style="font-size:13px;color:var(--fg-secondary);line-height:1.7;white-space:pre-line">' + esc(message) + '</p></div>'
      + '<div style="display:flex;gap:8px;justify-content:flex-end">'
      + '<button id="sconfirm-cancel" class="btn btn-secondary">' + esc(cancelText) + '</button>'
      + '<button id="sconfirm-ok" class="btn btn-primary">' + esc(okText) + '</button></div>';
    overlay.appendChild(box);
    rememberSettingsFocus();
    document.body.appendChild(overlay);
    document.getElementById('sconfirm-ok').focus();
    const cleanup = () => { overlay.remove(); restoreSettingsFocus(); };
    document.getElementById('sconfirm-ok').onclick = () => { cleanup(); resolve(true); };
    document.getElementById('sconfirm-cancel').onclick = () => { cleanup(); resolve(false); };
    overlay.onkeydown = (e) => { if (e.key === 'Escape') { e.stopPropagation(); cleanup(); resolve(null); } else trapSettingsFocus(box, e); };
  });
}

async function toggleLanSecretConfig() {
  const cb = document.getElementById('s-lan-secret-config');
  if (cb.checked) {
    const ok = await showConfirm('允许密钥传输', '请勿在公共网络或不信任的网络进行此操作！\n\n开启后配置同步将包含 FTP/S3/R2/WebDAV 等密钥字段，密钥将明文传输给局域网内配对设备。\n仅本次会话有效，不写入配置。是否继续？');
    if (!ok) {
      cb.checked = false;
      return;
    }
  }
  const r = await api('lan_set_allow_secret_config', cb.checked === true);
  if (r && r.allow_secret_config !== undefined) cb.checked = r.allow_secret_config;
}

async function toggleLan() {
  const cb = document.getElementById('s-lan-enable');
  if (cb.checked) {
    const port = parseInt(document.getElementById('s-lan-port')?.value) || 17852;
    const secret = document.getElementById('s-lan-secret')?.value || '';
    const r = await api('lan_start', port, secret);
    if (!r || !r.ok) {
      cb.checked = false;
      const st = r && r.status ? r.status : {};
      showToast('启动局域网服务失败：' + (st.last_error || '未知错误'));
    }
  } else {
    await api('lan_stop');
  }
  refreshLanStatus();
}

async function toggleUsb() {
  const cb = document.getElementById('s-usb-enable');
  if (cb.checked) {
    const port = parseInt(document.getElementById('s-lan-port')?.value) || 17852;
    const secret = document.getElementById('s-lan-secret')?.value || '';
    const r = await api('usb_enable', true, port, secret);
    if (!r || !r.ok) {
      cb.checked = false;
      const st = r && r.status ? r.status : {};
      showToast('开启 USB 互联失败：' + (st.last_error || '未知错误'));
    }
  } else {
    await api('usb_enable', false);
  }
  refreshLanStatus();
}

async function refreshLanStatus() {
  const el = document.getElementById('lan-status');
  if (!el) return;
  const r = await api('lan_get_status');
  const ip = await api('lan_get_ip');
  const cc = document.getElementById('s-lan-secret-config');
  if (cc && r) cc.checked = r.allow_secret_config === true;
  // 开关按后端真实状态回填：关掉设置页不再停服，重开时不能误显示为未开启
  const en = document.getElementById('s-lan-enable');
  if (en && r) en.checked = r.lan_on === true;
  const eu = document.getElementById('s-usb-enable');
  if (eu && r) eu.checked = r.usb_on === true;
  if (!r || r.status === 'stopped') {
    el.innerHTML = '● 已停止 <span style="opacity:.6">(端口 ' + (r ? r.port : 17852) + ')</span>';
    setStatusColor(el, '');
    el.style.color = 'var(--muted)';
    if (lanPollTimer) { clearTimeout(lanPollTimer); lanPollTimer = null; }
    updateLanTransfer(null);
    handleLanConfirm(null);
    setLanQrUi(false);
    setUsbQrUi(false);
    renderUsbStatus(r ? r.usb : null);
    renderLanDevices(r ? r.devices : []);
    return;
  }
  if (r.status === 'error') {
    el.innerHTML = '● 启动失败 <span class="status-error">' + esc(r.last_error || '') + '</span>';
    setStatusColor(el, '');
    el.style.color = 'var(--muted)';
    if (lanPollTimer) { clearTimeout(lanPollTimer); lanPollTimer = null; }
    updateLanTransfer(null);
    handleLanConfirm(null);
    setLanQrUi(false);
    setUsbQrUi(false);
    renderUsbStatus(r.usb);
    renderLanDevices(r.devices);
    return;
  }
  const usbOnly = r.iface === '127.0.0.1';
  if (usbOnly) {
    let html = '● 运行中 <span style="opacity:.6">(USB 模式，回环端口 ' + r.port + '，无需网络)</span>';
    if (r.clients && r.clients.length) {
      html += '<br>已连接设备：' + r.clients.map(c => '<code>' + esc(c.addr) + '</code>').join('、');
    }
    el.innerHTML = html;
  } else {
    let html = '● 运行中 <span style="opacity:.6">(端口 ' + r.port + '，IP ' + esc(ip) + ')</span>';
    // 发现诊断：区分「广播没到」与「回了但手机没收」，避免只能盲猜防火墙
    if (!r.discover_count) {
      html += '<br><span style="opacity:.6">尚未收到手机发现广播。请确认手机与电脑在同一网段，并在系统防火墙放行 UDP/TCP 端口 ' + r.port + '。</span>';
    } else if (r.last_reply_error) {
      html += '<br><span class="status-error">回包失败：' + esc(r.last_reply_error) + '</span>';
    } else {
      html += '<br><span style="opacity:.6">已收到 ' + r.discover_count + ' 次发现请求';
      if (r.last_discover_from) html += '（最近来自 ' + esc(r.last_discover_from) + '）';
      html += '</span>';
    }
    if (r.clients && r.clients.length) {
      html += '<br>已连接设备：' + r.clients.map(c => '<code>' + esc(c.addr) + '</code>').join('、');
    }
    el.innerHTML = html;
  }
  setStatusColor(el, 'ok');
  setLanQrUi(!usbOnly);
  setUsbQrUi(r.usb_on === true);
  renderUsbStatus(r.usb);
  renderLanDevices(r.devices);
  if (lanPollTimer) { clearTimeout(lanPollTimer); lanPollTimer = null; }
  lanPollStatus = async () => {
    lanPollTimer = null;
    const r2 = await api('lan_get_status');
    if (!r2 || r2.status !== 'running') { refreshLanStatus(); return; }
    handleLanConfirm(r2.pending_confirm);
    renderLanDevices(r2.devices);
    renderUsbStatus(r2.usb);
    const fast = updateLanTransfer(r2.transfer);
    lanPollTimer = setTimeout(lanPollStatus, fast ? 300 : 5000);
  };
  lanPollTimer = setTimeout(lanPollStatus, 5000);
}

/* 互联设备列表（lan.py 持久化，按最近配对时间排序，在线状态来自当前连接） */
let lanDevicesCache = [];
function renderLanDevices(devices) {
  lanDevicesCache = Array.isArray(devices) ? devices : [];
  const box = document.getElementById('lan-devices');
  const section = document.getElementById('lan-devices-section');
  if (!box) return;
  const list = lanDevicesCache;
  if (!list.length) {
    box.style.display = 'none';
    box.innerHTML = '';
    if (section) section.style.display = 'none';
    return;
  }
  const rows = list.map(d => {
    const info = [d.name || '未知设备', d.os, d.ver, d.model].filter(Boolean).map(esc).join(' · ');
    const stateText = d.online ? '在线' : (d.last_seen ? lanSeenText(d.last_seen) : '离线');
    const stateColor = d.online ? 'var(--success)' : 'var(--muted)';
    return '<div style="display:flex;align-items:center;gap:8px;padding:4px 8px;border:1px solid var(--border);border-radius:6px;margin-bottom:4px;font-size:11.5px">'
      + '<span style="width:6px;height:6px;border-radius:50%;flex:none;background:' + stateColor + '"></span>'
      + '<span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--fg-secondary)">' + info + '</span>'
      + '<code style="color:var(--muted)">' + esc(d.ip) + '</code>'
      + '<span style="color:' + stateColor + '">' + stateText + '</span>'
      + '</div>';
  }).join('');
  box.style.display = 'block';
  if (section) section.style.display = 'block';
  box.innerHTML = rows;
}

/* 最近配对时间：今天显示时分，其他显示月日 */
function lanSeenText(ts) {
  const d = new Date(ts * 1000);
  if (!ts || isNaN(d.getTime())) return '离线';
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  if (d.toDateString() === now.toDateString()) return '今天 ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  return (d.getMonth() + 1) + '月' + d.getDate() + '日';
}

/* 局域网连接二维码（仅服务运行时可生成，内容 = IP + 端口 + 密钥） */
function setLanQrUi(running) {
  const btn = document.getElementById('btn-lan-qr');
  if (btn) btn.style.display = running ? '' : 'none';
  if (!running) {
    const wrap = document.getElementById('lan-qr-wrap');
    if (wrap) { wrap.style.display = 'none'; wrap.innerHTML = ''; }
  }
}

async function showLanQr() {
  const wrap = document.getElementById('lan-qr-wrap');
  if (!wrap) return;
  wrap.style.display = 'block';
  wrap.innerHTML = '<div style="font-size:12px;color:var(--fg-secondary)">正在生成二维码…</div>';
  const r = await api('lan_qr');
  if (!r || !r.ok) {
    wrap.style.display = 'none';
    wrap.innerHTML = '';
    showToast((r && r.error) || '生成二维码失败');
    return;
  }
  wrap.innerHTML = '<img src="' + r.qr + '" alt="局域网连接二维码" style="width:180px;height:180px;border-radius:8px;background:#fff;padding:8px">'
    + '<div style="font-size:11.5px;color:var(--muted);margin-top:8px">用手机 OhMyMeme 扫描连接（设置 → 互联 → 扫码连接）</div>';
}

/* USB 互联状态（轮询 lan_get_status 的 usb 块：ADB 就绪 / 设备 / 端口转发） */
function renderUsbStatus(u) {
  const el = document.getElementById('usb-status');
  if (!el) return;
  if (!u || !u.enabled) {
    el.innerHTML = '● 未开启 <span style="opacity:.6">(开启后自动检测 ADB 与 USB 设备)</span>';
    return;
  }
  let html = '● 已开启';
  if (!u.adb_ok) {
    html += '<br><span class="status-error">' + esc(u.adb_error || 'ADB 准备中，请稍候…') + '</span>';
    el.innerHTML = html;
    return;
  }
  const devs = u.devices || [];
  if (!devs.length) {
    html += '<br><span style="opacity:.6">未检测到设备。请用 USB 线连接手机、开启 USB 调试，并在手机上允许「允许 USB 调试」。</span>';
  } else {
    devs.forEach(d => {
      let stateText, stateColor;
      if (d.state === 'device') {
        stateText = d.forwarded ? '已连接 · 端口已转发' : '已连接 · 转发中…';
        stateColor = 'var(--success)';
      } else if (d.state === 'unauthorized') {
        stateText = '未授权 · 请在手机上确认 USB 调试授权';
        stateColor = 'var(--muted)';
      } else {
        stateText = '离线';
        stateColor = 'var(--muted)';
      }
      html += '<br><span style="color:' + stateColor + '">● ' + esc(d.serial)
        + (d.model ? ' <span style="opacity:.6">' + esc(d.model) + '</span>' : '')
        + ' <span style="opacity:.8">' + stateText + '</span></span>';
    });
  }
  el.innerHTML = html;
}

/* USB 二维码按钮与二维码区域（USB 互联开启且服务运行时可生成） */
function setUsbQrUi(running) {
  const btn = document.getElementById('btn-usb-qr');
  if (btn) btn.style.display = running ? '' : 'none';
  if (!running) {
    const wrap = document.getElementById('usb-qr-wrap');
    if (wrap) { wrap.style.display = 'none'; wrap.innerHTML = ''; }
  }
}

async function showUsbQr() {
  const wrap = document.getElementById('usb-qr-wrap');
  if (!wrap) return;
  wrap.style.display = 'block';
  wrap.innerHTML = '<div style="font-size:12px;color:var(--fg-secondary)">正在生成二维码…</div>';
  const r = await api('usb_qr');
  if (!r || !r.ok) {
    wrap.style.display = 'none';
    wrap.innerHTML = '';
    showToast((r && r.error) || '生成二维码失败');
    return;
  }
  wrap.innerHTML = '<img src="' + r.qr + '" alt="USB 互联二维码" style="width:180px;height:180px;border-radius:8px;background:#fff;padding:8px">'
    + '<div style="font-size:11.5px;color:var(--muted);margin-top:8px">用手机 OhMyMeme 扫描连接（设置 → 互联 → 扫码连接），经 USB 走 127.0.0.1，无需网络</div>';
}

/* LAN 传输进度与设备确认（设置页，轮询 lan_get_status） */
let lanPollStatus = null;
let lanProgressShown = false;
let lanProgressBg = false;
let lanProgressActive = false;
let lanConfirmShown = false;
let lanConfirmAck = false;

function hideLanProgress() {
  lanProgressBg = true;
  document.getElementById('lan-progress-overlay').style.display = 'none';
  if (lanProgressShown) { lanProgressShown = false; restoreSettingsFocus(); }
}

function updateLanTransfer(t) {
  const overlay = document.getElementById('lan-progress-overlay');
  const active = !!(t && t.active);
  if (!active) {
    lanProgressActive = false;
    lanProgressBg = false;
    if (lanProgressShown) {
      lanProgressShown = false;
      overlay.style.display = 'none';
      restoreSettingsFocus();
    }
    return false;
  }
  if (!lanProgressActive) {
    lanProgressActive = true;
    if (!lanProgressBg) {
      rememberSettingsFocus();
      overlay.style.display = 'flex';
      lanProgressShown = true;
    }
  } else if (!lanProgressBg && !lanProgressShown) {
    rememberSettingsFocus();
    overlay.style.display = 'flex';
    lanProgressShown = true;
  }
  document.getElementById('lan-progress-title').textContent = t.direction === 'receive' ? '接收手机数据' : '发送到手机';
  document.getElementById('lan-progress-file').textContent = t.current_file || '';
  const barWrap = document.getElementById('lan-progress-bar-wrap');
  const pctEl = document.getElementById('lan-progress-pct');
  if (t.bytes_total > 0) {
    const pct = Math.min(Math.floor((t.bytes_done || 0) * 100 / t.bytes_total), 99);
    barWrap.style.display = '';
    document.getElementById('lan-progress-bar').style.width = pct + '%';
    pctEl.textContent = pct + '%';
  } else if (t.files_total > 0) {
    const pct = Math.min(Math.floor((t.files_done || 0) * 100 / t.files_total), 99);
    barWrap.style.display = '';
    document.getElementById('lan-progress-bar').style.width = pct + '%';
    pctEl.textContent = (t.files_done || 0) + '/' + t.files_total + ' 文件';
  } else {
    barWrap.style.display = 'none';
    pctEl.textContent = '已传输 ' + (t.files_done || 0) + ' 文件';
  }
  const speedEl = document.getElementById('lan-progress-speed');
  const elapsed = Date.now() / 1000 - (t.start_time || 0);
  if (t.bytes_done > 0 && elapsed > 0.5) {
    speedEl.textContent = formatSpeed(t.bytes_done / elapsed);
  } else {
    speedEl.textContent = '';
  }
  return true;
}

function showLanDeviceConfirm(d) {
  if (!d) return;
  lanConfirmAck = false;
  lanConfirmShown = true;
  document.getElementById('lan-confirm-name').textContent = d.name || '未知设备';
  const parts = [d.model, d.os, d.ver].filter(x => x);
  document.getElementById('lan-confirm-detail').textContent = parts.join(' · ');
  rememberSettingsFocus();
  document.getElementById('lan-confirm-overlay').style.display = 'flex';
  document.getElementById('btn-lan-confirm-allow').focus();
}
window.showLanDeviceConfirm = showLanDeviceConfirm;

function lanConfirm(approved) {
  lanConfirmShown = false;
  lanConfirmAck = true;
  document.getElementById('lan-confirm-overlay').style.display = 'none';
  restoreSettingsFocus();
  const r = api('lan_confirm_device', approved);
  if (r && typeof r.catch === 'function') r.catch(() => {});
}

function handleLanConfirm(pending) {
  if (pending) {
    if (!lanConfirmShown && !lanConfirmAck) showLanDeviceConfirm(pending);
  } else {
    if (lanConfirmShown) {
      lanConfirmShown = false;
      document.getElementById('lan-confirm-overlay').style.display = 'none';
      restoreSettingsFocus();
    }
    lanConfirmAck = false;
  }
}

/* Load settings */
async function getSettings() {
  const s = await api('get_settings');
  if (!s) return false;
  applyTheme(s.theme);
  const hk = document.getElementById('s-hotkey');
  const gif = document.getElementById('s-gif');
  const as = document.getElementById('s-auto-start');
  const ss = document.getElementById('s-silent-start');
  if (hk && s.hotkey) hk.value = s.hotkey;
  const hsam = document.getElementById('s-hotkey-show-at-mouse');
  if (hsam) hsam.checked = s.hotkey_show_at_mouse === true;
  if (gif) gif.checked = s.auto_play_gif !== false;
  const hp = document.getElementById('s-hover-play');
  if (hp) hp.checked = s.hover_to_play === true;
  const hz = document.getElementById('s-hover-zoom');
  if (hz) hz.checked = s.hover_zoom !== false;
  const wr = document.getElementById('s-window-resize');
  if (wr) wr.checked = s.window_resize_enabled === true;
  winResizeEnabled = s.window_resize_enabled === true;
  applyWindowResizeHandles();
  const to = document.getElementById('s-try-original');
  if (to) to.checked = s.try_original_image === true;  // DeepSeek V4 Flash
  const cm = document.getElementById('s-copy-mode');
  if (cm) cm.value = String(s.copy_resize_mode ?? 4);
  const caw = document.getElementById('s-copy-avoid-webp');
  if (caw) caw.checked = s.copy_avoid_webp === true;
  const dah = document.getElementById('s-disable-auto-hide');
  if (dah) dah.checked = s.disable_auto_hide === true;
  const inl = document.getElementById('s-import-no-limit');
  if (inl) inl.checked = s.import_no_limit === true;
  if (as) as.checked = s.auto_start === true;
  if (ss) ss.checked = s.silent_start === true;
  const unc = document.getElementById('s-show-uncategorized');
  if (unc) unc.checked = s.show_uncategorized !== false;
  const rec = document.getElementById('s-record-recent');
  if (rec) rec.checked = s.record_recent_use !== false;
  const ssa = document.getElementById('s-show-startup-anim');
  if (ssa) ssa.checked = s.show_startup_animation !== false;
  toggleSilentStart();
  const sa = document.getElementById('s-sync-auto');
  const st = document.getElementById('s-sync-type');
  if (sa) sa.checked = s.sync_auto_sync === true;
  const dr = document.getElementById('s-delete-remote');
  if (dr) dr.checked = s.sync_delete_remote === true;
  const mit = document.getElementById('s-manifest-include-tags');
  if (mit) mit.checked = s.manifest_include_tags !== false;
  const mic = document.getElementById('s-manifest-include-collections');
  if (mic) mic.checked = s.manifest_include_collections !== false;
  const mif = document.getElementById('s-manifest-include-favorites');
  if (mif) mif.checked = s.manifest_include_favorites !== false;
  const cld = document.getElementById('s-cloud-direct');
  if (cld) cld.checked = s.cloud_direct === true;
  _lastCloudDirect = s.cloud_direct === true;
  const ctp = document.getElementById('s-cloud-thumb-push');
  if (ctp) ctp.checked = s.cloud_thumb_auto_push !== false;
  if (st) { st.value = s.sync_type || ''; toggleSyncType(); _lastSyncType = s.sync_type || ''; }
  document.getElementById('s-ftp-host').value = s.ftp_host || '';
  document.getElementById('s-ftp-port').value = s.ftp_port || 21;
  document.getElementById('s-ftp-user').value = s.ftp_user || '';
  document.getElementById('s-ftp-pass').value = s.ftp_password || '';
  document.getElementById('s-ftp-path').value = s.ftp_path || '/';
  document.getElementById('s3-endpoint').value = s.s3_endpoint || '';
  const s3Addr = document.getElementById('s3-addressing-style');
  if (s3Addr) s3Addr.value = s.s3_addressing_style || 'virtual';
  const s3Sig = document.getElementById('s3-signature-version');
  if (s3Sig) s3Sig.value = s.s3_signature_version || 's3';
  document.getElementById('s3-region').value = s.s3_region || '';
  document.getElementById('s3-bucket').value = s.s3_bucket || '';
  document.getElementById('s3-access-key').value = s.s3_access_key || '';
  document.getElementById('s3-secret-key').value = s.s3_secret_key || '';
  document.getElementById('s3-path').value = s.s3_path || '';
  document.getElementById('r2-account-id').value = s.r2_account_id || '';
  document.getElementById('r2-access-key-id').value = s.r2_access_key_id || '';
  document.getElementById('r2-secret-access-key').value = s.r2_secret_access_key || '';
  document.getElementById('r2-bucket').value = s.r2_bucket || '';
  document.getElementById('r2-path').value = s.r2_path || '';
  document.getElementById('wd-url').value = s.webdav_url || '';
  document.getElementById('wd-user').value = s.webdav_user || '';
  document.getElementById('wd-pass').value = s.webdav_password || '';
  document.getElementById('wd-path').value = s.webdav_path || '';
  const wdi = document.getElementById('s-webdav-insecure');
  if (wdi) wdi.checked = s.webdav_allow_insecure === true;
  const lport = document.getElementById('s-lan-port');
  if (lport) lport.value = s.lan_port || 17852;
  const lsec = document.getElementById('s-lan-secret');
  if (lsec) lsec.value = s.lan_secret || '';
  const tgtd = document.getElementById('s-tg-tdata');
  if (tgtd && s.tg_tdata_path) tgtd.value = s.tg_tdata_path;
  checkConnectivity();  // DeepSeek V4 Flash
  loadStorageInfo();
  refreshLanStatus();
  _settingsDirty = false;
  return true;
}

let pendingStorageDir = null;

function formatSize(bytes) {
  if (!bytes) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let v = bytes, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(v >= 100 ? 0 : 1) + ' ' + units[i];
}

async function loadStorageInfo() {
  let st = null;
  try { st = await api('get_storage_info'); } catch (e) { st = null; }
  if (!st) return;
  const el = document.getElementById('s-cache-dir');
  if (el && st.cache_dir) el.value = st.cache_dir;
  const status = document.getElementById('s-storage-status');
  if (status) {
    status.textContent = '共 ' + (st.file_count || 0) + ' 个表情包，约 ' + formatSize(st.total_size || 0)
      + (st.custom ? '' : '（默认位置）');
  }
}

async function pickStorageDir() {
  const status = document.getElementById('s-storage-status');
  let r = null;
  try { r = await api('pick_storage_dir'); } catch (e) { r = null; }
  if (!r || !r.ok) {
    if (status && !(r && r.cancelled)) status.textContent = '无法打开目录选择对话框';
    return;
  }
  pendingStorageDir = r.path;
  const newDir = document.getElementById('s-cache-dir-new');
  const pending = document.getElementById('s-storage-pending');
  if (newDir) newDir.value = r.path;
  if (pending) pending.style.display = 'block';
  if (status) status.textContent = '';
}

function cancelStoragePick() {
  pendingStorageDir = null;
  const pending = document.getElementById('s-storage-pending');
  if (pending) pending.style.display = 'none';
  loadStorageInfo();
}

let storageMigrateTimer = null;
async function applyStorageDir() {
  if (!pendingStorageDir) return;
  const moveEl = document.getElementById('s-move-files');
  const move = moveEl ? moveEl.checked === true : true;
  const btn = document.getElementById('btn-storage-apply');
  const status = document.getElementById('s-storage-status');
  const pending = document.getElementById('s-storage-pending');
  if (btn) btn.disabled = true;
  try {
    const r = await api('apply_storage_dir', pendingStorageDir, move);
    if (!r || !r.ok) {
      if (status) status.textContent = '应用失败：' + (r && r.error ? r.error : '未知错误');
      return;
    }
    pendingStorageDir = null;
    if (pending) pending.style.display = 'none';
    if (move && r.async) {
      // 后台迁移：弹出进度覆盖层轮询
      showStorageMigration();
      return;
    }
    const el = document.getElementById('s-cache-dir');
    if (el && r.cache_dir) el.value = r.cache_dir;
    let msg = '已应用新存储目录';
    if (r.moved > 0) msg += '，已移动 ' + r.moved + ' 个文件';
    if (r.failed && r.failed.length) msg += '，失败 ' + r.failed.length + ' 个：' + r.failed.map(f => f.path || f.name).join('、');
    if (status) status.textContent = msg;
    showToast('存储位置已更新');
  } catch (e) {
    if (status) status.textContent = '应用失败：' + (e && e.message ? e.message : '未知错误');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function showStorageMigration() {
  document.getElementById('storage-migrate-title').textContent = '正在迁移表情包...';
  document.getElementById('storage-migrate-file').textContent = '准备中';
  document.getElementById('storage-migrate-bar').style.width = '0%';
  document.getElementById('storage-migrate-pct').textContent = '0%';
  document.getElementById('storage-migrate-count').textContent = '';
  const cancelBtn = document.getElementById('btn-storage-migrate-cancel');
  if (cancelBtn) { cancelBtn.style.display = 'inline-block'; cancelBtn.disabled = false; }
  rememberSettingsFocus();
  document.getElementById('storage-migrate-overlay').style.display = 'flex';
  if (storageMigrateTimer) clearInterval(storageMigrateTimer);
  storageMigrateTimer = setInterval(pollStorageMigration, 300);
  pollStorageMigration();
}

function hideStorageMigration(restore = true, clearTimer = true) {
  // 后台运行时保留轮询（clearTimer=false），使完成/失败/取消状态仍可被观察到；
  // 终态关闭才清 timer
  if (clearTimer && storageMigrateTimer) { clearInterval(storageMigrateTimer); storageMigrateTimer = null; }
  document.getElementById('storage-migrate-overlay').style.display = 'none';
  if (restore) restoreSettingsFocus();
}

async function pollStorageMigration() {
  let s = null;
  try { s = await api('get_storage_migration_progress'); } catch (e) { s = null; }
  if (!s) return;
  const bar = document.getElementById('storage-migrate-bar');
  const pct = document.getElementById('storage-migrate-pct');
  const file = document.getElementById('storage-migrate-file');
  const count = document.getElementById('storage-migrate-count');
  if (bar) bar.style.width = (s.progress || 0) + '%';
  if (pct) pct.textContent = (s.progress || 0) + '%';
  if (file) file.textContent = s.current || s.message || '';
  if (count) count.textContent = s.total > 0 ? ('已迁移 ' + (s.moved || 0) + ' / ' + s.total + ' 个') : '';
  if (!s.status || s.status === 'idle' || s.status === 'running') return;
  // 结束状态：done/error/cancelled
  hideStorageMigration(false);
  const status = document.getElementById('s-storage-status');
  if (s.status === 'done') {
    if (status) status.textContent = '迁移完成，新存储目录已生效（' + (s.total || 0) + ' 个文件）';
    showToast('存储位置已更新');
    location.reload();
  } else if (s.status === 'cancelled') {
    if (status) status.textContent = '迁移已取消，已回滚已移动文件（原存储目录未变）';
    showToast('已取消迁移');
  } else {
    if (status) status.textContent = '迁移失败：' + (s.error || '未知错误') + '（已回滚，原存储目录未变）';
    showToast('迁移失败');
  }
}

function cancelStorageMigration() {
  const btn = document.getElementById('btn-storage-migrate-cancel');
  if (btn) btn.disabled = true;
  const title = document.getElementById('storage-migrate-title');
  if (title) title.textContent = '正在取消...';
  api('cancel_storage_migration').catch(() => {});
  // overlay 由 pollStorageMigration 收到 cancelled 后自动关闭
}

function toggleSyncType() {
  const t = document.getElementById('s-sync-type')?.value;
  const f = document.getElementById('s-sync-ftp');
  const s3 = document.getElementById('s-sync-s3');
  const r2 = document.getElementById('s-sync-r2');
  const wd = document.getElementById('s-sync-webdav');
  const o = document.getElementById('s-sync-options');
  const b = document.getElementById('s-sync-buttons');
  if (f) f.style.display = t === 'ftp' ? 'block' : 'none';
  if (s3) s3.style.display = t === 's3' ? 'block' : 'none';
  if (r2) r2.style.display = t === 'r2' ? 'block' : 'none';
  if (wd) wd.style.display = t === 'webdav' ? 'block' : 'none';
  if (o) o.style.display = t ? 'block' : 'none';
  if (b) b.style.display = t ? 'block' : 'none';
}

// 云端直接使用：首次配置云端（存储类型空→非空）时用「开启/关闭」二选一确认（Esc/遮罩=不改动）
async function onSyncTypeChange() {
  const t = document.getElementById('s-sync-type')?.value || '';
  const wasEmpty = !_lastSyncType;
  _lastSyncType = t;
  if (!wasEmpty || !t) return;
  const cd = document.getElementById('s-cloud-direct');
  if (!cd) return;
  const on = await showConfirm(
    '云端直接使用',
    '检测到刚配置云端同步。是否开启「云端直接使用」？开启后启动时会显示云端缺失的表情（带云角标），点击即可下载并自动复制使用。',
    '开启',
    '关闭'
  );
  if (on === null) return;
  const want = on === true;
  if (cd.checked !== want) {
    cd.checked = want;
    _settingsDirty = true;
  }
}

function collectSyncSettings() {
  return {
    sync_auto_fetch_index: false,
    sync_auto_sync: document.getElementById('s-sync-auto')?.checked === true,
    sync_type: document.getElementById('s-sync-type')?.value || '',
    sync_delete_remote: document.getElementById('s-delete-remote')?.checked === true,
    sync_remove_local: false,
    sync_hide_upload_warning: false,
    show_upload_progress: true,
    show_upload_done: true,
    show_download_progress: true,
    show_download_done: true,
    manifest_include_tags: document.getElementById('s-manifest-include-tags')?.checked !== false,
    manifest_include_collections: document.getElementById('s-manifest-include-collections')?.checked !== false,
    manifest_include_favorites: document.getElementById('s-manifest-include-favorites')?.checked !== false,
    cloud_direct: document.getElementById('s-cloud-direct')?.checked === true,
    cloud_thumb_auto_push: document.getElementById('s-cloud-thumb-push')?.checked === true,
    ftp_host: document.getElementById('s-ftp-host')?.value || '',
    ftp_port: parseInt(document.getElementById('s-ftp-port')?.value) || 21,
    ftp_user: document.getElementById('s-ftp-user')?.value || '',
    ftp_password: document.getElementById('s-ftp-pass')?.value || '',
    ftp_path: document.getElementById('s-ftp-path')?.value || '/',
    s3_endpoint: document.getElementById('s3-endpoint')?.value || '',
    s3_region: document.getElementById('s3-region')?.value || '',
    s3_bucket: document.getElementById('s3-bucket')?.value || '',
    s3_access_key: document.getElementById('s3-access-key')?.value || '',
    s3_secret_key: document.getElementById('s3-secret-key')?.value || '',
    s3_path: document.getElementById('s3-path')?.value || '',
    s3_addressing_style: document.getElementById('s3-addressing-style')?.value || 'virtual',
    s3_signature_version: document.getElementById('s3-signature-version')?.value || 's3',
    r2_account_id: document.getElementById('r2-account-id')?.value || '',
    r2_access_key_id: document.getElementById('r2-access-key-id')?.value || '',
    r2_secret_access_key: document.getElementById('r2-secret-access-key')?.value || '',
    r2_bucket: document.getElementById('r2-bucket')?.value || '',
    r2_path: document.getElementById('r2-path')?.value || '',
    webdav_url: document.getElementById('wd-url')?.value || '',
    webdav_user: document.getElementById('wd-user')?.value || '',
    webdav_password: document.getElementById('wd-pass')?.value || '',
    webdav_path: document.getElementById('wd-path')?.value || '',
    webdav_allow_insecure: document.getElementById('s-webdav-insecure')?.checked === true,
  };
}

function validateSync(sync) {
  if (sync.sync_type === 'ftp') {
    if (!sync.ftp_host.trim()) {
      showToast('请输入 FTP 服务器地址');
      return false;
    }
    const port = parseInt(sync.ftp_port);
    if (!port || port < 1 || port > 65535) {
      showToast('端口号无效（1-65535）');
      return false;
    }
  }
  if (sync.sync_type === 's3') {
    if (!sync.s3_endpoint.trim()) {
      showToast('请输入 Endpoint URL');
      return false;
    }
    if (!sync.s3_bucket.trim()) {
      showToast('请输入 Bucket 名称');
      return false;
    }
  }
  if (sync.sync_type === 'r2') {
    if (!sync.r2_account_id.trim()) {
      showToast('请输入 Cloudflare Account ID');
      return false;
    }
    if (!sync.r2_bucket.trim()) {
      showToast('请输入 Bucket 名称');
      return false;
    }
  }
  if (sync.sync_type === 'webdav') {
    if (!sync.webdav_url.trim()) {
      showToast('请输入 WebDAV URL');
      return false;
    }
  }
  return true;
}

let settingsQueue = Promise.resolve();

// 按提交顺序执行保存和重置，失败后仍允许后续操作。
function queueSettings(action) {
  const pending = settingsQueue.then(action);
  settingsQueue = pending.catch(e => {
    console.error('settings error', e);
    showToast('设置操作失败，请重试');
  });
  return settingsQueue;
}

// 捕获本次设置后排队保存。
async function saveSettings() {
  const hotkey = document.getElementById('s-hotkey')?.value || 'Ctrl+Alt+N';
  const gif = document.getElementById('s-gif')?.checked !== false;
  const try_original = document.getElementById('s-try-original')?.checked === true;  // DeepSeek V4 Flash
  const copy_mode = parseInt(document.getElementById('s-copy-mode')?.value || '1', 10);
  const copy_avoid_webp = document.getElementById('s-copy-avoid-webp')?.checked === true;
  const hotkey_show_at_mouse = document.getElementById('s-hotkey-show-at-mouse')?.checked === true;
  const disable_auto_hide = document.getElementById('s-disable-auto-hide')?.checked === true;
  const import_no_limit = document.getElementById('s-import-no-limit')?.checked === true;
  const auto_start = document.getElementById('s-auto-start')?.checked === true;
  const silent_start = document.getElementById('s-silent-start')?.checked === true;
  const show_uncategorized = document.getElementById('s-show-uncategorized')?.checked !== false;
  const record_recent_use = document.getElementById('s-record-recent')?.checked !== false;
  const show_startup_animation = document.getElementById('s-show-startup-anim')?.checked !== false;
  const manifest_include_tags = document.getElementById('s-manifest-include-tags')?.checked !== false;
  const manifest_include_favorites = document.getElementById('s-manifest-include-favorites')?.checked !== false;
  const sync = collectSyncSettings();
  if (!validateSync(sync)) return;
  const lan_port = parseInt(document.getElementById('s-lan-port')?.value) || 17852;
  const lan_secret = document.getElementById('s-lan-secret')?.value || '';
  const hover_play = document.getElementById('s-hover-play')?.checked === true;
  const hover_zoom = document.getElementById('s-hover-zoom')?.checked !== false;
  const window_resize_enabled = document.getElementById('s-window-resize')?.checked === true;
  const theme = document.getElementById('s-theme').value === 'light' ? 'light' : 'dark';
  const values = {
    theme,
    hotkey, hotkey_show_at_mouse, auto_play_gif: gif, hover_to_play: hover_play,
    hover_zoom,
    disable_auto_hide,
    import_no_limit,
    window_resize_enabled,
    try_original_image: try_original,  // DeepSeek V4 Flash
    copy_resize_mode: copy_mode,
    copy_avoid_webp,
    auto_start, silent_start, show_uncategorized, record_recent_use,
    show_startup_animation, manifest_include_tags, manifest_include_favorites,
    lan_port, lan_secret,
    ...sync
  };
  return queueSettings(async () => {
    const saved = await api('save_settings', values);
    if (!saved || saved.ok !== true) {
      showToast('保存设置失败，请重试');
      return;
    }
    applyTheme(saved.theme);
    showToast('设置已保存');
    _settingsDirty = false;
    winResizeEnabled = window_resize_enabled;
    applyWindowResizeHandles();
    // 云端直接使用刚开启：询问是否立即上传一次，把缩略图推上云端供缺失表情显示
    const cloudNow = sync.cloud_direct === true;
    if (cloudNow && !_lastCloudDirect && sync.sync_type) {
      const up = await showConfirm(
        '上传缩略图',
        '云端直接使用需要云端存有缩略图才能正常显示缺失表情。是否立即上传一次（同步本地表情与缩略图）？'
      );
      if (up) await syncPush();
    }
    _lastCloudDirect = cloudNow;
  });
}

// 打开设置向导：聚焦主窗口并显示向导覆盖层；成功后关闭设置窗口保证主窗口可见
async function openSetupGuide() {
  try {
    const ok = await api('open_guide');
    if (ok === true) {
      showToast('已在主窗口打开设置向导');
      closeSettings();
    } else if (ok === false) {
      showToast('打开向导失败');
    } else {
      showToast('打开向导失败：接口未就绪，请重启软件');
    }
  } catch (e) {
    console.error('openSetupGuide error', e);
    showToast('打开向导失败');
  }
}

// 打开环境检测窗口（独立子进程，非阻塞）
async function openEnvCheck() {
  try {
    const ok = await api('open_env_check');
    if (ok === true) {
      showToast('已打开环境检测窗口');
    } else {
      showToast('打开环境检测失败');
    }
  } catch (e) {
    console.error('openEnvCheck error', e);
    showToast('打开环境检测失败');
  }
}

// 重置与保存共享队列，避免相互覆盖。
function resetSettings() {
  return queueSettings(resetSettingsNow);
}

// 回填已持久化的默认设置。
async function resetSettingsNow() {
  const s = await api('reset_settings');
  if (!s || s.ok === false) {
    showToast('恢复默认设置失败，请重试');
    return;
  }
  if (s) {
    applyTheme(s.theme);
    const hk = document.getElementById('s-hotkey');
    const gif = document.getElementById('s-gif');
    const as = document.getElementById('s-auto-start');
    const ss = document.getElementById('s-silent-start');
    if (hk) hk.value = s.hotkey;
    const hsam = document.getElementById('s-hotkey-show-at-mouse');
    if (hsam) hsam.checked = s.hotkey_show_at_mouse === true;
    if (gif) gif.checked = s.auto_play_gif !== false;
    const hp = document.getElementById('s-hover-play');
    if (hp) hp.checked = s.hover_to_play === true;
    const hz = document.getElementById('s-hover-zoom');
    if (hz) hz.checked = true;
    const wr2 = document.getElementById('s-window-resize');
    if (wr2) wr2.checked = false;
    winResizeEnabled = false;
    applyWindowResizeHandles();
    const tgtd = document.getElementById('s-tg-tdata');
    if (tgtd) tgtd.value = s.tg_tdata_path || '';
    const to = document.getElementById('s-try-original');  // DeepSeek V4 Flash
    if (to) to.checked = false;
    const cm = document.getElementById('s-copy-mode');
    if (cm) cm.value = String(s.copy_resize_mode ?? 4);
    const caw2 = document.getElementById('s-copy-avoid-webp');
    if (caw2) caw2.checked = s.copy_avoid_webp === true;
    const dah2 = document.getElementById('s-disable-auto-hide');
    if (dah2) dah2.checked = s.disable_auto_hide === true;
    const inl2 = document.getElementById('s-import-no-limit');
    if (inl2) inl2.checked = s.import_no_limit === true;
    if (as) as.checked = s.auto_start === true;
    if (ss) ss.checked = s.silent_start === true;
    toggleSilentStart();
    checkConnectivity();  // DeepSeek V4 Flash
    const sa = document.getElementById('s-sync-auto');
    const st = document.getElementById('s-sync-type');
    if (sa) sa.checked = false;
    const dr2 = document.getElementById('s-delete-remote');
    if (dr2) dr2.checked = false;
    const mit2 = document.getElementById('s-manifest-include-tags');
    if (mit2) mit2.checked = true;
    const mic2 = document.getElementById('s-manifest-include-collections');
    if (mic2) mic2.checked = true;
    const mif2 = document.getElementById('s-manifest-include-favorites');
    if (mif2) mif2.checked = true;
    const cld2 = document.getElementById('s-cloud-direct');
    if (cld2) cld2.checked = true;
    _lastCloudDirect = true;
    const ctp2 = document.getElementById('s-cloud-thumb-push');
    if (ctp2) ctp2.checked = true;
    if (st) { st.value = ''; toggleSyncType(); _lastSyncType = ''; }
    document.getElementById('s-ftp-host').value = '';
    document.getElementById('s-ftp-port').value = '21';
    document.getElementById('s-ftp-user').value = '';
    document.getElementById('s-ftp-pass').value = '';
    document.getElementById('s-ftp-path').value = '/';
    document.getElementById('s3-endpoint').value = '';
    document.getElementById('s3-region').value = '';
    document.getElementById('s3-bucket').value = '';
    document.getElementById('s3-access-key').value = '';
    document.getElementById('s3-secret-key').value = '';
    document.getElementById('s3-path').value = '';
    document.getElementById('r2-account-id').value = '';
    document.getElementById('r2-access-key-id').value = '';
    document.getElementById('r2-secret-access-key').value = '';
    document.getElementById('r2-bucket').value = '';
    document.getElementById('r2-path').value = '';
    document.getElementById('wd-url').value = '';
    document.getElementById('wd-user').value = '';
    document.getElementById('wd-pass').value = '';
    document.getElementById('wd-path').value = '';
    const wdi2 = document.getElementById('s-webdav-insecure');
    if (wdi2) wdi2.checked = false;
    const rec = document.getElementById('s-record-recent');
    if (rec) rec.checked = true;
    const ssa = document.getElementById('s-show-startup-anim');
    if (ssa) ssa.checked = true;
    const lport = document.getElementById('s-lan-port');
    if (lport) lport.value = '17852';
    const lsec = document.getElementById('s-lan-secret');
    if (lsec) lsec.value = '';
    const le = document.getElementById('s-lan-enable');
    if (le) le.checked = false;
    const lcc = document.getElementById('s-lan-secret-config');
    if (lcc) lcc.checked = false;
    const leu = document.getElementById('s-usb-enable');
    if (leu) leu.checked = false;
    await api('lan_stop');
    await api('usb_enable', false);
    await api('lan_set_allow_secret_config', false);
    refreshLanStatus();
    showToast('已恢复默认设置');
    _settingsDirty = false;
  }
}

async function testSync(isRetry = false) {
  const sync = collectSyncSettings();
  if (!validateSync(sync)) return;
  const btn = document.getElementById('btn-ftp-test');
  const status = document.getElementById('s-sync-status');
  btn.disabled = true; btn.textContent = '连接中...'; status.textContent = '';
  await api('save_settings', sync);
  const r = await api('sync_test');
  btn.disabled = false; btn.textContent = '测试连接';
  if (typeof r === 'string' && r.startsWith('WEBDAV_SSL_UNTRUSTED:')) {
    if (isRetry) {
      status.textContent = '连接失败: 证书仍不受信任';
      return;
    }
    const ok = await showConfirm(
      '服务器证书不受信任',
      '该 WebDAV 服务器使用了自签名或不受信任的证书。继续使用将跳过证书校验，存在中间人攻击风险。是否仍要继续使用？',
      '继续使用',
      '不使用'
    );
    if (!ok) {
      status.textContent = '已取消：未信任该服务器证书';
      return;
    }
    const cb = document.getElementById('s-webdav-insecure');
    if (cb) cb.checked = true;
    await api('save_settings', { webdav_allow_insecure: true });
    await testSync(true);
    return;
  }
  status.textContent = r === 'ok' ? '连接成功' : '连接失败: ' + r;
}

async function confirmManifestToggle(el, label) {
  if (!el || el.checked) {
    markSettingsDirty();
    return;
  }
  const ok = await showConfirm(
    '关闭' + label + '同步',
    '关闭后将无法云同步' + label + '。',
    '仍然关闭',
    '保持开启'
  );
  if (!ok) {
    el.checked = true;
    return;
  }
  markSettingsDirty();
}

async function resetMainWindowSize() {
  const r = await api('reset_main_window_size');
  if (r && r.ok) showToast('已恢复默认窗口大小');
  else showToast('恢复失败：' + ((r && r.error) || '未知错误'));
}

async function checkSyncStatus() {
  const status = document.getElementById('s-sync-status');
  status.textContent = '检查中...';
  const r = await api('check_sync_status');
  if (!r || !r.ok) {
    status.textContent = '检查失败: ' + ((r && r.error) || '未知错误');
    return;
  }
  if (r.synced) {
    status.textContent = '本地云端已同步（本地 ' + r.local_count + ' 个，云端 ' + r.remote_count + ' 个）';
    showToast('本地云端已同步');
    return;
  }
  let msg = '本地共 ' + r.local_count + ' 个，云端共 ' + r.remote_count + ' 个';
  if (r.local_extra > 0) msg += '，本地多余 ' + r.local_extra + ' 个';
  if (r.local_missing > 0) msg += '，本地缺少 ' + r.local_missing + ' 个';
  status.textContent = msg;
  showToast('同步状态：' + msg);
}

let _orphanFiles = [];

async function scanOrphans() {
  const status = document.getElementById('s-orphan-status');
  const del = document.getElementById('btn-orphan-delete');
  status.textContent = '扫描中...';
  const r = await api('get_remote_orphans', false);
  if (!r || !r.ok) {
    status.textContent = '扫描失败: ' + ((r && r.error) || '未知错误');
    return;
  }
  _orphanFiles = r.orphans || [];
  status.textContent = _orphanFiles.length
    ? '发现 ' + _orphanFiles.length + ' 个孤儿文件'
    : '无孤儿文件';
  del.disabled = _orphanFiles.length === 0;
}

async function deleteOrphans() {
  if (!_orphanFiles.length) return;
  const status = document.getElementById('s-orphan-status');
  const r = await api('get_remote_orphans', true);
  if (!r || !r.ok) {
    status.textContent = '删除失败: ' + ((r && r.error) || '未知错误');
    return;
  }
  status.textContent = '已删除 ' + r.removed + ' 个孤儿文件';
  _orphanFiles = [];
  document.getElementById('btn-orphan-delete').disabled = true;
}

async function showUploadWarning() {
  const sync = collectSyncSettings();
  if (!sync.sync_delete_remote) return true;
  if (sync.sync_hide_upload_warning) return true;
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;z-index:200;animation:fadeIn .15s';
    overlay.onclick = (e) => { if (e.target === overlay) { overlay.remove(); resolve(false); } };
    const box = document.createElement('div');
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.style.cssText = 'background:var(--surface);border-radius:var(--radius-lg);padding:24px 28px;width:380px;border:1px solid var(--border);box-shadow:var(--shadow-lg)';
    box.innerHTML = '<div style="margin-bottom:14px"><h2 style="font-size:15px;font-weight:600;color:var(--fg);margin-bottom:8px">上传确认</h2>'
      + '<p style="font-size:13px;color:var(--fg-secondary);line-height:1.6">上传会将本地的完整状态同步到远端，包括新增、更新和删除操作。远程文件将被覆盖，建议先下载备份。</p></div>'
      + '<label style="display:flex;align-items:center;gap:8px;cursor:pointer;font-size:12.5px;color:var(--muted);margin-bottom:16px;user-select:none">'
      + '<input id="supload-warn-hide" type="checkbox" style="width:15px;height:15px;accent-color:var(--accent);cursor:pointer">不再提醒</label>'
      + '<div style="display:flex;gap:8px;justify-content:flex-end">'
      + '<button id="supload-modal-cancel" class="btn btn-secondary">取消</button>'
      + '<button id="supload-modal-confirm" class="btn btn-primary">继续上传</button></div>';
    overlay.appendChild(box);
    rememberSettingsFocus();
    document.body.appendChild(overlay);
    document.getElementById('supload-modal-confirm').focus();
    const cleanup = () => { overlay.remove(); restoreSettingsFocus(); };
    document.getElementById('supload-modal-confirm').onclick = async () => {
      const hide = document.getElementById('supload-warn-hide').checked;
      if (hide) await api('save_settings', { sync_hide_upload_warning: true });
      cleanup(); resolve(true);
    };
    document.getElementById('supload-modal-cancel').onclick = () => { cleanup(); resolve(false); };
    overlay.onkeydown = (e) => { if (e.key === 'Escape') { e.stopPropagation(); cleanup(); resolve(false); } else trapSettingsFocus(box, e); };
  });
}

let syncPollTimer = null;
let syncBg = false;

function hideSyncProgress() {
  syncBg = true;
  document.getElementById('sync-progress-overlay').style.display = 'none';
  restoreSettingsFocus();
  if (syncPollTimer) { clearInterval(syncPollTimer); syncPollTimer = null; }
}

function hideSyncDone() {
  document.getElementById('sync-done-overlay').style.display = 'none';
  restoreSettingsFocus();
  location.reload();
}

function formatSpeed(bytesPerSec) {
  if (bytesPerSec >= 1048576) return (bytesPerSec / 1048576).toFixed(1) + ' MB/s';
  if (bytesPerSec >= 1024) return (bytesPerSec / 1024).toFixed(1) + ' KB/s';
  return bytesPerSec.toFixed(0) + ' B/s';
}

async function doSyncWithProgress(method, title, progressSetting, doneSetting, btnId, statusId) {
  const sync = collectSyncSettings();
  if (!validateSync(sync)) return;
  const warnOk = await showUploadWarning();
  if (!warnOk) return;
  await api('save_settings', sync);

  // 进度/完成弹窗开关已从设置页移除，固定保持默认开启
  const showProgress = true;
  const showDone = true;

  const btn = document.getElementById(btnId);
  const status = document.getElementById(statusId);
  btn.disabled = true;
  const origText = btn.textContent;
  btn.textContent = '同步中...';
  status.textContent = '';

  syncBg = false;

  if (showProgress) {
    rememberSettingsFocus();
    document.getElementById('sync-progress-title').textContent = title;
    document.getElementById('sync-progress-file').textContent = '准备中...';
    document.getElementById('sync-progress-bar').style.width = '0%';
    document.getElementById('sync-progress-pct').textContent = '0%';
    document.getElementById('sync-progress-speed').textContent = '';
    document.getElementById('sync-progress-overlay').style.display = 'flex';

    syncPollTimer = setInterval(async () => {
      const s = await api('get_sync_progress');
      if (!s || s.status === 'idle') return;
      document.getElementById('sync-progress-file').textContent = s.current_file || '';
      document.getElementById('sync-progress-bar').style.width = (s.progress || 0) + '%';
      document.getElementById('sync-progress-pct').textContent = (s.progress || 0) + '%';
      if (s.speed) {
        document.getElementById('sync-progress-speed').textContent = formatSpeed(s.speed);
      }
    }, 300);
  }

  const r = await api(method);
  btn.disabled = false;
  btn.textContent = origText;

  if (syncPollTimer) { clearInterval(syncPollTimer); syncPollTimer = null; }

  if (showProgress && !syncBg) {
    document.getElementById('sync-progress-overlay').style.display = 'none';
    restoreSettingsFocus();
  }

  if (r && r.ok) {
    const transferred = r.uploaded || r.downloaded || 0;
    const skipped = r.skipped || 0;
    const errors = r.errors || 0;
    // 只改分组/改名时文件数为 0，但清单确实已上传：单独说明，避免误判为失败
    const extra = [];
    if (r.manifest_updated) extra.push('清单已更新');
    if (r.collections) extra.push('分组 ' + r.collections + ' 个');
    if (r.renamed) extra.push('改名 ' + r.renamed + ' 个');
    const done = '传输 ' + transferred + ' 个文件' + (extra.length ? '，' + extra.join('，') : '');
    status.textContent = '完成: ' + done + '，跳过 ' + skipped + '，错误 ' + errors;

    if (showDone) {
      rememberSettingsFocus();
      document.getElementById('sync-done-title').textContent = title + '完成';
      document.getElementById('sync-done-detail').textContent = done;
      document.getElementById('sync-done-overlay').style.display = 'flex';
      const closeBtn = document.querySelector('#sync-done-overlay .btn');
      if (closeBtn) closeBtn.focus();
    }
  } else {
    let msg = '失败: ' + ((r && r.error) || '未知错误');
    const ff = (r && r.failed_files) || [];
    if (ff.length) {
      const errors = ff.filter(f => f.status !== 'unknown');
      const unknowns = ff.filter(f => f.status === 'unknown');
      const parts = [];
      if (errors.length) {
        const names = errors.slice(0, 5).map(f => f.filename || '?').join(', ');
        parts.push('失败 ' + errors.length + ' 个: ' + names);
      }
      if (unknowns.length) {
        parts.push(unknowns.length + ' 个删除结果不确定，将在下次同步时复核');
      }
      msg += '（' + parts.join('；') + '）';
    }
    status.textContent = msg;
  }

  // 刷新主窗口
  try { pywebview.api.refresh_memes?.(); } catch(_) {}
  try { pywebview.api.refresh_tags?.(); } catch(_) {}
  try { pywebview.api.refresh_collections?.(); } catch(_) {}
}

async function syncPush() {
  await doSyncWithProgress('sync_push', '上传中...', 's-show-up-progress', 's-show-up-done', 'btn-sync-push', 's-sync-status');
}

async function syncPull() {
  await doSyncWithProgress('sync_pull', '下载中...', 's-show-dl-progress', 's-show-dl-done', 'btn-sync-pull', 's-sync-status');
}

/* QQ Import */
let qqPollTimer = null;

function showQQOverlay() {
  rememberSettingsFocus();
  document.getElementById('qq-import-overlay').style.display = 'flex';
  document.getElementById('btn-qq-save').style.display = 'none';
  document.getElementById('qq-import-error').style.display = 'none';
  document.getElementById('qq-import-title').textContent = '正在导入...';
}

function closeQQOverlay() {
  document.getElementById('qq-import-overlay').style.display = 'none';
  restoreSettingsFocus();
  if (qqPollTimer) { clearInterval(qqPollTimer); qqPollTimer = null; }
  api('cancel_qq_import');
}

async function startQQImport() {
  showQQOverlay();
  document.getElementById('qq-status').style.display = 'none';
  document.getElementById('qq-import-error').style.display = 'none';
  document.getElementById('qq-import-title').textContent = '正在导入...';

  const r = await api('start_qq_import');
  if (!r || !r.ok) {
    document.getElementById('qq-import-title').textContent = '启动失败';
    document.getElementById('qq-import-error').style.display = '';
    document.getElementById('qq-import-error').textContent = (r && r.error) || '未知错误';
    return;
  }

  qqPollTimer = setInterval(async () => {
    const s = await api('get_qq_import_progress');
    if (!s) return;

    const pct = s.progress || 0;
    document.getElementById('qq-import-bar').style.width = pct + '%';
    document.getElementById('qq-import-pct').textContent = pct + '%';
    document.getElementById('qq-import-msg').textContent = s.message || '';

    if (s.status === 'downloading_adb') {
      document.getElementById('qq-import-title').textContent = '正在下载 ADB...';
      document.getElementById('btn-qq-help').style.display = 'none';
      if (s.dl_progress > 0) {
        document.getElementById('qq-import-pct').textContent = '下载中 ' + s.dl_progress + '%';
      }
    } else if (s.status === 'starting_adb') {
      document.getElementById('qq-import-title').textContent = '正在启动 ADB...';
      document.getElementById('btn-qq-help').style.display = 'none';
    } else if (s.status === 'waiting_device') {
      document.getElementById('qq-import-title').textContent = '等待设备连接';
      document.getElementById('btn-qq-help').style.display = '';
    } else if (s.status === 'pulling') {
      document.getElementById('btn-qq-help').style.display = 'none';
      document.getElementById('qq-import-title').textContent = '正在拉取文件...';
    } else if (s.status === 'processing') {
      document.getElementById('qq-import-title').textContent = '正在处理文件...';
      document.getElementById('btn-qq-help').style.display = 'none';
    } else if (s.status === 'done') {
      document.getElementById('btn-qq-help').style.display = 'none';
      document.getElementById('qq-import-title').textContent = '导入完成';
      document.getElementById('qq-import-msg').textContent = '共导出 ' + pct + ' 个文件';
      document.getElementById('btn-qq-save').style.display = '';
      if (qqPollTimer) { clearInterval(qqPollTimer); qqPollTimer = null; }
    } else if (s.status === 'error') {
      document.getElementById('btn-qq-help').style.display = 'none';
      if (qqPollTimer) { clearInterval(qqPollTimer); qqPollTimer = null; }
      document.getElementById('qq-import-title').textContent = '导入失败';
      document.getElementById('qq-import-error').style.display = '';
      document.getElementById('qq-import-error').textContent = s.error || '未知错误';
    }
  }, 300);
}

function openADBHelp() {
  api('open_adb_help');
}

async function saveQQZip() {
  const btn = document.getElementById('btn-qq-save');
  const errDiv = document.getElementById('qq-import-error');
  errDiv.style.display = 'none';
  btn.disabled = true;
  btn.textContent = '保存中...';
  const r = await api('save_qq_zip');
  btn.disabled = false;
  btn.textContent = '选择保存位置';
  if (r && r.ok) {
    document.getElementById('btn-qq-save').style.display = 'none';
    document.getElementById('qq-import-title').textContent = '导入完成';
    document.getElementById('qq-import-msg').textContent = 'ZIP 已保存到: ' + (r.path || '');
    document.getElementById('qq-import-pct').textContent = '';
    document.getElementById('qq-import-bar').style.display = 'none';
    document.getElementById('qq-after-save').style.display = '';
  } else {
    errDiv.style.display = '';
    errDiv.textContent = (r && r.error) || '保存失败';
  }
}

async function startImportFromZip() {
  const btn = document.getElementById('btn-qq-import-files');
  btn.disabled = true;
  btn.textContent = '导入中...';
  const r = await api('import_memes');
  btn.disabled = false;
  btn.textContent = '选择文件导入';
  if (r && r.ok) {
    closeQQOverlay();
    showToast(r.rejected ? '导入完成，跳过 ' + r.rejected + ' 个超限文件' : '导入完成');
  }
}

/* 抖音表情包下载导入 */
let dyPollTimer = null;

function openDYImportDialog() {
  rememberSettingsFocus();
  document.getElementById('dy-import-overlay').style.display = 'flex';
  document.getElementById('dy-config').style.display = 'block';
  document.getElementById('dy-progress').style.display = 'none';
  document.getElementById('dy-import-error').style.display = 'none';
  const status = document.getElementById('dy-status');
  if (status) { status.textContent = ''; status.className = ''; }
  const btn = document.getElementById('btn-dy-start');
  if (btn) btn.disabled = false;
  const firstInput = document.getElementById('s-dy-cookie');
  if (firstInput) firstInput.focus();
}

function showDYOverlay() {
  document.getElementById('dy-config').style.display = 'none';
  document.getElementById('dy-progress').style.display = 'block';
  document.getElementById('dy-import-overlay').style.display = 'flex';
  document.getElementById('dy-import-error').style.display = 'none';
  document.getElementById('dy-import-title').textContent = '正在下载...';
  document.getElementById('dy-import-msg').textContent = '准备中';
  document.getElementById('dy-import-bar').style.width = '0%';
  document.getElementById('dy-import-pct').textContent = '0%';
}

function closeDYOverlay() {
  document.getElementById('dy-import-overlay').style.display = 'none';
  restoreSettingsFocus();
  if (dyPollTimer) { clearInterval(dyPollTimer); dyPollTimer = null; }
  api('cancel_douyin_import');
}

async function startDYImport() {
  const btn = document.getElementById('btn-dy-start');
  const status = document.getElementById('dy-status');
  if (!btn || !status) return;
  btn.disabled = true; status.textContent = ''; status.className = '';

  const cookieEl = document.getElementById('s-dy-cookie');
  const cookie = cookieEl ? cookieEl.value.trim() : '';

  if (!cookie) {
    btn.disabled = false;
    status.textContent = '请先填写抖音 Cookie';
    status.className = 'error';
    return;
  }

  let r;
  try {
    r = await api('start_douyin_import', cookie);
  } catch (e) {
    btn.disabled = false;
    status.textContent = '启动失败: ' + (e.message || e);
    status.className = 'error';
    return;
  }
  if (!r || !r.ok) {
    btn.disabled = false;
    status.textContent = '启动失败';
    status.className = 'error';
    return;
  }

  showDYOverlay();

  let nullCount = 0;
  let pollInFlight = false;
  dyPollTimer = setInterval(async () => {
    if (pollInFlight) return;
    pollInFlight = true;
    try {
      const s = await api('get_douyin_import_progress');
      if (!s) {
        nullCount++;
        if (nullCount > 20) {
          if (dyPollTimer) { clearInterval(dyPollTimer); dyPollTimer = null; }
          document.getElementById('dy-import-title').textContent = '导入失败';
          document.getElementById('dy-import-error').style.display = '';
          document.getElementById('dy-import-error').textContent = '连接中断';
          btn.disabled = false;
        }
        return;
      }
      nullCount = 0;

      document.getElementById('dy-import-bar').style.width = (s.progress || 0) + '%';
      document.getElementById('dy-import-pct').textContent = (s.progress || 0) + '%';
      document.getElementById('dy-import-msg').textContent = s.message || '';

      if (s.status === 'done') {
        document.getElementById('dy-import-title').textContent = '导入完成';
        if (dyPollTimer) { clearInterval(dyPollTimer); dyPollTimer = null; }
        const el = document.getElementById('dy-status');
        el.textContent = s.message || '导入完成';
        el.className = '';
        if (cookieEl) cookieEl.value = '';
        btn.disabled = false;
      } else if (s.status === 'error') {
        document.getElementById('dy-import-title').textContent = '导入失败';
        if (dyPollTimer) { clearInterval(dyPollTimer); dyPollTimer = null; }
        let hint = s.error || '未知错误';
        if (s.error_code === 'login_failed') {
          hint += '；请从浏览器抖音网页版重新复制 Cookie 后重试';
        } else if (s.error_code === 'sign_failed') {
          hint += '；请稍后重试，或更新 Cookie 后再试';
        } else if (s.error_code === 'no_stickers') {
          hint += '；请确认抖音收藏的自定义表情包存在';
        }
        const el = document.getElementById('dy-status');
        el.textContent = '导入失败: ' + hint;
        el.className = 'error';
        document.getElementById('dy-import-error').style.display = '';
        document.getElementById('dy-import-error').textContent = hint;
        btn.disabled = false;
      } else if (s.status === 'cancelled') {
        document.getElementById('dy-import-title').textContent = '已取消';
        if (dyPollTimer) { clearInterval(dyPollTimer); dyPollTimer = null; }
        btn.disabled = false;
      }
    } catch (e) {
      if (dyPollTimer) { clearInterval(dyPollTimer); dyPollTimer = null; }
      document.getElementById('dy-import-title').textContent = '导入失败';
      document.getElementById('dy-import-error').style.display = '';
      document.getElementById('dy-import-error').textContent = e.message || '连接异常';
      btn.disabled = false;
    } finally {
      pollInFlight = false;
    }
  }, 300);
}

/* Telegram 缓存导入 */
let tgPollTimer = null;

function openTGImportDialog() {
  rememberSettingsFocus();
  document.getElementById('tg-import-overlay').style.display = 'flex';
  document.getElementById('tg-config').style.display = 'block';
  document.getElementById('tg-progress').style.display = 'none';
  document.getElementById('tg-import-error').style.display = 'none';
  const status = document.getElementById('tg-status');
  if (status) { status.textContent = ''; status.className = ''; }
  const btn = document.getElementById('btn-tg-start');
  if (btn) btn.disabled = false;
  const passcode = document.getElementById('s-tg-passcode');
  if (passcode) passcode.focus();
}

function formatDuration(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  if (m > 0) return m + '分' + (s > 0 ? s + '秒' : '');
  return s + '秒';
}

function updateTgEta(s) {
  const el = document.getElementById('tg-import-eta');
  if (!el || !s) return;
  const prog = s.progress || 0;
  const elapsed = s.elapsed_s || 0;
  const terminal = ['done', 'error', 'cancelled'].includes(s.status);
  if (prog <= 0 || elapsed <= 0 || terminal) {
    el.textContent = elapsed > 0 ? '已用 ' + formatDuration(elapsed) : '';
    return;
  }
  const remain = (100 - prog) / prog * elapsed;
  el.textContent = '已用 ' + formatDuration(elapsed) + ' · 预计剩余 ' + formatDuration(remain);
}

function showTGOverlay() {
  document.getElementById('tg-config').style.display = 'none';
  document.getElementById('tg-progress').style.display = 'block';
  document.getElementById('tg-import-overlay').style.display = 'flex';
  document.getElementById('tg-import-error').style.display = 'none';
  document.getElementById('btn-tg-retry').style.display = 'none';
  document.getElementById('tg-import-title').textContent = '正在导入...';
  document.getElementById('tg-import-msg').textContent = '准备中';
  document.getElementById('tg-import-bar').style.width = '0%';
  document.getElementById('tg-import-pct').textContent = '0%';
  const etaEl = document.getElementById('tg-import-eta');
  if (etaEl) etaEl.textContent = '';
  const closeBtn = document.getElementById('btn-tg-close');
  if (closeBtn) closeBtn.focus();
}

function closeTGOverlay() {
  document.getElementById('tg-import-overlay').style.display = 'none';
  restoreSettingsFocus();
  if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
  api('cancel_tg_import');
}

async function pickTGTdata() {
  const r = await api('pick_tg_tdata');
  if (!r || r.cancelled) return;
  const inp = document.getElementById('s-tg-tdata');
  if (r.ok && inp) {
    inp.value = r.path;
    showToast('tdata 目录已设置');
  } else {
    showToast((r && r.error) || '选择失败');
  }
}

function tgRetryPick() {
  closeTGOverlay();
  pickTGTdata();
  openTGImportDialog();
}

async function startTGImport() {
  const btn = document.getElementById('btn-tg-start');
  const status = document.getElementById('tg-status');
  if (!btn || !status) return;
  btn.disabled = true; status.textContent = ''; status.className = '';

  const tdataEl = document.getElementById('s-tg-tdata');
  const passcodeEl = document.getElementById('s-tg-passcode');
  const convertEl = document.getElementById('s-tg-convert');
  const tdata = tdataEl ? tdataEl.value : '';
  const passcode = passcodeEl ? passcodeEl.value : '';
  const convert = convertEl ? convertEl.checked !== false : true;

  let r;
  try {
    r = await api('start_tg_import', tdata || null, passcode, convert);
  } catch (e) {
    btn.disabled = false;
    status.textContent = '启动失败: ' + (e.message || e);
    status.className = 'error';
    return;
  }
  if (!r || !r.ok) {
    btn.disabled = false;
    status.textContent = '启动失败';
    status.className = 'error';
    return;
  }

  showTGOverlay();

  let nullCount = 0;
  let pollInFlight = false;
  tgPollTimer = setInterval(async () => {
    if (pollInFlight) return;
    pollInFlight = true;
    try {
      const s = await api('get_tg_import_progress');
      if (!s) {
        nullCount++;
        if (nullCount > 20) {
          if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
          document.getElementById('tg-import-title').textContent = '导入失败';
          document.getElementById('tg-import-error').style.display = '';
          document.getElementById('tg-import-error').textContent = '连接中断';
          btn.disabled = false;
        }
        return;
      }
      nullCount = 0;

      document.getElementById('tg-import-bar').style.width = (s.progress || 0) + '%';
      document.getElementById('tg-import-pct').textContent = (s.progress || 0) + '%';
      document.getElementById('tg-import-msg').textContent = s.message || '';
      updateTgEta(s);

      if (s.status === 'done') {
        document.getElementById('tg-import-title').textContent = '导入完成';
        if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
        const el = document.getElementById('tg-status');
        el.textContent = s.message || '导入完成';
        el.className = '';
        if (passcodeEl) passcodeEl.value = '';
        btn.disabled = false;
      } else if (s.status === 'error') {
        document.getElementById('tg-import-title').textContent = '导入失败';
        if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
        const el = document.getElementById('tg-status');
        let errMsg = s.error || '未知错误';
        if (s.error_code === 'no_ffmpeg') {
          errMsg += '；安装 ffmpeg 后可重试，或取消勾选「WebM 转 WebP」直接导入静态贴纸';
        }
        el.textContent = '导入失败: ' + errMsg;
        el.className = 'error';
        document.getElementById('tg-import-error').style.display = '';
        document.getElementById('tg-import-error').textContent = errMsg;
        if (['no_tdata', 'invalid_tdata', 'no_cache'].includes(s.error_code)) {
          document.getElementById('btn-tg-retry').style.display = '';
        }
        btn.disabled = false;
      } else if (s.status === 'cancelled') {
        document.getElementById('tg-import-title').textContent = '已取消';
        if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
        btn.disabled = false;
      }
    } catch (e) {
      if (tgPollTimer) { clearInterval(tgPollTimer); tgPollTimer = null; }
      document.getElementById('tg-import-title').textContent = '导入失败';
      document.getElementById('tg-import-error').style.display = '';
      document.getElementById('tg-import-error').textContent = e.message || '连接异常';
      btn.disabled = false;
    } finally {
      pollInFlight = false;
    }
  }, 300);
}

/* 微信缓存导入 */
let wechatPollTimer = null;

function isWechatAccountUsable(a) {
  return a.status === 'supported' || a.status === 'encrypted_index';
}

function wechatRootInput() {
  const el = document.getElementById('s-wechat-root');
  return (el && el.value) || null;
}

function wechatSetCloseLabel(label) {
  const el = document.getElementById('btn-wechat-close');
  if (el) el.textContent = label;
}

function openWechatImportDialog() {
  rememberSettingsFocus();
  document.getElementById('wechat-import-overlay').style.display = 'flex';
  document.getElementById('wechat-config').style.display = 'block';
  document.getElementById('wechat-progress').style.display = 'none';
  document.getElementById('wechat-import-error').style.display = 'none';
  const status = document.getElementById('wechat-status');
  if (status) { status.textContent = ''; status.className = ''; }
  const btn = document.getElementById('btn-wechat-start');
  if (btn) btn.disabled = false;
  wechatSetCloseLabel('取消导入');
  const pick = document.getElementById('btn-wechat-pick');
  if (pick) pick.focus();
}

function showWechatOverlay() {
  document.getElementById('wechat-config').style.display = 'none';
  document.getElementById('wechat-progress').style.display = 'block';
  document.getElementById('wechat-import-overlay').style.display = 'flex';
  document.getElementById('wechat-import-error').style.display = 'none';
  document.getElementById('wechat-import-title').textContent = '正在导入...';
  document.getElementById('wechat-import-msg').textContent = '准备中';
  document.getElementById('wechat-import-bar').style.width = '0%';
  document.getElementById('wechat-import-pct').textContent = '0%';
  wechatSetCloseLabel('取消导入');
  const closeBtn = document.getElementById('btn-wechat-close');
  if (closeBtn) closeBtn.focus();
}

function closeWechatOverlay() {
  document.getElementById('wechat-import-overlay').style.display = 'none';
  restoreSettingsFocus();
  const btn = document.getElementById('btn-wechat-start');
  if (btn) btn.disabled = false;
  if (wechatPollTimer) {
    clearInterval(wechatPollTimer); wechatPollTimer = null;
    api('cancel_wechat_import');
  }
}

async function pickWechatRoot() {
  const r = await api('pick_wechat_root');
  if (!r || r.cancelled) return;
  const inp = document.getElementById('s-wechat-root');
  if (r.ok && inp) {
    inp.value = r.path;
    showToast('微信目录已设置');
  } else {
    showToast((r && r.error) || '选择失败');
  }
}

function wechatRenderAccounts(r) {
  const group = document.getElementById('s-wechat-account-group');
  const sel = document.getElementById('s-wechat-account');
  const accounts = (r && r.accounts || []).filter(isWechatAccountUsable);
  if (!group || !sel) return;
  if (accounts.length > 1) {
    group.hidden = false;
    sel.innerHTML = '<option value="">请选择账号</option>';
    accounts.forEach(a => {
      const opt = document.createElement('option');
      opt.value = a.path;
      opt.textContent = a.id;
      sel.appendChild(opt);
    });
  } else {
    group.hidden = true;
    sel.innerHTML = '<option value="">自动选择（仅一个账号时）</option>';
  }
}

function wechatSelectedAccount() {
  const group = document.getElementById('s-wechat-account-group');
  const sel = document.getElementById('s-wechat-account');
  if (group && group.hidden) return null;
  return sel && sel.value ? sel.value : null;
}

const WECHAT_STATUS_TEXT = {
  account_root_missing: '目录不存在，请手动指定微信文件目录',
  default_root_missing: '未找到默认微信文件目录，请手动指定',
  no_accounts: '未检测到账号目录',
  no_database: '已找到账号目录，但未找到表情库（emoticon.db）',
  wechat_3x_unsupported: '检测到微信 3.x 旧版数据目录（WeChat Files/Msg），暂不支持。请升级微信到 4.x，升级后数据会自动迁移到 xwechat_files，再重新检测',
  unsupported_platform: '仅 Windows 和 Linux 支持',
};

async function inspectWechat() {
  const btn = document.getElementById('btn-wechat-inspect');
  const status = document.getElementById('wechat-status');
  if (!btn || !status) return;
  btn.disabled = true; status.textContent = ''; status.className = '';
  try {
    const root = wechatRootInput();
    const r = await api('inspect_wechat_environment', root);
    if (!r) { status.textContent = '检测失败'; status.className = 'error'; return; }
    if (r.status === 'supported' || r.status === 'encrypted_index') {
      const accounts = (r.accounts || []).filter(isWechatAccountUsable);
      status.textContent = '已检测到 ' + r.account_directory_count + ' 个账号，其中 ' + accounts.length + ' 个可用';
      status.className = '';
    } else {
      let msg = WECHAT_STATUS_TEXT[r.status] || WECHAT_STATUS_TEXT[r.reason] || r.reason || r.status || '未检测到';
      if (r.status === 'no_database') {
        const withFiles = (r.accounts || []).find(a => (a.db_files || []).length);
        if (withFiles) {
          msg += '，该目录下实际存在的数据库：' + withFiles.db_files.join('、');
        }
      }
      status.textContent = msg;
      status.className = 'error';
    }
    wechatRenderAccounts(r);
  } catch (e) {
    status.textContent = '检测失败: ' + (e.message || e);
    status.className = 'error';
  } finally {
    btn.disabled = false;
  }
}

async function startWechatImport() {
  const btn = document.getElementById('btn-wechat-start');
  const status = document.getElementById('wechat-status');
  if (!btn || !status) return;
  btn.disabled = true; status.textContent = ''; status.className = '';
  const root = wechatRootInput();
  const account = wechatSelectedAccount();
  const accountGroup = document.getElementById('s-wechat-account-group');
  if (accountGroup && !accountGroup.hidden && !account) {
    btn.disabled = false;
    status.textContent = '检测到多个账号，请选择账号';
    status.className = 'error';
    return;
  }
  let r;
  try {
    r = await api('start_wechat_import', root, true, account);
  } catch (e) {
    btn.disabled = false;
    status.textContent = '启动失败: ' + (e.message || e);
    status.className = 'error';
    return;
  }
  if (!r || !r.ok) {
    btn.disabled = false;
    status.textContent = '启动失败: ' + (r && r.error ? r.error : '未知错误');
    status.className = 'error';
    return;
  }
  showWechatOverlay();
  let nullCount = 0;
  let pollInFlight = false;
  wechatPollTimer = setInterval(async () => {
    if (pollInFlight) return;
    pollInFlight = true;
    try {
      const s = await api('get_wechat_import_progress');
      if (!s) {
        nullCount++;
        if (nullCount > 20) {
          if (wechatPollTimer) { clearInterval(wechatPollTimer); wechatPollTimer = null; }
          document.getElementById('wechat-import-title').textContent = '导入失败';
          document.getElementById('wechat-import-error').style.display = '';
          document.getElementById('wechat-import-error').textContent = '连接中断';
          status.textContent = '导入失败: 连接中断';
          status.className = 'error';
          wechatSetCloseLabel('关闭');
          btn.disabled = false;
        }
        return;
      }
      nullCount = 0;
      document.getElementById('wechat-import-bar').style.width = (s.progress || 0) + '%';
      document.getElementById('wechat-import-pct').textContent = (s.progress || 0) + '%';
      document.getElementById('wechat-import-msg').textContent = s.message || '';
      if (s.status === 'done') {
        document.getElementById('wechat-import-title').textContent = '导入完成';
        if (wechatPollTimer) { clearInterval(wechatPollTimer); wechatPollTimer = null; }
        const el = document.getElementById('wechat-status');
        el.textContent = s.message || '导入完成';
        el.className = '';
        wechatSetCloseLabel('关闭');
        btn.disabled = false;
      } else if (s.status === 'error') {
        document.getElementById('wechat-import-title').textContent = '导入失败';
        if (wechatPollTimer) { clearInterval(wechatPollTimer); wechatPollTimer = null; }
        const el = document.getElementById('wechat-status');
        const errCode = s.error_code ? ' [' + s.error_code + ']' : '';
        let errMsg = s.error || '未知错误';
        if (s.error_code === 'no_binary') {
          errMsg += '；请检查安装包完整性或重新安装应用';
        } else if (s.error_code === 'no_key') {
          errMsg += '；请确认微信已登录且为支持的版本';
        } else if (s.error_code === 'process_open_failed') {
          errMsg += '；读取微信进程内存权限不足，Linux 下需临时调整 kernel.yama.ptrace_scope（会放宽同用户进程的隔离）：先用 sysctl kernel.yama.ptrace_scope 记录原值，再执行 sudo sysctl kernel.yama.ptrace_scope=0，导入完成后用 sudo sysctl kernel.yama.ptrace_scope=<原值> 恢复';
        }
        el.textContent = '导入失败: ' + errMsg + errCode;
        el.className = 'error';
        document.getElementById('wechat-import-error').style.display = '';
        document.getElementById('wechat-import-error').textContent = errMsg + errCode;
        wechatSetCloseLabel('关闭');
        btn.disabled = false;
      } else if (s.status === 'cancelled') {
        document.getElementById('wechat-import-title').textContent = '已取消';
        if (wechatPollTimer) { clearInterval(wechatPollTimer); wechatPollTimer = null; }
        wechatSetCloseLabel('关闭');
        btn.disabled = false;
      }
    } catch (e) {
      if (wechatPollTimer) { clearInterval(wechatPollTimer); wechatPollTimer = null; }
      document.getElementById('wechat-import-title').textContent = '导入失败';
      document.getElementById('wechat-import-error').style.display = '';
      document.getElementById('wechat-import-error').textContent = e.message || '连接异常';
      wechatSetCloseLabel('关闭');
      btn.disabled = false;
    } finally {
      pollInFlight = false;
    }
  }, 300);
}

/* QQNT 提取向导 */
let qqntPollTimer = null;
let qqnt = { step: 1, env: null, accounts: [], qq: '', base: '', output_dir: '' };

function qqntGo(step) {
  qqnt.step = step;
  for (let i = 1; i <= 4; i++) {
    document.getElementById('qqnt-step-' + i).style.display = (i === step) ? '' : 'none';
  }
  document.getElementById('qqnt-prev').style.display = (step === 2) ? '' : 'none';
  const nextBtn = document.getElementById('qqnt-next');
  if (step === 1) { nextBtn.style.display = ''; nextBtn.textContent = '下一步'; }
  else if (step === 2) { nextBtn.style.display = ''; nextBtn.textContent = '开始提取'; }
  else nextBtn.style.display = 'none';
}

function qqntShow() {
  rememberSettingsFocus();
  document.getElementById('qqnt-overlay').style.display = 'flex';
  document.getElementById('qqnt-error').style.display = 'none';
}

function qqntClose() {
  document.getElementById('qqnt-overlay').style.display = 'none';
  restoreSettingsFocus();
  if (qqntPollTimer) { clearInterval(qqntPollTimer); qqntPollTimer = null; }
  api('qqnt_cancel');
}

function qqntPrev() {
  if (qqnt.step === 2) qqntGo(1);
}

async function qqntNext() {
  if (qqnt.step === 1) {
    if (!qqnt.qq) { showToast('请先选择一个账号'); return; }
    qqnt.base = ''; qqnt.output_dir = '';
    document.getElementById('qqnt-out-base').value = '';
    document.getElementById('qqnt-out-dir').value = '';
    qqntGo(2);
  } else if (qqnt.step === 2) {
    if (!qqnt.output_dir) { showToast('请先选择保存文件夹'); return; }
    qqntStartExtract();
  }
}

async function startQQNTWizard() {
  qqntShow();
  qqntGo(1);
  const st = await api('qqnt_check_env');
  qqntRenderEnv(st);
}

function qqntRenderEnv(st) {
  qqnt.env = st;
  qqnt.accounts = (st && st.accounts) ? st.accounts : [];
  qqnt.qq = '';
  const msg = document.getElementById('qqnt-env-msg');
  const accBox = document.getElementById('qqnt-accounts');
  const actions = document.getElementById('qqnt-env-actions');
  const actionsMsg = document.getElementById('qqnt-env-actions-msg');
  accBox.innerHTML = '';
  actions.style.display = 'block';
  document.getElementById('qqnt-next').disabled = true;

  if (!st || !st.ok) {
    msg.textContent = '未能定位 QQ 用户数据';
    const err = st && st.error;
    if (err === 'config') actionsMsg.textContent = '未找到配置文件或无法读取，请手动选择：';
    else if (err === 'path_missing') actionsMsg.textContent = '用户数据目录不存在（可能已迁移或更换路径），请手动选择：';
    else actionsMsg.textContent = '无法检测 QQ 环境，请手动选择：';
    return;
  }
  if (qqnt.accounts.length === 0) {
    msg.textContent = '未找到已加载表情的账号';
    actionsMsg.textContent = '若你知道用户数据目录（含 QQ 号子目录的 UserDataSavePath 根目录），可手动选择：';
    accBox.innerHTML = '<div style="font-size:12px;color:var(--muted);line-height:1.6">请先在电脑版 QQ 中打开「收藏表情」，将表情全部加载（滑到底），再返回此处重试。</div>';
    return;
  }
  msg.textContent = '请选择要提取的账号：';
  actionsMsg.textContent = '若当前 Windows 用户不在列表中，请手动选择其用户数据目录（含 QQ 号子目录的根目录）：';
  document.getElementById('qqnt-next').disabled = false;
  qqnt.accounts.forEach((a, idx) => {
    const label = document.createElement('label');
    label.style.cssText = 'display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid var(--border);border-radius:var(--radius-sm);margin-bottom:6px;cursor:pointer;background:var(--card)';
    const name = a.nickname ? a.nickname + '（' + a.qq + '）' : a.qq;
    label.innerHTML = '<input type="radio" name="qqnt-account" style="width:15px;height:15px;accent-color:var(--accent)">'
      + '<span style="font-size:13px;color:var(--fg)">' + esc(name) + '</span>'
      + '<span style="margin-left:auto;font-size:11px;color:var(--muted)">' + a.count + ' 个</span>';
    const radio = label.querySelector('input');
    radio.checked = (idx === 0);
    radio.onchange = () => { qqnt.qq = a.qq; };
    accBox.appendChild(label);
  });
  qqnt.qq = qqnt.accounts[0].qq;
}

async function qqntPickIni() {
  const r = await api('qqnt_pick_ini');
  if (r && !r.cancelled) qqntRenderEnv(r);
}

async function qqntPickUserdata() {
  const r = await api('qqnt_pick_userdata');
  if (r && !r.cancelled) qqntRenderEnv(r);
}

async function qqntPickBase() {
  const r = await api('qqnt_pick_base');
  if (!r || !r.ok) { showToast('选择失败'); return; }
  qqnt.base = r.base;
  document.getElementById('qqnt-out-base').value = r.base;
  await qqntRecomputeDir();
}

async function qqntRecomputeDir() {
  if (!qqnt.base || !qqnt.qq) return;
  const r = await api('qqnt_default_dir', qqnt.base, qqnt.qq);
  if (r && r.ok) {
    qqnt.output_dir = r.dir;
    document.getElementById('qqnt-out-dir').value = r.dir;
  }
}

async function qqntStartExtract() {
  const imageOnly = document.getElementById('qqnt-image-only').checked;
  const overwrite = document.getElementById('qqnt-overwrite').checked;
  document.getElementById('qqnt-progress-bar').style.width = '0%';
  document.getElementById('qqnt-progress-pct').textContent = '0%';
  document.getElementById('qqnt-progress-title').textContent = '正在提取...';
  document.getElementById('qqnt-progress-msg').textContent = '准备中';
  document.getElementById('qqnt-progress-log').textContent = '';
  document.getElementById('qqnt-error').style.display = 'none';
  qqntGo(3);
  const r = await api('qqnt_start', qqnt.qq, qqnt.output_dir, imageOnly, overwrite);
  if (!r || !r.ok) {
    document.getElementById('qqnt-error').style.display = '';
    document.getElementById('qqnt-error').textContent = '启动失败';
    return;
  }
  qqntPollTimer = setInterval(async () => {
    const s = await api('qqnt_get_progress');
    if (!s) return;
    document.getElementById('qqnt-progress-bar').style.width = (s.progress || 0) + '%';
    document.getElementById('qqnt-progress-pct').textContent = (s.progress || 0) + '%';
    document.getElementById('qqnt-progress-msg').textContent = s.message || '';
    if (s.log) {
      const logEl = document.getElementById('qqnt-progress-log');
      logEl.textContent = s.log.join('\n');
      logEl.scrollTop = logEl.scrollHeight;
    }
    if (s.status === 'done') {
      if (qqntPollTimer) { clearInterval(qqntPollTimer); qqntPollTimer = null; }
      qqntRenderDone(s.result);
    } else if (s.status === 'cancelled') {
      if (qqntPollTimer) { clearInterval(qqntPollTimer); qqntPollTimer = null; }
      qqntRenderDone(s.result, true);
    } else if (s.status === 'error') {
      if (qqntPollTimer) { clearInterval(qqntPollTimer); qqntPollTimer = null; }
      document.getElementById('qqnt-progress-title').textContent = '提取失败';
      document.getElementById('qqnt-error').style.display = '';
      document.getElementById('qqnt-error').textContent = s.error || '未知错误';
    }
  }, 300);
}

function qqntRenderDone(res, cancelled) {
  qqntGo(4);
  document.getElementById('qqnt-done-title').textContent = cancelled ? '已取消' : '提取完成';
  const detail = document.getElementById('qqnt-done-detail');
  if (!res) { detail.textContent = '已取消或无结果'; return; }
  let txt = '成功复制 ' + res.copied + ' / ' + res.total + ' 个';
  if (res.failed > 0) txt += '，失败 ' + res.failed + ' 个';
  if (res.skipped > 0) txt += '，跳过 ' + res.skipped + ' 个';
  if (res.renamed > 0) txt += '，修正扩展名 ' + res.renamed + ' 个';
  if (res.unrecognized > 0) txt += '，未识别 ' + res.unrecognized + ' 个';
  detail.innerHTML = txt + '<br>' + esc(res.output_dir || '');
}

async function qqntOpenDir() {
  await api('qqnt_open_dir', qqnt.output_dir);
}

/* 统一提取向导：公共流程与输出选项；来源特有控件通过扩展点挂载 */
const EXTRACTION_OVERLAY_ID = 'extraction-overlay';
const EXTRACTION_QQ_SOURCE = 'qqnt.favorites';
const EXTRACTION_SOURCE_RENDERERS = {};
const EXTRACTION_SOURCE_READERS = {};
const extraction = {
  session: 0,
  resumeSeq: 0,
  pollToken: 0,
  timer: null,
  pollMisses: 0,
  envSeq: 0,
  envLoading: false,
  sources: [],
  sourcesLoaded: false,
  currentSource: null,
  sourceId: '',
  account: '',
  startPending: false,
  cancelPending: false,
  pickPending: false,
  outputDir: '',
  activeJobId: '',
  loadRetries: 0,
  openRetries: 0,
};

// 来源特有选项从这里注册；可选 reader 把自定义控件转成来源参数。
function registerExtractionSourceOptions(id, renderer, reader) {
  if (typeof id !== 'string' || !id || typeof renderer !== 'function') return false;
  EXTRACTION_SOURCE_RENDERERS[id] = renderer;
  if (typeof reader === 'function') EXTRACTION_SOURCE_READERS[id] = reader;
  else delete EXTRACTION_SOURCE_READERS[id];
  return true;
}
window.ohmmRegisterExtractionSourceOptions = registerExtractionSourceOptions;

function extractionIsOpen() {
  const ov = document.getElementById(EXTRACTION_OVERLAY_ID);
  return !!(ov && ov.style.display !== 'none');
}

function extractionShowSetupView() {
  const setup = document.getElementById('extraction-setup');
  const progress = document.getElementById('extraction-progress-view');
  if (setup) setup.style.display = '';
  if (progress) progress.style.display = 'none';
}

function extractionShowProgressView() {
  const setup = document.getElementById('extraction-setup');
  const progress = document.getElementById('extraction-progress-view');
  if (setup) setup.style.display = 'none';
  if (progress) progress.style.display = '';
}

function extractionHideSetupError() {
  const el = document.getElementById('extraction-setup-error');
  if (!el) return;
  el.style.display = 'none';
  el.textContent = '';
}

function extractionShowSetupError(text) {
  const el = document.getElementById('extraction-setup-error');
  if (!el) return;
  el.textContent = String(text || '操作失败');
  el.style.display = '';
}

function extractionSetSourceStatus(text) {
  const el = document.getElementById('extraction-source-status');
  if (el) el.textContent = text || '';
}

function extractionClearSourceAreas() {
  extraction.envSeq++;
  extraction.envLoading = false;
  extraction.account = '';
  const opts = document.getElementById('extraction-source-options');
  const ext = document.getElementById('extraction-source-extension');
  if (opts) opts.textContent = '';
  if (ext) ext.textContent = '';
}

function extractionRenderSources(emptyText) {
  const sel = document.getElementById('extraction-source');
  if (!sel) return;
  sel.textContent = '';
  if (emptyText) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = emptyText;
    sel.appendChild(opt);
    sel.disabled = true;
    return;
  }
  extraction.sources.forEach(s => {
    const opt = document.createElement('option');
    opt.value = s.id;
    opt.textContent = s.name;
    sel.appendChild(opt);
  });
  sel.disabled = false;
}

function extractionUpdateStartButton() {
  const btn = document.getElementById('extraction-start');
  if (!btn) return;
  let ready = !!(extraction.sourcesLoaded && extraction.currentSource && !extraction.startPending);
  if (ready && extraction.sourceId === EXTRACTION_QQ_SOURCE) {
    ready = !extraction.envLoading && !!extraction.account;
  }
  btn.disabled = !ready;
  btn.textContent = extraction.startPending ? '正在启动…' : '开始提取';
  const cancelSetup = document.getElementById('extraction-cancel-setup');
  if (cancelSetup) cancelSetup.disabled = !!extraction.startPending;
}

async function extractionLoadSources(token) {
  if (token !== extraction.session) return;
  let list = null;
  try { list = await api('list_extractors'); } catch (e) { list = null; }
  if (token !== extraction.session) return;
  if (!Array.isArray(list)) {
    if (extraction.loadRetries < 15) {
      extraction.loadRetries++;
      extractionSetSourceStatus('正在连接提取服务…');
      setTimeout(() => extractionLoadSources(token), 200);
    } else {
      extraction.loadRetries = 0;
      extraction.sources = [];
      extraction.sourcesLoaded = true;
      extraction.currentSource = null;
      extraction.sourceId = '';
      extractionRenderSources('加载失败');
      extractionSetSourceStatus('未能读取提取来源，请关闭后重试。');
      extractionUpdateStartButton();
    }
    return;
  }
  extraction.loadRetries = 0;
  extraction.sources = list.filter(s => s && typeof s.id === 'string' && s.id && typeof s.name === 'string' && s.name);
  extraction.sourcesLoaded = true;
  if (!extraction.sources.length) {
    extraction.currentSource = null;
    extraction.sourceId = '';
    extractionRenderSources('暂无可用来源');
    extractionSetSourceStatus('没有可用的提取来源。');
    extractionClearSourceAreas();
    extractionUpdateStartButton();
    return;
  }
  extractionRenderSources('');
  const sel = document.getElementById('extraction-source');
  const keep = extraction.sources.some(s => s.id === extraction.sourceId) ? extraction.sourceId : extraction.sources[0].id;
  sel.value = keep;
  extractionSourceChanged();
}

function extractionRenderJsonOptions(optionsEl, src) {
  if (!optionsEl) return;
  const defaults = src.options;
  const isPlugin = src.id.indexOf('plugin:') === 0;
  const validDefaults = defaults && typeof defaults === 'object' && !Array.isArray(defaults);
  if (!isPlugin && (!validDefaults || !Object.keys(defaults).length)) return;
  let text;
  try { text = JSON.stringify(validDefaults ? defaults : {}, null, 2); } catch (e) { text = '{}'; }
  const wrap = document.createElement('div');
  wrap.className = 'extraction-field';
  const label = document.createElement('label');
  label.htmlFor = 'extraction-source-json';
  label.textContent = '来源参数（JSON）';
  const ta = document.createElement('textarea');
  ta.id = 'extraction-source-json';
  ta.className = 'extraction-json';
  ta.spellcheck = false;
  ta.setAttribute('autocomplete', 'off');
  ta.rows = Math.min(8, Math.max(3, text.split('\n').length));
  ta.value = text;
  ta.setAttribute('aria-describedby', 'extraction-json-hint');
  const hint = document.createElement('div');
  hint.id = 'extraction-json-hint';
  hint.className = 'extraction-hint';
  hint.textContent = '已填入默认参数，可按需修改；必须为 JSON 对象。';
  wrap.appendChild(label);
  wrap.appendChild(ta);
  wrap.appendChild(hint);
  optionsEl.appendChild(wrap);
}

function extractionSourceChanged() {
  const sel = document.getElementById('extraction-source');
  if (!sel) return;
  extractionClearSourceAreas();
  extraction.sourceId = sel.value;
  extraction.currentSource = extraction.sources.find(s => s.id === extraction.sourceId) || null;
  extractionHideSetupError();
  if (!extraction.currentSource) {
    extractionSetSourceStatus('');
    extractionUpdateStartButton();
    return;
  }
  const src = extraction.currentSource;
  const optionsEl = document.getElementById('extraction-source-options');
  const extensionEl = document.getElementById('extraction-source-extension');
  const renderer = EXTRACTION_SOURCE_RENDERERS[src.id];
  extractionSetSourceStatus('');
  if (renderer) {
    renderer({ source: src, optionsEl, extensionEl, helpers: { refreshStart: extractionUpdateStartButton } });
    return;
  }
  extractionRenderJsonOptions(optionsEl, src);
  extractionUpdateStartButton();
}

function extractionSetQqButtonsDisabled(disabled) {
  document.querySelectorAll('#extraction-source-extension [data-qq-pick]').forEach(b => { b.disabled = !!disabled; });
}

function extractionRenderQqntOptions(ctx) {
  ctx.optionsEl.textContent = '';
  ctx.extensionEl.textContent = '';
  const status = document.createElement('div');
  status.id = 'extraction-qq-status';
  status.className = 'extraction-hint';
  status.setAttribute('role', 'status');
  status.textContent = '正在检查 QQ 环境…';
  const list = document.createElement('div');
  list.id = 'extraction-qq-accounts';
  list.className = 'extraction-accounts';
  ctx.optionsEl.appendChild(status);
  ctx.optionsEl.appendChild(list);
  const loc = document.createElement('div');
  loc.className = 'extraction-location';
  const tip = document.createElement('div');
  tip.className = 'extraction-hint';
  tip.textContent = 'QQ 位置不对？可沿用旧入口选择自定义位置：';
  loc.appendChild(tip);
  [['ini', '选择配置文件…'], ['userdata', '选择用户数据目录…'], ['retry', '重新检测']].forEach(([kind, text]) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-secondary btn-sm';
    btn.dataset.qqPick = kind;
    btn.textContent = text;
    btn.addEventListener('click', () => extractionPickQqLocation(kind));
    loc.appendChild(btn);
  });
  ctx.extensionEl.appendChild(loc);
  extractionUpdateStartButton();
  extractionLoadQqntAccounts();
}

async function extractionLoadQqntAccounts() {
  const seq = ++extraction.envSeq;
  extraction.envLoading = true;
  extraction.account = '';
  extractionSetQqButtonsDisabled(true);
  const msg = document.getElementById('extraction-qq-status');
  if (msg) msg.textContent = '正在检查 QQ 环境…';
  extractionUpdateStartButton();
  let st = null;
  try { st = await api('extraction_qq_accounts'); } catch (e) { st = null; }
  if (seq !== extraction.envSeq) return;
  extraction.envLoading = false;
  extractionRenderQqntEnv(st);
  extractionSetQqButtonsDisabled(false);
  extractionUpdateStartButton();
}

function extractionRenderQqntEnv(st) {
  const msg = document.getElementById('extraction-qq-status');
  const box = document.getElementById('extraction-qq-accounts');
  if (!msg || !box) return;
  box.textContent = '';
  extraction.account = '';
  const accounts = st && st.ok && Array.isArray(st.accounts) ? st.accounts : [];
  if (!st) {
    msg.textContent = '未能读取 QQ 环境，请稍后重新检测或选择自定义位置。';
  } else if (!st.ok) {
    msg.textContent = '未能定位 QQ 用户数据，请选择自定义位置或重新检测。';
  } else if (!accounts.length) {
    msg.textContent = '未找到含收藏表情的 QQ 账号。请先在电脑版 QQ 打开并加载「收藏表情」，再重新检测。';
  } else {
    msg.textContent = '选择要提取的账号（' + accounts.length + ' 个）：';
    accounts.forEach(a => {
      if (!a || a.qq === undefined || a.qq === null) return;
      const qq = String(a.qq);
      if (!qq) return;
      const label = document.createElement('label');
      label.className = 'extraction-account';
      const radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'extraction-qq-account';
      radio.value = qq;
      radio.checked = !extraction.account;
      if (radio.checked) extraction.account = qq;
      radio.addEventListener('change', () => {
        if (!radio.checked) return;
        extraction.account = qq;
        extractionHideSetupError();
        extractionUpdateStartButton();
      });
      const name = document.createElement('span');
      name.className = 'extraction-account-name';
      const nick = a.nickname ? String(a.nickname) : '';
      name.textContent = nick ? nick + '（' + qq + '）' : qq;
      const count = document.createElement('span');
      count.className = 'extraction-account-count';
      const n = Number(a.count);
      count.textContent = (Number.isFinite(n) && n > 0 ? Math.floor(n) : 0) + ' 个';
      label.appendChild(radio);
      label.appendChild(name);
      label.appendChild(count);
      box.appendChild(label);
    });
    if (!extraction.account) msg.textContent = '没有可选择的账号，请选择自定义位置或重新检测。';
  }
  extractionUpdateStartButton();
}

async function extractionPickQqLocation(kind) {
  if (extraction.envLoading) return;
  if (kind === 'retry') {
    extractionLoadQqntAccounts();
    return;
  }
  const method = kind === 'ini' ? 'qqnt_pick_ini' : 'qqnt_pick_userdata';
  extraction.envLoading = true;
  extractionSetQqButtonsDisabled(true);
  const msg = document.getElementById('extraction-qq-status');
  if (msg) msg.textContent = kind === 'ini' ? '请选择 QQ 配置文件…' : '请选择 QQ 用户数据目录…';
  extractionUpdateStartButton();
  let r = null;
  try { r = await api(method); } catch (e) { r = null; }
  if (!extraction.currentSource || extraction.sourceId !== EXTRACTION_QQ_SOURCE) return;
  extractionLoadQqntAccounts();
}

function extractionReadSourceOptions(src) {
  const reader = EXTRACTION_SOURCE_READERS[src.id];
  if (reader) {
    try { return reader(src); } catch (e) { return { error: (e && e.message) || String(e) }; }
  }
  if (src.id === EXTRACTION_QQ_SOURCE) {
    if (!extraction.account) return { error: '请先选择要提取的 QQ 账号。' };
    return { value: { account: extraction.account, userdata_path: '' } };
  }
  const ta = document.getElementById('extraction-source-json');
  if (!ta) return { value: {} };
  let value;
  try { value = JSON.parse(ta.value); } catch (e) { return { error: '来源参数不是有效的 JSON，请检查后重试。' }; }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return { error: '来源参数必须是一个 JSON 对象。' };
  return { value };
}

function extractionModeChanged() {
  const sel = document.getElementById('extraction-mode');
  const mode = sel ? sel.value : 'import';
  const fields = document.getElementById('extraction-export-fields');
  const metaRow = document.getElementById('extraction-include-meta-row');
  if (fields) fields.style.display = mode === 'import' ? 'none' : '';
  if (metaRow) metaRow.style.display = mode !== 'import' ? '' : 'none';
  extractionHideSetupError();
}

async function extractionPickOutputDir() {
  if (extraction.pickPending) return;
  const btn = document.getElementById('extraction-pick-dir');
  extraction.pickPending = true;
  if (btn) btn.disabled = true;
  let r = null;
  try { r = await api('qqnt_pick_base'); } catch (e) { r = null; }
  extraction.pickPending = false;
  if (btn && btn.isConnected) btn.disabled = false;
  if (r && r.ok && typeof r.base === 'string' && r.base) {
    extraction.outputDir = r.base;
    const input = document.getElementById('extraction-output-dir');
    if (input) input.value = r.base;
    extractionHideSetupError();
  } else if (!r) {
    showToast('无法打开目录选择窗口');
  } else if (!r.ok && !r.cancelled) {
    showToast(r.error || '选择目录失败');
  }
}

async function startExtractionFromWizard() {
  if (extraction.startPending) return;
  const src = extraction.currentSource;
  if (!src) return;
  extractionHideSetupError();
  const sourceOptions = extractionReadSourceOptions(src);
  if (sourceOptions.error) {
    extractionShowSetupError(sourceOptions.error);
    return;
  }
  const mode = document.getElementById('extraction-mode').value;
  if (mode !== 'import' && !extraction.outputDir) {
    extractionShowSetupError('请先选择导出目录。');
    return;
  }
  const outputOptions = {
    mode: mode === 'export' || mode === 'both' ? mode : 'import',
    output_dir: extraction.outputDir,
    output_format: document.getElementById('extraction-format').value === 'zip' ? 'zip' : 'folder',
    preserve_names: document.getElementById('extraction-preserve-names').checked,
    group_by_pack: document.getElementById('extraction-group-by-pack').checked,
    skip_duplicates: true,
    include_metadata: mode !== 'import' && document.getElementById('extraction-include-metadata').checked,
  };
  const session = extraction.session;
  extraction.resumeSeq++;
  extraction.startPending = true;
  extraction.cancelPending = false;
  extractionUpdateStartButton();
  let r = null;
  try { r = await api('start_extraction', src.id, sourceOptions.value, outputOptions); } catch (e) { r = null; }
  extraction.startPending = false;
  extractionUpdateStartButton();
  if (session !== extraction.session) {
    if (extractionIsOpen()) extractionResumeJob(extraction.session);
    return;
  }
  if (!r || !r.ok) {
    extractionShowSetupError((r && r.error) || '启动失败：未收到有效响应。');
    return;
  }
  const jobId = r.job_id ? String(r.job_id) : '';
  extraction.activeJobId = jobId;
  extraction.pollMisses = 0;
  extractionShowProgressView();
  extractionRenderSnapshot({
    status: 'running', job_id: jobId, total: 0, processed: 0, exported: 0, imported: 0,
    duplicates: 0, failed: 0, rejected: 0, errors: [], message: '准备中',
  });
  extractionStartPolling();
  const dlg = document.getElementById('extraction-dialog');
  if (dlg) dlg.focus();
}

function extractionStopPolling() {
  extraction.pollToken++;
  if (extraction.timer) {
    clearTimeout(extraction.timer);
    extraction.timer = null;
  }
}

function extractionStartPolling() {
  extractionStopPolling();
  extraction.pollMisses = 0;
  const token = extraction.pollToken;
  extractionPoll(token);
}

async function extractionPoll(token) {
  if (token !== extraction.pollToken || !extractionIsOpen()) return;
  let snap = null;
  try { snap = await api('get_extraction_progress', extraction.activeJobId); } catch (e) { snap = null; }
  if (token !== extraction.pollToken || !extractionIsOpen()) return;
  if (!snap || typeof snap !== 'object') {
    extraction.pollMisses++;
    if (extraction.pollMisses >= 2) {
      const m = document.getElementById('extraction-progress-msg');
      if (m) m.textContent = '暂时无法获取进度，正在重试…';
    }
    extraction.timer = setTimeout(() => { extraction.timer = null; extractionPoll(token); }, 800);
    return;
  }
  extraction.pollMisses = 0;
  if (!extraction.activeJobId && snap.job_id) extraction.activeJobId = String(snap.job_id);
  extractionRenderSnapshot(snap);
  if (snap.status === 'running') {
    extraction.timer = setTimeout(() => { extraction.timer = null; extractionPoll(token); }, 400);
  }
}

function extractionRenderSnapshot(snapshot) {
  const s = snapshot && typeof snapshot === 'object' ? snapshot : {};
  const rawStatus = s.status;
  const status = ['running', 'completed', 'cancelled', 'error'].includes(rawStatus) ? rawStatus : 'error';
  const running = status === 'running';
  const title = document.getElementById('extraction-progress-title');
  const msg = document.getElementById('extraction-progress-msg');
  if (title) {
    title.textContent = status === 'running' ? '正在提取…' : status === 'completed' ? '提取完成' : status === 'cancelled' ? '已取消' : '提取失败';
  }
  const num = v => Number.isFinite(Number(v)) && Number(v) > 0 ? Math.floor(Number(v)) : 0;
  const warns = Array.isArray(s.warnings) ? s.warnings : [];
  let message = typeof s.message === 'string' ? s.message : '';
  if (status === 'running' && !message) message = '正在处理…';
  if (!running) {
    if (status === 'completed' && (num(s.failed) || warns.length)) {
      message = `已完成，但有 ${num(s.failed)} 项失败、${warns.length} 条警告（详情见下方）。`;
    } else if (!message) {
      message = status === 'completed' ? '已完成。' : status === 'cancelled' ? '任务已取消，已写出的内容不会回滚。' : '任务未能完成，请查看错误信息。';
    }
  }
  if (msg) msg.textContent = message;
  const total = num(s.total);
  const processed = num(s.processed);
  const pct = total > 0 ? Math.max(0, Math.min(100, Math.round(processed / total * 100))) : (status === 'completed' ? 100 : 0);
  const bar = document.getElementById('extraction-progress-bar');
  if (bar) bar.style.width = pct + '%';
  const track = document.getElementById('extraction-progress-track');
  if (track) track.setAttribute('aria-valuenow', String(pct));
  const pctEl = document.getElementById('extraction-progress-pct');
  if (pctEl) pctEl.textContent = pct + '%';
  const hint = document.getElementById('extraction-progress-hint');
  if (hint) hint.textContent = running ? '关闭后任务会在后台继续，可从本入口再次查看进度。' : '取消不会撤销已经写出的内容。';
  ['total', 'processed', 'exported', 'imported', 'duplicates', 'failed', 'rejected'].forEach(key => {
    const el = document.getElementById('extraction-' + key);
    if (el) el.textContent = String(num(s[key]));
  });

  const errs = (Array.isArray(s.errors) ? s.errors : (s.errors ? [s.errors] : [])).concat(warns.map(w => '警告：' + w));
  const errWrap = document.getElementById('extraction-errors-wrap');
  const errBox = document.getElementById('extraction-errors');
  const errCount = document.getElementById('extraction-error-count');
  if (errWrap && errBox) {
    errBox.textContent = '';
    if (errs.length) {
      const max = 50;
      errs.slice(0, max).forEach(item => {
        const line = document.createElement('div');
        line.className = 'extraction-error-line';
        line.textContent = typeof item === 'string' ? item : String(item);
        errBox.appendChild(line);
      });
      if (errs.length > max) {
        const more = document.createElement('div');
        more.className = 'extraction-error-line';
        more.textContent = '…还有 ' + (errs.length - max) + ' 条错误未显示';
        errBox.appendChild(more);
      }
      errWrap.style.display = '';
      if (errCount) errCount.textContent = '（' + errs.length + ' 条）';
    } else {
      errWrap.style.display = 'none';
      if (errCount) errCount.textContent = '';
    }
  }

  if (!running) extraction.cancelPending = false;
  const cancelBtn = document.getElementById('extraction-cancel-job');
  const newBtn = document.getElementById('extraction-new-btn');
  const closeBtn = document.getElementById('extraction-progress-close');
  if (cancelBtn) {
    cancelBtn.style.display = running && extraction.activeJobId ? '' : 'none';
    cancelBtn.disabled = !!extraction.cancelPending;
    cancelBtn.textContent = extraction.cancelPending ? '正在取消…' : '取消任务';
  }
  if (newBtn) newBtn.style.display = running ? 'none' : '';
  if (closeBtn) closeBtn.textContent = running ? '后台运行' : '关闭';
}

async function cancelActiveExtraction() {
  if (extraction.cancelPending) return;
  const jobId = extraction.activeJobId;
  if (!jobId) { showToast('暂无可取消的任务'); return; }
  extraction.cancelPending = true;
  const btn = document.getElementById('extraction-cancel-job');
  if (btn) { btn.disabled = true; btn.textContent = '正在取消…'; }
  let r = null;
  try { r = await api('cancel_extraction', jobId); } catch (e) { r = null; }
  if (extraction.activeJobId !== jobId) return;
  if (!r || !r.ok) {
    extraction.cancelPending = false;
    if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = '取消任务'; }
    const m = document.getElementById('extraction-progress-msg');
    if (m && extractionIsOpen()) m.textContent = '取消请求未被接受，任务可能已经结束。';
  }
}

function extractionReturnToSetup() {
  extraction.resumeSeq++;
  extractionStopPolling();
  extraction.activeJobId = '';
  extraction.cancelPending = false;
  extraction.outputDir = '';
  const out = document.getElementById('extraction-output-dir');
  if (out) out.value = '';
  const mode = document.getElementById('extraction-mode');
  if (mode) mode.value = 'import';
  const format = document.getElementById('extraction-format');
  if (format) format.value = 'folder';
  const preserve = document.getElementById('extraction-preserve-names');
  if (preserve) preserve.checked = true;
  const group = document.getElementById('extraction-group-by-pack');
  if (group) group.checked = true;
  const meta = document.getElementById('extraction-include-metadata');
  if (meta) meta.checked = false;
  extractionModeChanged();
  extractionHideSetupError();
  extractionShowSetupView();
  extraction.loadRetries = 0;
  extractionUpdateStartButton();
  extractionLoadSources(extraction.session);
  const dlg = document.getElementById('extraction-dialog');
  if (dlg) dlg.focus();
}

async function extractionResumeJob(token) {
  if (token !== extraction.session) return;
  const seq = ++extraction.resumeSeq;
  let snap = null;
  try { snap = await api('get_extraction_progress', ''); } catch (e) { snap = null; }
  if (token !== extraction.session || seq !== extraction.resumeSeq || extraction.startPending) return;
  if (!snap || typeof snap !== 'object') {
    if (extraction.openRetries < 15) {
      extraction.openRetries++;
      setTimeout(() => {
        if (seq === extraction.resumeSeq) extractionResumeJob(token);
      }, 200);
    }
    return;
  }
  extraction.openRetries = 0;
  if (!snap.status || snap.status === 'idle') return;
  extraction.activeJobId = snap.job_id ? String(snap.job_id) : '';
  extraction.cancelPending = false;
  extraction.pollMisses = 0;
  extractionShowProgressView();
  extractionRenderSnapshot(snap);
  if (snap.status === 'running') extractionStartPolling();
  const dlg = document.getElementById('extraction-dialog');
  if (dlg) dlg.focus();
}

function openExtractionWizard() {
  const ov = document.getElementById(EXTRACTION_OVERLAY_ID);
  if (!ov || ov.style.display !== 'none') return;
  rememberSettingsFocus();
  extraction.session++;
  extraction.loadRetries = 0;
  extraction.openRetries = 0;
  extractionStopPolling();
  extraction.activeJobId = '';
  extractionHideSetupError();
  extractionShowSetupView();
  extractionUpdateStartButton();
  ov.style.display = 'flex';
  const dlg = document.getElementById('extraction-dialog');
  if (dlg) dlg.focus();
  extractionLoadSources(extraction.session);
  extractionResumeJob(extraction.session);
}

function closeExtractionWizard() {
  const ov = document.getElementById(EXTRACTION_OVERLAY_ID);
  if (!ov || ov.style.display === 'none') return;
  ov.style.display = 'none';
  extraction.session++;
  extraction.resumeSeq++;
  extractionStopPolling();
  restoreSettingsFocus();
}

registerExtractionSourceOptions(EXTRACTION_QQ_SOURCE, extractionRenderQqntOptions);

/* Toast */
let toastTimer;
function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 1600);
}

/* Window Drag */
let dragState = null;
const titlebar = document.getElementById('titlebar');
titlebar.addEventListener('mousedown', async (e) => {
  if (e.button !== 0) return;
  if (e.target.closest('.title-btn')) return;
  const nativeDrag = await api('start_window_drag', e.button + 1, e.screenX, e.screenY);
  if (nativeDrag) return;   // Linux：交给合成器拖动
  dragState = { sx: e.screenX, sy: e.screenY, px: 0, py: 0, raf: null };
  e.preventDefault();
});
document.addEventListener('mousemove', (e) => {
  if (!dragState) return;
  // 记录相对拖动起点的总偏移（屏幕坐标，自愈无累积滞后）
  dragState.px = e.screenX - dragState.sx;
  dragState.py = e.screenY - dragState.sy;
  // rAF 合并每帧最新位置，避免高回报率鼠标消息风暴堵塞桥接
  if (dragState.raf) return;
  dragState.raf = requestAnimationFrame(() => {
    if (!dragState) return;
    dragState.raf = null;
    const dx = dragState.px, dy = dragState.py;
    if (dx !== 0 || dy !== 0) {
      api('move_window', dx, dy);
    }
  });
});
document.addEventListener('mouseup', () => {
  if (dragState && dragState.raf) cancelAnimationFrame(dragState.raf);
  api('stop_window_drag').catch(() => {});
  dragState = null;
});

/* ─── 窗口边框拖拽调整大小（window_resize_enabled 开启时）─── */
const WIN_RESIZE_DIRS = [
  ['n', 'n-resize'], ['s', 's-resize'], ['w', 'w-resize'], ['e', 'e-resize'],
  ['nw', 'nw-resize'], ['ne', 'ne-resize'], ['sw', 'sw-resize'], ['se', 'se-resize'],
];
let winResizeEnabled = false;
let winResizeState = null;

function applyWindowResizeHandles() {
  let layer = document.getElementById('win-resize-layer');
  if (!winResizeEnabled) {
    if (layer) layer.remove();
    return;
  }
  if (layer) return;
  layer = document.createElement('div');
  layer.id = 'win-resize-layer';
  layer.setAttribute('aria-hidden', 'true');
  WIN_RESIZE_DIRS.forEach(([dir, cursor]) => {
    const h = document.createElement('div');
    h.className = 'win-resize-handle dir-' + dir;
    h.style.cursor = cursor;
    h.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      winResizeState = {
        dir, sx: e.screenX, sy: e.screenY,
        w: window.innerWidth, h: window.innerHeight,
        tw: 0, th: 0, raf: null, moved: false,
      };
      h.setPointerCapture(e.pointerId);
      e.preventDefault();
      e.stopPropagation();
    });
    h.addEventListener('pointermove', (e) => {
      const st = winResizeState;
      if (!st) return;
      const dx = e.screenX - st.sx, dy = e.screenY - st.sy;
      if (!st.moved && Math.abs(dx) < 2 && Math.abs(dy) < 2) return;
      st.moved = true;
      let tw = st.w, th = st.h;
      if (st.dir.indexOf('e') !== -1) tw = st.w + dx;
      if (st.dir.indexOf('w') !== -1) tw = st.w - dx;
      if (st.dir.indexOf('s') !== -1) th = st.h + dy;
      if (st.dir.indexOf('n') !== -1) th = st.h - dy;
      st.tw = tw;
      st.th = th;
      if (st.raf) return;
      st.raf = requestAnimationFrame(() => {
        if (!winResizeState) return;
        winResizeState.raf = null;
        api('resize_window', winResizeState.tw, winResizeState.th, false);
      });
    });
    const finish = () => {
      const st = winResizeState;
      if (!st) return;
      if (st.raf) cancelAnimationFrame(st.raf);
      if (st.moved && st.tw) api('resize_window', st.tw, st.th, true);
      winResizeState = null;
    };
    h.addEventListener('pointerup', finish);
    h.addEventListener('pointercancel', finish);
    layer.appendChild(h);
  });
  document.body.appendChild(layer);
}

/* Keyboard shortcuts */
document.addEventListener('keydown', (e) => {
  if (e.key === 'Tab') {
    const box = visibleSettingsOverlay();
    if (box) { trapSettingsFocus(box, e); return; }
  }
  if (e.key === 'Escape') {
    const dangerOverlay = document.getElementById('danger-overlay');
    if (dangerOverlay && dangerOverlay.style.display === 'flex') {
      dangerCancel();
      return;
    }
    const lanConfirmOverlay = document.getElementById('lan-confirm-overlay');
    if (lanConfirmOverlay && lanConfirmOverlay.style.display === 'flex') {
      lanConfirm(false);
      return;
    }
    const dyOverlay = document.getElementById('dy-import-overlay');
    if (dyOverlay && dyOverlay.style.display === 'flex') {
      closeDYOverlay();
      return;
    }
    const tgOverlay = document.getElementById('tg-import-overlay');
    if (tgOverlay && tgOverlay.style.display === 'flex') {
      closeTGOverlay();
      return;
    }
    const wechatOverlay = document.getElementById('wechat-import-overlay');
    if (wechatOverlay && wechatOverlay.style.display === 'flex') {
      closeWechatOverlay();
      return;
    }
    const qqOverlay = document.getElementById('qq-import-overlay');
    if (qqOverlay && qqOverlay.style.display === 'flex') {
      closeQQOverlay();
      return;
    }
    const qqntOverlay = document.getElementById('qqnt-overlay');
    if (qqntOverlay && qqntOverlay.style.display === 'flex') {
      qqntClose();
      return;
    }
    if (extractionIsOpen()) {
      closeExtractionWizard();
      return;
    }
    const syncOverlay = document.getElementById('sync-progress-overlay');
    if (syncOverlay && syncOverlay.style.display === 'flex') {
      hideSyncProgress();
      return;
    }
    const lanProgressOverlay = document.getElementById('lan-progress-overlay');
    if (lanProgressOverlay && lanProgressOverlay.style.display === 'flex') {
      hideLanProgress();
      return;
    }
    const syncDoneOverlay = document.getElementById('sync-done-overlay');
    if (syncDoneOverlay && syncDoneOverlay.style.display === 'flex') {
      syncDoneOverlay.style.display = 'none';
      restoreSettingsFocus();
      return;
    }
    const migrateOverlay = document.getElementById('storage-migrate-overlay');
    if (migrateOverlay && migrateOverlay.style.display === 'flex') {
      cancelStorageMigration();
      return;
    }
    const backupOverlay = document.getElementById('backup-progress-overlay');
    if (backupOverlay && backupOverlay.style.display === 'flex') {
      // 运行中不可关闭；完成后允许 Esc 关闭
      const btn = document.getElementById('btn-backup-progress-close');
      if (btn && btn.style.display !== 'none') closeBackupProgress();
      return;
    }
    closeSettings();
  }
  if (e.key === 'Enter' && e.ctrlKey) saveSettings();
});

/* About external links */
const ABOUT_URLS = {
  github: 'https://github.com/OhMyMeme/OhMyMeme',
  qq: 'https://qm.qq.com/cgi-bin/qm/qr?k=xbstRIkSObzF5ng71yBXEkKZ0v8--KVV&jump_from=webapi&authKey=BEnDuk2KNpPJC0SgkZwCLQHUsbIRyM1iCp8DuPK2hihtVBvLG32WqIYMZ2ej5Gu0'
};
function openAboutUrl(kind) {
  const url = ABOUT_URLS[kind] || kind;
  if (!url) return;
  const r = api('open_url', url);
  if (!r) { showToast('无法打开链接'); return; }
  Promise.resolve(r).then((ok) => {
    if (!ok) showToast('无法打开链接');
  }).catch(() => showToast('无法打开链接'));
}

/* Update check */
async function checkUpdate() {
  const btn = document.getElementById('btn-check-update');
  const status = document.getElementById('s-update-status');
  btn.disabled = true; btn.textContent = '检查中...'; status.textContent = '';
  // 首次发起强制检查；后台未完成时用非 force 持续轮询直到拿到结果
  let r = await api('check_update', false, true);
  while (r && r.pending) {
    await new Promise(res => setTimeout(res, 1500));
    r = await api('check_update', false, false);
  }
  btn.disabled = false; btn.textContent = '检查更新';
  if (!r) { status.textContent = '检查失败'; return; }
  renderCurrentVersion();
  if (r.error) { status.textContent = '检查失败: ' + r.error; return; }
  if (!r.latest) { status.textContent = '暂无版本信息'; return; }
  if (r.has_update) {
    showUpdateDialog(r.current, r.latest, r.download_url, r.notes, r.store_url);
  } else {
    status.textContent = '已是最新版本 (' + r.latest + ')';
  }
}

function showUpdateDialog(current, latest, url, notes, storeUrl) {
  const overlay = document.createElement('div');
  overlay.id = 'update-overlay';
  overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;z-index:300;animation:fadeIn .15s';
  overlay.onclick = (e) => { if (e.target === overlay) { e.stopPropagation(); updCleanup(); } };
  const box = document.createElement('div');
  box.className = 'upd-dialog';
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  box.style.cssText = 'background:var(--surface);border-radius:var(--radius-lg);padding:24px 28px;width:440px;max-height:80vh;overflow-y:auto;border:1px solid var(--border);box-shadow:var(--shadow-lg)';
  box.innerHTML = '<div style="margin-bottom:16px"><h2 style="font-size:15px;font-weight:600;color:var(--fg);margin-bottom:8px">发现新版本</h2>'
    + '<p style="font-size:13px;color:var(--fg-secondary);line-height:1.6">当前版本: ' + esc(current) + '<br>最新版本: ' + esc(latest) + '</p></div>'
    + (notes ? '<div style="margin-bottom:16px"><div style="font-size:13px;font-weight:600;color:var(--fg);margin-bottom:6px">更新内容</div><div class="upd-notes" style="font-size:12px;color:var(--fg-secondary);line-height:1.7;background:var(--bg-secondary);border:1px solid var(--border);border-radius:var(--radius-sm);padding:10px 12px;max-height:220px;overflow-y:auto;overflow-x:hidden">' + renderMarkdown(notes) + '</div></div>' : '')
    + '<div style="display:flex;flex-direction:column;gap:8px">'
    + '<button id="upd-update" class="btn btn-primary" style="width:100%">' + (storeUrl ? '前往 Microsoft Store' : '更新') + '</button>'
    + '<div style="display:flex;gap:8px">'
    + '<button id="upd-later" class="btn btn-secondary btn-flex">稍后提示</button>'
    + '</div></div>';
  overlay.appendChild(box);
  rememberSettingsFocus();
  document.body.appendChild(overlay);
  document.getElementById('upd-update').focus();
  const updCleanup = () => { overlay.remove(); restoreSettingsFocus(); };

   document.getElementById('upd-update').onclick = async () => {
    if (storeUrl) {
      await api('open_url', storeUrl);
      updCleanup();
      return;
    }
    const btn = document.getElementById('upd-update');
    btn.disabled = true;
    btn.textContent = '准备下载...';
    const ok = await api('start_download', url);
    if (!ok) { btn.disabled = false; btn.textContent = '更新'; return; }

    // 替换按钮为进度条
    const container = btn.parentNode;
    container.innerHTML = '<div style="width:100%">'
      + '<div style="font-size:12px;color:var(--fg-secondary);margin-bottom:4px;text-align:center" id="upd-progress-text">下载中 0%</div>'
      + '<div style="width:100%;height:8px;background:var(--bg-secondary);border-radius:4px;overflow:hidden">'
      + '<div id="upd-progress-bar" style="width:0%;height:100%;background:var(--accent);border-radius:4px;transition:width .3s"></div></div></div>';

    const poll = setInterval(async () => {
      const s = await api('get_download_progress');
      if (!s) return;
      const pct = s.progress || 0;
      document.getElementById('upd-progress-bar').style.width = pct + '%';
      if (s.status === 'downloading') {
        document.getElementById('upd-progress-text').textContent = '下载中 ' + pct + '%';
      } else if (s.status === 'done') {
        clearInterval(poll);
        document.getElementById('upd-progress-text').textContent = '下载完成，启动安装...';
        const r = await api('run_downloaded_installer');
        if (r) {
          updCleanup();
          showToast('安装程序已启动，安装完成后将自动更新');
        } else {
          document.getElementById('upd-progress-text').textContent = '启动安装程序失败';
          container.innerHTML += '<button id="upd-rerun" class="btn btn-primary" style="width:100%;margin-top:8px">重新运行安装程序</button>';
          document.getElementById('upd-rerun').onclick = async () => {
            const ok2 = await api('rerun_installer');
            if (ok2) {
              updCleanup();
              showToast('安装程序已启动，安装完成后将自动更新');
            } else {
              showToast('无法启动安装程序，请重新下载');
            }
          };
        }
      } else if (s.status === 'error') {
        clearInterval(poll);
        document.getElementById('upd-progress-text').textContent = '下载失败: ' + (s.error || '未知错误');
        container.innerHTML += '<button id="upd-retry" class="btn btn-primary" style="width:100%;margin-top:8px">重试</button>';
        document.getElementById('upd-retry').onclick = () => { updCleanup(); showUpdateDialog(current, latest, url, notes, storeUrl); };
      }
    }, 500);
  };
  document.getElementById('upd-later').onclick = () => { updCleanup(); };
  overlay.onkeydown = (e) => { if (e.key === 'Escape') { e.stopPropagation(); updCleanup(); } else trapSettingsFocus(box, e); };
}

async function checkUpdateBackground() {
  const r = await api('check_update');
  if (!r || !r.has_update) return;
  const ignored = localStorage.getItem('update_ignored_' + r.latest);
  if (ignored) return;
  showUpdateDialog(r.current, r.latest, r.download_url, r.notes, r.store_url);
}

/* Danger zone */
let dangerTarget = null;

function showDangerConfirm(target) {
  dangerTarget = target;
  const title = document.getElementById('danger-title');
  const desc = document.getElementById('danger-desc');
  if (target === 'local') {
    title.textContent = '删除本地所有表情包';
    desc.textContent = '将永久删除全部表情包文件、缩略图及元数据，此操作不可撤销。';
  } else {
    title.textContent = '删除云端所有表情包';
    desc.textContent = '将永久删除远端服务器上的全部表情包文件，本地文件不受影响。';
  }
  rememberSettingsFocus();
  document.getElementById('danger-overlay').style.display = 'flex';
  document.getElementById('danger-input-1').value = '';
  document.getElementById('danger-input-2').value = '';
  checkDangerMatch();
  document.getElementById('danger-input-1').focus();
}

function dangerCancel() {
  document.getElementById('danger-overlay').style.display = 'none';
  dangerTarget = null;
  restoreSettingsFocus();
}

document.getElementById('danger-input-1').addEventListener('input', checkDangerMatch);
document.getElementById('danger-input-2').addEventListener('input', checkDangerMatch);

function checkDangerMatch() {
  const i1 = document.getElementById('danger-input-1');
  const i2 = document.getElementById('danger-input-2');
  const match = i1.value === 'confirm' && i2.value === 'confirm';
  document.getElementById('danger-confirm-btn').disabled = !match;
  i1.classList.toggle('match', i1.value === 'confirm');
  i2.classList.toggle('match', i2.value === 'confirm');
}

async function dangerExec() {
  if (!dangerTarget) return;
  const btn = document.getElementById('danger-confirm-btn');
  btn.disabled = true;
  btn.textContent = '执行中...';
  const r = await api('delete_all_' + dangerTarget);
  btn.textContent = '确认执行';
  document.getElementById('danger-overlay').style.display = 'none';
  dangerTarget = null;
  restoreSettingsFocus();
  if (r && r.ok) {
    showToast('操作已完成');
  } else {
    showToast('操作失败: ' + ((r && r.error) || '未知错误'));
  }
}



/* Init */
let initRetries = 0;
async function initSettings() {
  const s = await getSettings();
  if (s) {
    document.getElementById('s-hotkey')?.focus();
    // 若用户已手动切换分组，则不覆盖；否则默认基础设置
    const active = document.querySelector('#settings-nav .nav-item.active');
    if (!active) switchSettingsGroup('base');
    return;
  }
  // pywebview bridge not ready yet, retry
  initRetries++;
  if (initRetries < 20) {
    setTimeout(initSettings, 200);
  }
}

/* ─── 本地备份与恢复 ─── */
let backupPollTimer = null;

async function loadBackupInfo() {
  const info = await api('backup_get_info');
  if (!info || !info.ok) return;
  const dirEl = document.getElementById('backup-dir');
  const customEl = document.getElementById('backup-dir-custom');
  if (dirEl) dirEl.textContent = info.backup_dir;
  if (customEl) customEl.style.display = info.custom ? 'inline' : 'none';
  renderBackupList(info.list || []);
}

function renderBackupList(list) {
  const wrap = document.getElementById('backup-list');
  if (!wrap) return;
  if (!list.length) {
    wrap.innerHTML = '<div style="font-size:11.5px;color:var(--muted)">暂无备份</div>';
    return;
  }
  wrap.innerHTML = list.map(b => `
    <div style="display:flex;align-items:center;gap:8px;padding:6px 10px;background:var(--bg);border:1px solid var(--border);border-radius:var(--radius-sm)">
      <span style="flex:1;font-size:11.5px;color:var(--fg);word-break:break-all">${esc(b.name)}</span>
      <span style="font-size:11px;color:var(--muted);white-space:nowrap">${formatSize(b.size)}</span>
      <button class="btn btn-ghost btn-sm backup-delete-btn" data-name="${esc(b.name)}" style="color:var(--danger);border-color:var(--danger)">删除</button>
    </div>`).join('');
  // 文件名经 data-* 属性传递，避免拼入内联 onclick 造成注入面
  wrap.querySelectorAll('.backup-delete-btn').forEach(btn => {
    btn.addEventListener('click', () => deleteBackupItem(btn.dataset.name));
  });
}

async function refreshBackupList() {
  const info = await api('backup_get_info');
  if (info && info.ok) renderBackupList(info.list || []);
}

async function pickBackupDir() {
  const r = await api('backup_pick_dir');
  if (r && r.ok) { showToast('备份目录已更新'); loadBackupInfo(); }
  else if (r && !r.cancelled) showToast(r.error || '设置失败');
}

async function startBackupCreate() {
  const r = await api('backup_create');
  if (!r || !r.ok) { showToast((r && r.error) || '无法开始备份'); return; }
  rememberSettingsFocus();
  showBackupProgress('正在备份...');
  backupPollTimer = setInterval(pollBackupProgress, 300);
}

function showBackupProgress(title) {
  const ov = document.getElementById('backup-progress-overlay');
  if (!ov) return;
  document.getElementById('backup-progress-title').textContent = title;
  document.getElementById('backup-progress-text').textContent = '准备中';
  document.getElementById('backup-progress-bar').style.width = '0%';
  document.getElementById('backup-progress-pct').textContent = '0%';
  document.getElementById('btn-backup-progress-close').style.display = 'none';
  ov.style.display = 'flex';
}

async function pollBackupProgress() {
  const p = await api('backup_progress');
  if (!p) return;
  const pct = p.total > 0 ? Math.round(p.done * 100 / p.total) : 0;
  document.getElementById('backup-progress-bar').style.width = pct + '%';
  document.getElementById('backup-progress-pct').textContent = pct + '%';
  document.getElementById('backup-progress-text').textContent =
    p.status === 'done' ? '完成' : (p.status === 'error' ? '失败：' + (p.error || '') : `${p.done} / ${p.total}`);
  if (p.status === 'running') return;
  clearInterval(backupPollTimer);
  backupPollTimer = null;
  const titleEl = document.getElementById('backup-progress-title');
  if (p.status === 'done') {
    titleEl.textContent = p.kind === 'restore' ? '恢复完成' : '备份完成';
    if (p.kind === 'restore') {
      document.getElementById('backup-progress-text').textContent = '请重启应用后生效';
    }
    refreshBackupList();
  } else {
    titleEl.textContent = p.kind === 'restore' ? '恢复失败' : '备份失败';
  }
  document.getElementById('btn-backup-progress-close').style.display = 'inline-block';
}

function closeBackupProgress() {
  const ov = document.getElementById('backup-progress-overlay');
  if (ov) ov.style.display = 'none';
  restoreSettingsFocus();
}

async function deleteBackupItem(name) {
  const ok = await showConfirm('删除备份', `确定删除备份「${name}」吗？此操作不可恢复。`);
  if (!ok) return;
  const r = await api('backup_delete', name);
  if (r && r.ok) { showToast('已删除'); refreshBackupList(); }
  else showToast((r && r.error) || '删除失败');
}

async function startBackupRestore() {
  const pick = await api('backup_pick_zip');
  if (!pick || !pick.ok) {
    if (pick && !pick.cancelled) showToast(pick.error || '选择文件失败');
    return;
  }
  const ok = await showConfirm('恢复备份', '将从备份 ZIP 恢复全部表情与数据（标签/收藏/分组/排序随库保留）。仅允许在数据库为空时进行，已有数据不会被覆盖。确定继续吗？');
  if (!ok) return;
  const r = await api('backup_restore', pick.path);
  if (!r || !r.ok) {
    const el = document.getElementById('backup-restore-status');
    if (el) el.textContent = (r && r.error) || '恢复失败';
    showToast((r && r.error) || '恢复失败');
    return;
  }
  rememberSettingsFocus();
  showBackupProgress('正在恢复...');
  backupPollTimer = setInterval(pollBackupProgress, 300);
}

/* 插件：列表渲染/启停/自管设置收集（输入带 data-plugin + data-key） */
const PLUGIN_PERM_LABELS = {
  'route': '网络路由', 'main_api': '主窗口 API', 'settings_api': '设置窗口 API',
  'assets:serve': '静态资源', 'settings:section': '设置页区块', 'buttons': '顶栏按钮',
  'startup': '启动动画', 'window': '窗口尺寸', 'host:evaluate_js': '窗口脚本注入'
};

function renderPluginItem(p) {
  const ok = p.status === 'loaded';
  const statusText = ok ? '已启用' : (p.status === 'disabled' ? '已停用' : '加载失败');
  const statusCls = p.status === 'loaded' ? 'status-ok' : (p.status === 'failed' ? 'status-error' : 'plugin-status-off');
  const perms = (p.permissions || []).map(x => PLUGIN_PERM_LABELS[x] || x).join('、') || '无特殊权限';
  const meta = ['v' + esc(p.version || '?'), p.author ? esc(p.author) : ''].filter(Boolean).join(' · ');
  const repo = p.repo ? '<div class="plugin-repo">' + esc(p.repo) + '</div>' : '';
  const reason = p.reason ? '<div class="plugin-reason">' + esc(p.reason) + '</div>' : '';
  const desc = p.description ? '<div class="plugin-desc">' + esc(p.description) + '</div>' : '';
  return '<div class="plugin-item" data-pid="' + esc(p.id) + '">' +
    '<div class="plugin-head plugin-acc-head" role="button" tabindex="0" aria-expanded="false"' +
      ' onclick="pluginToggleCollapse(\'' + esc(p.id) + '\')"' +
      ' onkeydown="pluginAccKey(event, \'' + esc(p.id) + '\')">' +
      '<span class="plugin-acc-arrow" aria-hidden="true">▸</span>' +
      '<span class="plugin-acc-title">' + esc(p.name || p.id) + '</span>' +
      '<label class="plugin-toggle" onclick="event.stopPropagation()"><input type="checkbox" ' + (ok ? 'checked' : '') +
        ' onchange="pluginToggle(this, \'' + esc(p.id) + '\')"><span class="plugin-status ' +
        statusCls + '">' + statusText + '</span></label>' +
    '</div>' +
    '<div class="plugin-acc-body" id="plugin-body-' + esc(p.id) + '" hidden>' +
      '<div class="plugin-meta"><b>' + meta + '</b></div>' + desc + repo +
      '<div class="plugin-perms">权限: ' + esc(perms) + '</div>' + reason +
    '</div>' +
  '</div>';
}

function pluginToggleCollapse(pid) {
  const body = document.getElementById('plugin-body-' + pid);
  if (!body) return;
  const open = body.hasAttribute('hidden');
  if (open) body.removeAttribute('hidden');
  else body.setAttribute('hidden', '');
  const head = body.previousElementSibling;
  if (head && head.classList.contains('plugin-acc-head')) {
    head.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  body.closest('.plugin-item').classList.toggle('open', open);
}

function pluginAccKey(ev, pid) {
  if (ev.key === 'Enter' || ev.key === ' ') {
    ev.preventDefault();
    pluginToggleCollapse(pid);
  }
}

let initPluginRetries = 0;

async function initPlugins() {
  let list = await api('plugin_list');
  // 桥接未就绪时 api() 返回 null，与 initSettings 同样重试后再判定为空
  if (!Array.isArray(list)) {
    if (initPluginRetries < 20) {
      initPluginRetries++;
      setTimeout(initPlugins, 200);
    }
    return;
  }
  initPluginRetries = 0;
  const root = document.getElementById('plugin-list');
  if (root) {
    root.innerHTML = list.length
      ? list.map(renderPluginItem).join('')
      : '<div class="plugin-empty">暂无插件。把插件文件夹放入插件目录后重启软件即可加载。</div>';
  }
  for (const p of list) {
    const body = document.getElementById('plugin-body-' + p.id);
    if (body) {
      document.querySelectorAll('.section[data-plugin="' + p.id + '"]').forEach(sec => {
        if (!body.contains(sec)) body.appendChild(sec);
      });
    }
    if (p.status !== 'loaded') continue;
    const values = await api('plugin_get_settings', p.id);
    if (!values) continue;
    document.querySelectorAll('[data-plugin="' + p.id + '"][data-key]').forEach(el => {
      const v = values[el.dataset.key];
      if (v === undefined || v === null) return;
      if (el.type === 'checkbox') el.checked = !!v;
      else el.value = v;
    });
    window.dispatchEvent(new CustomEvent('omm-plugin-section-filled', { detail: { plugin_id: p.id } }));
  }
}

async function pluginToggle(el, pid) {
  const r = await api('plugin_set_enabled', pid, el.checked);
  if (!r || !r.ok) {
    showToast('操作失败');
    el.checked = !el.checked;
    return;
  }
  if (r.restart) showToast('已启用，重启软件后生效');
  else showToast(r.enabled ? '已启用' : '已停用');
}

async function pluginSaveSection(pid) {
  const data = {};
  document.querySelectorAll('[data-plugin="' + pid + '"][data-key]').forEach(el => {
    if (!el.dataset.key) return;
    data[el.dataset.key] = el.type === 'checkbox' ? el.checked : el.value;
  });
  const r = await api('plugin_save_settings', pid, data);
  if (!r || !r.ok) {
    showToast('保存失败：' + ((r && r.error) || '未知错误'));
    return;
  }
  showToast('插件设置已保存');
}

function pluginOpenDir() {
  Promise.resolve(api('plugin_open_dir')).then(r => {
    if (!r || !r.ok) showToast('打开插件目录失败');
  }).catch(() => {});
}

// 插件设置保存后由后端推送：刷新插件 CSS link（改 URL 防缓存）+ 通知插件脚本
window.ommPluginRefresh = function (pid) {
  document.querySelectorAll('link[href*="/plugins/"]').forEach(link => {
    try {
      const url = new URL(link.getAttribute('href'), location.href);
      url.searchParams.set('t', Date.now());
      link.href = url.pathname + url.search;
    } catch (e) {}
  });
  window.dispatchEvent(new CustomEvent('omm-plugin-refresh', { detail: { plugin_id: pid } }));
};

/* 左栏分组导航：显示对应分组的 section，隐藏其余 */
function switchSettingsGroup(group) {
  document.querySelectorAll('#settings-nav .nav-item').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.group === group);
  });
  document.querySelectorAll('#settings-content .section').forEach(sec => {
    sec.style.display = (sec.dataset.group === group) ? 'block' : 'none';
  });
  // 互联设备区整节可隐藏（空列表时），分组切换后按缓存重算一次
  if (group === 'connect') renderLanDevices(lanDevicesCache);
  if (group === 'backup') loadBackupInfo();
  const content = document.getElementById('settings-content');
  if (content) content.scrollTop = 0;
}

/* 版本号渲染：有 commit sha（构建注入 / 源码运行读本地 git HEAD）时显示 版本@sha 并可点击跳转对应 commit */
async function renderCurrentVersion() {
  const ver = await api('get_current_version');
  const sha = await api('get_build_sha');
  const el = document.getElementById('s-ver-current');
  if (!el) return;
  if (sha) {
    el.textContent = '当前版本: ' + (ver || '--') + '@' + sha.slice(0, 7);
    el.style.cursor = 'pointer';
    el.title = '点击打开对应 commit';
    el.onclick = () => openAboutUrl(ABOUT_URLS.github + '/commit/' + sha);
  } else {
    el.textContent = '当前版本: ' + (ver || '--');
    el.style.cursor = '';
    el.title = '';
    el.onclick = null;
  }
}

async function initVersion() {
  await renderCurrentVersion();
}

window.__ohmmSettingsLegacyReady = true;
