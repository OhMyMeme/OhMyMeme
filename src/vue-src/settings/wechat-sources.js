// 微信统一来源选项；任务、导出、ZIP、入库与进度由统一提取向导处理。
const wxSourceState = { userRoot: '', seq: 0, token: null, remarksDraft: '' };

function wxNode(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function wxCheck(label, checked) {
  const wrap = wxNode('label', '', 'check-row');
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.checked = !!checked;
  wrap.append(box, wxNode('span', label));
  return { wrap, box };
}

function wxConcField() {
  const row = wxNode('div', '', 'extraction-location');
  row.appendChild(wxNode('span', '下载并发数（默认 12，范围 1–32）：', 'extraction-hint'));
  const input = document.createElement('input');
  input.type = 'number';
  input.min = '1';
  input.max = '32';
  input.value = '12';
  row.appendChild(input);
  return { row, input };
}

function wxRemarks() {
  const details = wxNode('details', '', 'extraction-field');
  details.appendChild(wxNode('summary', '按完整 MD5 补充备注（可选；单项报错会显示完整 MD5）'));
  const area = wxNode('textarea');
  area.rows = 2;
  area.placeholder = '完整 32 位 MD5=备注名称，每行一个';
  area.style.width = '100%';
  area.value = wxSourceState.remarksDraft || '';
  details.appendChild(area);
  return { details, area };
}

function wxReadRemarks(area) {
  const out = {};
  const lines = area.value.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line) continue;
    const pos = line.indexOf('=');
    const key = pos > 0 ? line.slice(0, pos).trim().toLowerCase() : '';
    if (!/^[0-9a-f]{32}$/.test(key) || !line.slice(pos + 1).trim()) {
      throw new Error(`备注第 ${i + 1} 行格式应为「完整 32 位 MD5=备注名称」`);
    }
    out[key] = line.slice(pos + 1).trim();
  }
  return out;
}

async function wxTryApi(...args) { try { return await api(...args); } catch (e) { return null; } }

