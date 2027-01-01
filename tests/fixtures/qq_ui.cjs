const { JSDOM } = require('jsdom');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dir = path.join(__dirname, '../../src/vue-src/settings');
const read = f => fs.readFileSync(path.join(dir, f), 'utf8');
const dom = new JSDOM(read('settings-body.html'), { runScripts: 'dangerously', url: 'http://localhost/' });
const { window: win } = dom;
const doc = win.document;
const startCalls = [];
const sources = [
  { id: 'qqnt.local', name: '电脑 QQ 表情包', options: {} },
  { id: 'qq.mobile', name: '手机', options: {} },
  { id: 'qqnt.received', name: '聊天', options: {} },
];
win.pywebview = {
  api: {
    list_extractors: () => sources,
    qq_stream_accounts: () => ['10001', '10002'],
    qqnt_pick_userdata: () => ({ ok: true }),
    open_adb_help: () => true,
    extraction_qq_accounts: () => ({ ok: true, accounts: [{ qq: '10001', count: 5 }], userdata_save_path: 'sample' }),
    scan_qq_market: acc => (String(acc) === '10001'
      ? [{ id: '233324', name: '拉比1.0', count: 16 }]
      : [{ id: '233325', name: '二号包', count: 8 }]),
    pick_qq_manifests: () => [],
    get_extraction_progress: id => id ? { job_id: id, status: 'running', processed: 0, total: 1 } : { status: 'completed', job_id: 'done1' },
    start_extraction: (...args) => { startCalls.push(args); return { ok: true, job_id: 'job1' }; },
  },
};
const script = doc.createElement('script');
script.textContent = read('legacy.js') + '\n' + read('qq-sources.js');
doc.body.appendChild(script);

async function choose(id) {
  const sel = doc.getElementById('extraction-source');
  sel.value = id;
  await win.extractionSourceChanged();
  await new Promise(resolve => setTimeout(resolve, 30));
  return win.extractionReadSourceOptions({ id });
}

async function run() {
  await win.openExtractionWizard();
  const local = await choose('qqnt.local');
  assert.equal(local.value.selections.length, 2, JSON.stringify(local));
  assert.deepEqual(
    JSON.parse(JSON.stringify(local.value.selections[0])),
    { account: '10001', include_favorites: true, ids: ['233324'] }
  );
  assert.deepEqual(
    JSON.parse(JSON.stringify(local.value.selections[1])),
    { account: '10002', include_favorites: true, ids: ['233325'] }
  );
  assert.equal(local.value.prefer_hd, true);
  assert.equal(doc.getElementById('extraction-start').disabled, false);

  // 允许联网联动：关联网则优先高清取消并禁用，reader 同步传 false
  const networkBox = doc.querySelectorAll('#extraction-source-extension input[type=checkbox]')[0];
  const preferBox = doc.querySelectorAll('#extraction-source-extension input[type=checkbox]')[1];
  networkBox.checked = false;
  networkBox.dispatchEvent(new win.Event('change'));
  assert.equal(preferBox.disabled, true);
  assert.equal(preferBox.checked, false);
  assert.equal(win.extractionReadSourceOptions({ id: 'qqnt.local' }).value.prefer_hd, false);
  networkBox.checked = true;
  networkBox.dispatchEvent(new win.Event('change'));
  assert.equal(preferBox.disabled, false);

  // 取消账号 10001 的收藏与套装，只保留 10002
  const boxes = doc.querySelectorAll('.extraction-accounts input[type=checkbox]');
  assert.equal(boxes.length, 4); // 2 fav + 2 pack
  boxes[0].checked = false;
  boxes[1].checked = false;
  const partial = win.extractionReadSourceOptions({ id: 'qqnt.local' });
  assert.equal(partial.value.selections.length, 1);
  assert.equal(partial.value.selections[0].account, '10002');
  // 恢复全选
  boxes[0].checked = true;
  boxes[1].checked = true;

  // 跨来源草稿保留：填写链接后切走再切回
  const textareas = doc.querySelectorAll('#extraction-source-extension textarea');
  const links = textareas[1];
  links.value = '234999';
  links.dispatchEvent(new win.Event('input'));

  await win.startExtractionFromWizard();
  assert.equal(startCalls[0][0], 'qqnt.local');
  assert.equal(startCalls[0][1].selections.length, 2);
  assert.equal(startCalls[0][1].ids[0], '234999');
  assert.equal(startCalls[0][1].prefer_hd, false);

  win.extractionRenderSnapshot({ status: 'completed', total: 1, processed: 1 });
  win.closeExtractionWizard();
  win.openExtractionWizard();
  await new Promise(r => setTimeout(r, 20));
  assert.notEqual(doc.getElementById('extraction-setup').style.display, 'none');
  await choose('qq.mobile');
  const backLocal = await choose('qqnt.local');
  assert.equal(backLocal.value.ids[0], '234999', 'links draft should persist across source switches');

  // 设置页旧 QQ 两入口已合并为统一向导直达按钮；旧弹窗移除、旧微信入口保留
  assert.equal(doc.getElementById('qqnt-overlay'), null);
  assert.equal(doc.getElementById('qq-import-overlay'), null);
  assert.ok(doc.getElementById('wechat-import-overlay'), 'T1 keeps standalone legacy WeChat dialog');
  assert.ok(!Array.from(doc.querySelectorAll('button.import-row')).some(b => (b.getAttribute('onclick') || '').includes('startQQ')));
  const qqShortcut = Array.from(doc.querySelectorAll('button.import-row')).find(b => (b.getAttribute('onclick') || '').includes("openExtractionWizard('qqnt.local')"));
  assert.ok(qqShortcut, 'QQ shortcut button wired to unified wizard');
  win.closeExtractionWizard();
  await new Promise(r => setTimeout(r, 20));
  qqShortcut.click();
  await new Promise(r => setTimeout(r, 50));
  assert.equal(doc.getElementById('extraction-source').value, 'qqnt.local');
  win.closeExtractionWizard();

  // 启动请求未返回期间取消按钮被禁用
  let resolveStart = null;
  win.pywebview.api.start_extraction = () => new Promise(res => { resolveStart = res; });
  const startP = win.startExtractionFromWizard();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(doc.getElementById('extraction-cancel-setup').disabled, true);
  resolveStart({ ok: true, job_id: 'job_pending' });
  await startP;

  const mobile = await choose('qq.mobile');
  assert.equal(mobile.value.mobile_favorites, true);
  const received = await choose('qqnt.received');
  assert.equal(received.value.account, '10001');
  console.log('OK: grouped multi-account QQ panel, network->HD link, drafts, pending-start cancel guard');
}

run().catch(err => { console.error(err); process.exitCode = 1; }).finally(() => win.close());
