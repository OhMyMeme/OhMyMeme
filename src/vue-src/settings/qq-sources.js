// QQ 专属来源面板；输出、进度与入库由公共提取向导统一处理。
const qqSourceState = { account: '', scanSeq: 0, marketToken: null };

function qqNode(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function qqCheck(label, checked, id) {
  const wrap = qqNode('label', '', 'check-row');
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.checked = !!checked;
  if (id) box.id = id;
  wrap.appendChild(box);
  wrap.appendChild(qqNode('span', label));
  return { wrap, box };
}

function qqArea(placeholder, rows) {
  const area = document.createElement('textarea');
  area.rows = rows || 2;
  area.placeholder = placeholder;
  area.style.width = '100%';
  return area;
}

function qqRemarksBox() {
  const details = document.createElement('details');
  details.className = 'extraction-field';
  details.appendChild(qqNode('summary', '补充收藏或缓存备注（可选）'));
  const area = qqArea('原文件名或资源 ID=备注，每行一个');
  details.appendChild(area);
  return { details, area };
}

function qqReadRemarks(area) {
  const remarks = {};
  for (const raw of area.value.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const pos = line.indexOf('=');
    if (pos <= 0 || !line.slice(pos + 1).trim()) {
      throw new Error('备注格式应为：原文件名=备注');
    }
    remarks[line.slice(0, pos).trim()] = line.slice(pos + 1).trim();
  }
  return remarks;
}

async function qqFillAccounts(select, includeAll) {
  select.textContent = '';
  const first = document.createElement('option');
  first.value = '';
  first.textContent = includeAll ? '全部本机账号（按包清单）' : '请选择 QQ 账号';
  select.appendChild(first);
  let accounts = [];
  try { accounts = await api('qq_stream_accounts') || []; } catch (e) { accounts = []; }
  for (const account of accounts) {
    const opt = document.createElement('option');
    opt.value = String(account);
    opt.textContent = String(account);
    select.appendChild(opt);
  }
  if (!includeAll && accounts.length) select.value = String(accounts[0]);
}

function qqLocationButtons(onDone) {
  const row = qqNode('div', '', 'extraction-location');
  row.appendChild(qqNode('span', 'QQ 数据位置不对？', 'extraction-hint'));
  for (const [method, text] of [
    ['qqnt_pick_userdata', '选择数据目录…'],
    ['qqnt_pick_ini', '选择配置文件…'],
  ]) {
    const btn = qqNode('button', text, 'btn btn-secondary btn-sm');
    btn.type = 'button';
    btn.addEventListener('click', async () => {
      btn.disabled = true;
      try { await api(method); } catch (e) { /* 取消选择 */ }
      btn.disabled = false;
      onDone();
    });
    row.appendChild(btn);
  }
  return row;
}

function qqRenderLocal(ctx) {
  ctx.optionsEl.textContent = '';
  const hint = qqNode('div', '按账号勾选要提取的个人收藏与套装（默认全选，可多账号同时提取）：', 'extraction-hint');
  ctx.optionsEl.appendChild(hint);

  const bar = qqNode('div', '', 'extraction-location');
  const allBtn = qqNode('button', '全选', 'btn btn-secondary btn-sm');
  const noneBtn = qqNode('button', '全不选', 'btn btn-ghost btn-sm');
  const scanBtn = qqNode('button', '刷新列表', 'btn btn-secondary btn-sm');
  allBtn.type = noneBtn.type = scanBtn.type = 'button';
  bar.append(allBtn, noneBtn, scanBtn);
  ctx.optionsEl.appendChild(bar);

  const list = qqNode('div', '正在读取本机账号与套装…', 'extraction-accounts');
  list.style.maxHeight = '230px';
  list.style.overflowY = 'auto';
  list.dataset.ready = '';
  ctx.optionsEl.appendChild(list);

  const draft = qqSourceState.localDraft || {};
  const pathsArea = qqArea('本地 .jtmp / .json 清单路径（可选），每行一个', 1);
  const linksArea = qqArea('手机 QQ「表情详情 → 分享 → 复制链接」或套装 ID（可选），每行一个', 2);
  pathsArea.value = draft.paths || '';
  linksArea.value = draft.links || '';
  const pickRow = qqNode('div', '', 'extraction-location');
  const pickBtn = qqNode('button', '选择清单文件…', 'btn btn-secondary btn-sm');
  pickBtn.type = 'button';
  pickBtn.addEventListener('click', async () => {
    const paths = await api('pick_qq_manifests');
    if (Array.isArray(paths) && paths.length) {
      pathsArea.value = [pathsArea.value.trim(), ...paths].filter(Boolean).join('\n');
    }
  });
  pickRow.appendChild(pickBtn);
  const network = qqCheck('允许联网下载（默认开启；向 QQ 公开服务请求缺失的套装清单和原图）', true);
  const preferHd = qqCheck('优先使用 CDN 300×300 高清原图（开启后固定走 CDN 保证重跑去重稳定；关闭则本地 200×200 优先）', true);
  const syncHd = () => {
    preferHd.box.disabled = !network.box.checked;
    if (!network.box.checked) preferHd.box.checked = false;
  };
  network.box.addEventListener('change', syncHd);
  syncHd();
  const concRow = qqNode('div', '', 'extraction-location');
  concRow.appendChild(qqNode('span', '下载并发数（默认 12，范围 1–32）：', 'extraction-hint'));
  const concInput = document.createElement('input');
  concInput.type = 'number';
  concInput.min = '1';
  concInput.max = '32';
  concInput.value = '12';
  concRow.appendChild(concInput);
  const remarks = qqRemarksBox();
  if (draft.remarks) remarks.area.value = draft.remarks;
  ctx.extensionEl.append(pathsArea, linksArea, pickRow, concRow, network.wrap, preferHd.wrap, remarks.details);

  const saveDraft = () => {
    qqSourceState.localDraft = {
      paths: pathsArea.value,
      links: linksArea.value,
      remarks: remarks.area.value,
    };
  };
  [pathsArea, linksArea, remarks.area].forEach(el => el.addEventListener('input', saveDraft));

  const setAll = value => {
    list.querySelectorAll('input[type=checkbox]:not(:disabled)').forEach(box => { box.checked = value; });
  };
  allBtn.addEventListener('click', () => setAll(true));
  noneBtn.addEventListener('click', () => setAll(false));

  const token = {};
  qqSourceState.marketToken = token;

  async function scan(resetSel = false) {
    if (qqSourceState.marketToken !== token || !list.isConnected) return;
    const seq = ++qqSourceState.scanSeq;
    list.dataset.ready = '';
    list.textContent = '正在读取本机账号与套装清单…';
    scanBtn.disabled = true;

    let accounts = null;
    try { accounts = await api('qq_stream_accounts'); } catch (e) { accounts = null; }
    if (qqSourceState.marketToken !== token || seq !== qqSourceState.scanSeq || !list.isConnected) return;
    if (!Array.isArray(accounts)) {
      scanBtn.disabled = false;
      list.textContent = '读取 QQ 账号列表失败（桥接未就绪或异常），请点击「刷新列表」重试。';
      return;
    }
    const packsResults = await Promise.all(accounts.map(async acc => {
      try {
        const packs = await api('scan_qq_market', String(acc));
        return Array.isArray(packs) ? packs : null;
      } catch (e) { return null; }
    }));
    if (qqSourceState.marketToken !== token || seq !== qqSourceState.scanSeq || !list.isConnected) return;

    const prevMap = {};
    if (!resetSel) {
      list.querySelectorAll('input[type=checkbox]').forEach(b => { prevMap[b.dataset.qkey] = b.checked; });
    }
    const wasRendered = list.dataset.rendered === '1';
    const pickChecked = (key, defVal) => {
      if (key in prevMap) return prevMap[key];
      if (!wasRendered && qqSourceState.checkedCache && key in qqSourceState.checkedCache) return qqSourceState.checkedCache[key];
      return defVal;
    };
    qqSourceState.checkedCache = {};

    list.textContent = '';
    list.dataset.rendered = '1';
    scanBtn.disabled = false;
    list.dataset.ready = '1';

    if (!accounts.length) {
      list.appendChild(qqNode('div', '本机未识别到带表情缓存目录的 QQ 账号；仍可粘贴分享链接或选择本地清单提取商城套装。', 'extraction-hint'));
      return;
    }
    accounts.forEach((acc, idx) => {
      const accStr = String(acc);
      const head = qqNode('div', `${accStr}：`, 'extraction-location');
      head.style.fontWeight = 'bold';
      head.style.marginTop = idx ? '8px' : '0';
      list.appendChild(head);

      const favKey = `${accStr}::fav`;
      const favRow = qqCheck('个人收藏', pickChecked(favKey, true));
      favRow.box.value = '';
      favRow.box.dataset.qkey = favKey;
      favRow.box.dataset.account = accStr;
      favRow.box.dataset.kind = 'fav';
      favRow.box.addEventListener('change', () => { qqSourceState.checkedCache[favKey] = favRow.box.checked; });
      list.appendChild(favRow.wrap);

      const packs = packsResults[idx];
      if (packs === null) {
        list.appendChild(qqNode('div', '该账号套装清单读取失败，可点击「刷新列表」重试。', 'extraction-hint'));
      } else {
        for (const pack of packs) {
          if (!pack || !pack.id) continue;
          const pKey = `${accStr}::pack:${pack.id}`;
          const row = qqCheck(`${pack.name} · ${pack.count} 张`, pickChecked(pKey, true));
          row.box.value = String(pack.id);
          row.box.dataset.qkey = pKey;
          row.box.dataset.account = accStr;
          row.box.dataset.kind = 'pack';
          row.box.addEventListener('change', () => { qqSourceState.checkedCache[pKey] = row.box.checked; });
          list.appendChild(row.wrap);
        }
      }
    });
  }

  scanBtn.addEventListener('click', () => scan(false));
  scan(true);
  ctx.extensionEl.appendChild(qqLocationButtons(() => scan(true)));

  ctx.localControls = { list, pathsArea, linksArea, network: network.box, concurrency: concInput, preferHd: preferHd.box, remarks: remarks.area };
}

function qqRenderMobile(ctx) {
  const fav = qqCheck('手机收藏（ADB 拉取 QQ_Favorite，需一台已授权设备）', true);
  const market = qqCheck('额外读取指定的手机公共可读套装目录', false);
  const subField = qqNode('div', '', 'extraction-field');
  subField.appendChild(qqNode('label', '手机可读套装目录（相对 Tencent，例如 QQ_Market_Test）'));
  const sub = document.createElement('input');
  sub.type = 'text';
  sub.placeholder = '手机商城目录因版本而异；不确定时留空并使用商城分享链接';
  subField.appendChild(sub);
  const remarks = qqRemarksBox();
  ctx.optionsEl.append(fav.wrap, market.wrap, subField);
  const helpRow = qqNode('div', '', 'extraction-location');
  const helpBtn = qqNode('button', 'ADB 帮助', 'btn btn-secondary btn-sm');
  helpBtn.type = 'button';
  helpBtn.addEventListener('click', async () => { try { await api('open_adb_help'); } catch (e) {} });
  helpRow.appendChild(helpBtn);
  ctx.extensionEl.append(remarks.details, helpRow);
  ctx.mobileControls = { fav: fav.box, market: market.box, sub, remarks: remarks.area };
}

function qqRenderReceived(ctx) {
  const field = qqNode('div', '', 'extraction-field');
  field.appendChild(qqNode('label', 'QQ 账号'));
  const accountSel = document.createElement('select');
  field.appendChild(accountSel);
  const originals = qqCheck('聊天中接收的普通表情原图（emoji-recv）', true);
  const loose = qqCheck('无套装清单的零散商城原图（仅明文，排除预览图）', false);
  const remarks = qqRemarksBox();
  ctx.optionsEl.append(field, originals.wrap, loose.wrap);
  ctx.extensionEl.append(qqLocationButtons(() => qqFillAccounts(accountSel, false)), remarks.details);
  qqFillAccounts(accountSel, false).then(() => {
    if (qqSourceState.account && Array.from(accountSel.options).some(o => o.value === qqSourceState.account)) {
      accountSel.value = qqSourceState.account;
    }
  });
  accountSel.addEventListener('change', () => { qqSourceState.account = accountSel.value; });
  ctx.receivedControls = { accountSel, originals: originals.box, loose: loose.box, remarks: remarks.area };
}

(function registerQQSourceOptions() {
  const register = window.ohmmRegisterExtractionSourceOptions;
  if (typeof register !== 'function') return;
  let localCtx = null;
  let mobileCtx = null;
  let receivedCtx = null;

  register('qqnt.local', ctx => { localCtx = ctx; qqRenderLocal(ctx); }, () => {
    const controls = localCtx && localCtx.localControls;
    if (!controls) return { error: '电脑 QQ 选项尚未加载完成，请稍后重试。' };
    if (controls.list.dataset.ready !== '1') {
      return { error: '账号与套装列表尚未加载完成或读取失败，请稍候或点击「刷新列表」。' };
    }
    const groups = new Map();
    controls.list.querySelectorAll('input[type=checkbox]').forEach(box => {
      const acc = box.dataset.account || '';
      if (!acc) return;
      if (!groups.has(acc)) groups.set(acc, { account: acc, include_favorites: false, ids: [] });
      const g = groups.get(acc);
      if (box.dataset.kind === 'fav') {
        if (box.checked) g.include_favorites = true;
      } else if (box.checked && !box.disabled && box.value) {
        g.ids.push(box.value);
      }
    });
    const selections = Array.from(groups.values()).filter(g => g.include_favorites || g.ids.length);
    const extraIds = [];
    for (const line of controls.linksArea.value.split(/\r?\n/)) {
      if (line.trim()) extraIds.push(line.trim());
    }
    const manifests = controls.pathsArea.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    if (!selections.length && !extraIds.length && !manifests.length) {
      return { error: '请至少勾选一个账号的收藏或套装，或输入分享链接 / 本地清单。' };
    }
    try {
      return {
        selections,
        ids: extraIds,
        manifests,
        allow_network: controls.network.checked,
        prefer_hd: controls.network.checked && controls.preferHd.checked,
        concurrency: Math.max(1, Math.min(32, parseInt(controls.concurrency.value, 10) || 12)),
        remarks: qqReadRemarks(controls.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });

  register('qq.mobile', ctx => { mobileCtx = ctx; qqRenderMobile(ctx); }, () => {
    const c = mobileCtx && mobileCtx.mobileControls;
    if (!c) return { error: '手机 QQ 选项尚未加载完成。' };
    if (!c.fav.checked && !c.market.checked) return { error: '请至少选择一项手机提取范围。' };
    if (c.market.checked && !c.sub.value.trim()) {
      return { error: '请输入已知的手机可读套装目录，或切换到「电脑 QQ 表情包」在下方粘贴分享链接/ID。' };
    }
    try {
      return {
        mobile_favorites: c.fav.checked,
        mobile_market: c.market.checked,
        mobile_market_subpath: c.sub.value.trim(),
        remarks: qqReadRemarks(c.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });

  register('qqnt.received', ctx => { receivedCtx = ctx; qqRenderReceived(ctx); }, () => {
    const c = receivedCtx && receivedCtx.receivedControls;
    if (!c) return { error: '聊天缓存选项尚未加载完成。' };
    if (!c.accountSel.value) return { error: '请选择要提取的 QQ 账号。' };
    if (!c.originals.checked && !c.loose.checked) return { error: '请至少选择一种聊天缓存类型。' };
    try {
      return {
        account: c.accountSel.value,
        userdata_path: '',
        received_originals: c.originals.checked,
        received_market_plain: c.loose.checked,
        remarks: qqReadRemarks(c.remarks),
      };
    } catch (e) { return { error: e.message }; }
  });
})();