function wxRenderLocal(ctx) {
  const token = {};
  wxSourceState.token = token;

  const rootRow = wxNode('div', '', 'extraction-location');
  const rootLabel = wxNode('span', '', 'extraction-hint');
  const pickRootBtn = wxNode('button', '选择目录…', 'btn btn-secondary btn-sm');
  const resetRootBtn = wxNode('button', '自动检测', 'btn btn-ghost btn-sm');
  pickRootBtn.type = resetRootBtn.type = 'button';
  rootRow.append(rootLabel, pickRootBtn, resetRootBtn);

  const bar = wxNode('div', '', 'extraction-location');
  const allBtn = wxNode('button', '全选', 'btn btn-secondary btn-sm');
  const noneBtn = wxNode('button', '全不选', 'btn btn-ghost btn-sm');
  const refreshBtn = wxNode('button', '刷新列表', 'btn btn-secondary btn-sm');
  allBtn.type = noneBtn.type = refreshBtn.type = 'button';
  bar.append(allBtn, noneBtn, refreshBtn);

  const warnBanner = wxNode('div', '警告：该功能可能不符合微信用户协议，请谨慎使用！');
  warnBanner.style.cssText = 'font-size:11.5px;color:var(--danger);background:rgba(239,68,68,.08);border:1px solid rgba(239,68,68,.35);border-radius:6px;padding:7px 10px;margin-bottom:10px;line-height:1.6';
  const status = wxNode('div', '正在检测微信环境…', 'extraction-hint');
  const hint = wxNode('div', '按账号勾选个人收藏与套装（默认勾选收藏与已缓存套装，可多账号一起导）：', 'extraction-hint');
  const list = wxNode('div', '', 'extraction-accounts');
  list.style.maxHeight = '230px';
  list.style.overflowY = 'auto';
  list.dataset.ready = '';
  ctx.optionsEl.append(warnBanner, rootRow, bar, status, hint, list);

  const conc = wxConcField();
  const network = wxCheck('允许网络下载收藏缺失原图（收藏多为 wxgf 动图需 CDN；商店套装仅离线切本地已缓存容器，默认开启）', true);
  const remarks = wxRemarks();
  ctx.extensionEl.append(conc.row, network.wrap, remarks.details);
  remarks.area.addEventListener('input', () => { wxSourceState.remarksDraft = remarks.area.value; });

  ctx.wxLocal = { list, concurrency: conc.input, network: network.box, remarks: remarks.area };

  const syncStart = () => {
    if (typeof ctx.helpers?.refreshStart === 'function') ctx.helpers.refreshStart();
  };
  list.addEventListener('change', syncStart);
  allBtn.addEventListener('click', () => {
    list.querySelectorAll('input[type=checkbox]:not(:disabled)').forEach(b => { b.checked = true; });
    syncStart();
  });
  noneBtn.addEventListener('click', () => {
    list.querySelectorAll('input[type=checkbox]').forEach(b => { b.checked = false; });
    syncStart();
  });

  async function refresh(forceAccounts, resetSelection) {
    const seq = ++wxSourceState.seq;
    const alive = () => wxSourceState.token === token && seq === wxSourceState.seq && list.isConnected;
    list.dataset.ready = '';
    refreshBtn.disabled = true;
    rootLabel.textContent = wxSourceState.userRoot ? `当前目录：${wxSourceState.userRoot}` : '当前目录：自动检测';
    resetRootBtn.disabled = !wxSourceState.userRoot;
    status.textContent = '正在读取各账号收藏与套装（首次需取密钥，可能需数秒）…';
    list.textContent = '正在加载…';

    const env = await wxTryApi('inspect_wechat_environment', wxSourceState.userRoot || null);
    if (!alive()) return;
    if (!env || typeof env !== 'object') {
      refreshBtn.disabled = false;
      status.textContent = '读取微信环境失败（桥接异常），请点击「刷新列表」重试。';
      list.textContent = '';
      return;
    }
    const usable = (env.accounts || []).filter(a => a && (a.status === 'supported' || a.status === 'encrypted_index') && a.path);
    const ovs = await Promise.all(usable.map(a =>
      wxTryApi('inspect_wechat_sources', wxSourceState.userRoot || '', a.path, !!forceAccounts)
    ));
    if (!alive()) return;

    const prevMap = {};
    if (!resetSelection) {
      list.querySelectorAll('input[type=checkbox]').forEach(b => { prevMap[b.dataset.wkey] = b.checked; });
    }
    const pickChecked = (key, defVal) => (key in prevMap ? prevMap[key] : defVal);

    refreshBtn.disabled = false;
    rootLabel.textContent = wxSourceState.userRoot ? `当前目录：${wxSourceState.userRoot}` : '当前目录：自动检测';
    resetRootBtn.disabled = !wxSourceState.userRoot;
    list.textContent = '';

    if (!usable.length) {
      status.textContent = '未找到可用的微信 4.x 账号目录';
      list.appendChild(wxNode('div', '请确认已在电脑微信登录并打开过表情面板，或点击「选择目录…」指定 xwechat_files 位置。', 'extraction-hint'));
      return;
    }

    let okCount = 0;
    usable.forEach((acc, i) => {
      const ov = ovs[i];
      const head = wxNode('div', `${acc.id || acc.path}：`, 'extraction-location');
      head.style.fontWeight = 'bold';
      head.style.marginTop = i ? '8px' : '0';
      list.appendChild(head);

      if (!ov || !ov.ok) {
        list.appendChild(wxNode('div', `读取该账号失败：${(ov && ov.error) || '桥接异常'}（可点击刷新重试）`, 'extraction-hint'));
        return;
      }
      okCount++;
      const ap = String(acc.path);
      const allPacks = ov.packs || [];

      const favKey = `${ap}::fav`;
      const favRow = wxCheck(
        `个人收藏与自定义表情（${ov.favorites || 0} 收藏 / ${ov.custom || 0} 自定义）`,
        pickChecked(favKey, true)
      );
      favRow.box.value = '';
      favRow.box.dataset.wkey = favKey;
      favRow.box.dataset.wpath = ap;
      favRow.box.dataset.kind = 'fav';
      list.appendChild(favRow.wrap);

      if (!allPacks.length) {
        list.appendChild(wxNode('div', '该账号未识别到商店套装', 'extraction-hint'));
      } else {
        for (const pack of allPacks) {
          const cached = pack.cached !== false;
          const pKey = `${ap}::pack:${pack.id}`;
          const row = wxCheck(
            `${pack.name} · ${pack.count} 张${cached ? '' : '（未缓存到本机）'}`,
            cached ? pickChecked(pKey, true) : false
          );
          row.box.value = pack.id;
          row.box.disabled = !cached;
          row.box.dataset.wkey = pKey;
          row.box.dataset.wpath = ap;
          row.box.dataset.kind = 'pack';
          list.appendChild(row.wrap);
        }
      }
    });
    list.dataset.ready = okCount ? '1' : '';
    status.textContent = `共 ${usable.length} 个账号${okCount < usable.length ? `（${usable.length - okCount} 个读取失败）` : ''}；未缓存套装不参与勾选`;
    syncStart();
  }

  pickRootBtn.addEventListener('click', async () => {
    pickRootBtn.disabled = true;
    try {
      const r = await api('pick_wechat_root');
      if (r && r.ok && r.path) {
        wxSourceState.userRoot = r.path;
        await refresh(true, true);
      }
    } finally {
      pickRootBtn.disabled = false;
    }
  });
  resetRootBtn.addEventListener('click', () => {
    wxSourceState.userRoot = '';
    refresh(true, true);
  });
  refreshBtn.addEventListener('click', () => refresh(true, false));
  refresh(true, true);
}

(function registerWeChatSourceOptions() {
  const register = window.ohmmRegisterExtractionSourceOptions;
  if (typeof register !== 'function') return;
  let localCtx = null;

  register('wechat.local', ctx => { localCtx = ctx; wxRenderLocal(ctx); }, () => {
    const c = localCtx && localCtx.wxLocal;
    if (!c) return { error: '微信选项尚未加载完成。' };
    if (c.list.dataset.ready !== '1') {
      return { error: '微信账号与套装列表尚未加载完成或全部读取失败，请稍候或点击「刷新列表」。' };
    }
    const groups = new Map();
    c.list.querySelectorAll('input[type=checkbox]').forEach(box => {
      const ap = box.dataset.wpath || '';
      if (!ap) return;
      if (!groups.has(ap)) groups.set(ap, { account_path: ap, include_favorites: false, include_custom: false, package_ids: [] });
      const g = groups.get(ap);
      if (box.dataset.kind === 'fav') {
        if (box.checked) { g.include_favorites = true; g.include_custom = true; }
      } else if (box.checked && !box.disabled && box.value) {
        g.package_ids.push(box.value);
      }
    });
    const selections = Array.from(groups.values()).filter(g => g.include_favorites || g.package_ids.length);
    if (!selections.length) return { error: '请至少勾选某个账号的个人收藏或一个已缓存套装。' };
    try {
      return {
        selections,
        user_root: wxSourceState.userRoot || '',
        allow_network: c.network.checked,
        concurrency: Math.max(1, Math.min(32, parseInt(c.concurrency.value, 10) || 12)),
        remarks: wxReadRemarks(c.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });
})();
