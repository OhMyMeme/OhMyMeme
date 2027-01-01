const { JSDOM } = require('jsdom');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const dir = path.join(__dirname, '../../src/vue-src/settings');
const read = f => fs.readFileSync(path.join(dir, f), 'utf8');
const dom = new JSDOM(read('settings-body.html'), { runScripts: 'dangerously', url: 'http://localhost/' });
const { window: win } = dom;
const doc = win.document;
const sources = [
  { id: 'wechat.local', name: '微信 · 收藏与套装表情', options: {} },
];
const startCalls = [];
const overviewByAccount = {
  'D:/wx/wxid_demo_ab12': {
    ok: true, favorites: 45, custom: 0,
    packs: [
      { id: 'pa1', name: '糖妖妖', count: 16, cached: true },
      { id: 'pa_off', name: '未缓存A', count: 16, cached: false },
    ],
  },
  'D:/wx/wxid_demo_cd34': {
    ok: true, favorites: 8, custom: 2,
    packs: [{ id: 'pb1', name: '原神', count: 16, cached: true }],
  },
};
win.pywebview = {
  api: {
    list_extractors: () => sources,
    inspect_wechat_environment: () => ({
      status: 'encrypted_index',
      accounts: [
        { id: 'wxid_demo_ab12', path: 'D:/wx/wxid_demo_ab12', status: 'encrypted_index' },
        { id: 'wxid_demo_cd34', path: 'D:/wx/wxid_demo_cd34', status: 'encrypted_index' },
      ],
    }),
    inspect_wechat_sources: (root, ap) => overviewByAccount[ap],
    pick_wechat_root: () => ({ ok: true, path: 'D:/custom_root' }),
    get_extraction_progress: () => ({ status: 'idle' }),
    start_extraction: (...args) => { startCalls.push(args); return { ok: true, job_id: 'w1' }; },
  },
};
const script = doc.createElement('script');
script.textContent = read('legacy.js') + '\n' + read('wechat-sources.js');
doc.body.appendChild(script);

async function choose(id) {
  const sel = doc.getElementById('extraction-source');
  sel.value = id;
  await win.extractionSourceChanged();
  await new Promise(resolve => setTimeout(resolve, 40));
  return win.extractionReadSourceOptions({ id });
}

async function run() {
  await win.openExtractionWizard();
  const local = await choose('wechat.local');
  assert.equal(local.value.selections.length, 2, JSON.stringify(local));
  const panelText = doc.getElementById('extraction-source-options').textContent;
  assert.ok(panelText.includes('警告：该功能可能不符合微信用户协议，请谨慎使用！'), 'compliance warning rendered');
  assert.equal(doc.getElementById('wechat-import-overlay'), null, 'legacy WeChat modal removed');
  const wxShortcut = Array.from(doc.querySelectorAll('button.import-row')).find(b => (b.getAttribute('onclick') || '').includes("openExtractionWizard('wechat.local')"));
  assert.ok(wxShortcut, 'WeChat shortcut wired to unified wizard');
  win.closeExtractionWizard();
  await new Promise(r => setTimeout(r, 20));
  wxShortcut.click();
  await new Promise(r => setTimeout(r, 60));
  assert.equal(doc.getElementById('extraction-source').value, 'wechat.local');
  assert.deepEqual(JSON.parse(JSON.stringify(local.value.selections[0])), {
    account_path: 'D:/wx/wxid_demo_ab12', include_favorites: true, include_custom: true, package_ids: ['pa1'],
  });
  assert.deepEqual(JSON.parse(JSON.stringify(local.value.selections[1])), {
    account_path: 'D:/wx/wxid_demo_cd34', include_favorites: true, include_custom: true, package_ids: ['pb1'],
  });
  assert.equal(local.value.concurrency, 12);
  assert.equal(local.value.allow_network, true);

  // 全选按钮不应勾选 disabled 的未缓存项
  const allBtn = Array.from(doc.querySelectorAll('button')).find(b => b.textContent === '全选');
  allBtn.click();
  const afterAll = win.extractionReadSourceOptions({ id: 'wechat.local' });
  assert.deepEqual(Array.from(afterAll.value.selections[0].package_ids), ['pa1']);

  // 备注必须校验 32 位 MD5
  const remarks = doc.querySelector('#extraction-source-extension textarea');
  remarks.value = 'abcd1234=短哈希';
  const badRemark = win.extractionReadSourceOptions({ id: 'wechat.local' });
  assert.ok(badRemark.error && badRemark.error.includes('32'), JSON.stringify(badRemark));
  remarks.value = '';
  remarks.dispatchEvent(new win.Event('input'));

  // 只留第二账号一个套装
  const boxes = doc.querySelectorAll('.extraction-accounts input[type=checkbox]');
  boxes[0].checked = false; // acc1 fav
  boxes[1].checked = false; // acc1 pa1
  await win.startExtractionFromWizard();
  assert.equal(startCalls[0][0], 'wechat.local');
  assert.equal(startCalls[0][1].selections.length, 1);
  assert.equal(startCalls[0][1].selections[0].account_path, 'D:/wx/wxid_demo_cd34');
  assert.deepEqual(Array.from(startCalls[0][1].selections[0].package_ids), ['pb1']);

  // 关闭重开（完成后）进新建页；列表仍可用
  win.extractionRenderSnapshot({ status: 'completed', total: 1, processed: 1 });
  win.closeExtractionWizard();
  win.openExtractionWizard();
  await new Promise(r => setTimeout(r, 20));
  assert.notEqual(doc.getElementById('extraction-setup').style.display, 'none');

  const again = await choose('wechat.local');
  assert.ok(Array.isArray(again.value.selections));

  // 自定义目录切换后根标签更新；自动检测按钮复位
  const pickBtn = Array.from(doc.querySelectorAll('#extraction-source-options button')).find(b => b.textContent === '选择目录…');
  pickBtn.click();
  await new Promise(r => setTimeout(r, 50));
  const rootTexts = Array.from(doc.querySelectorAll('#extraction-source-options .extraction-location')).map(d => d.textContent);
  assert.ok(rootTexts.some(t => t.includes('D:/custom_root')), rootTexts.join(' | '));

  console.log('OK: grouped multi-account WeChat panel, cached filtering, remarks MD5 check, root label/reset');
}

run().catch(err => { console.error(err); process.exitCode = 1; }).finally(() => win.close());
