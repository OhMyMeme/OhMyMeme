// 直接运行设置页经典脚本，验证真实控件与桥接参数，不启动桌面应用。
const { JSDOM } = require('jsdom');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const settings = path.join(__dirname, '../../src/vue-src/settings');
const read = name => fs.readFileSync(path.join(settings, name), 'utf8');
const dom = new JSDOM(read('settings-body.html'), {runScripts: 'dangerously', url: 'http://localhost/'});
const win = dom.window;
const doc = win.document;
const field = name => doc.getElementById('extraction-' + name);
const sources = [{id: 'qqnt.favorites', name: 'QQNT', options: {}}, {id: 'plugin:demo:one', name: 'Demo', options: {n: 2}}];
const calls = [];
const bridge = {
  list_extractors: () => sources,
  extraction_qq_accounts: () => ({ok: true, accounts: [{qq: '10001', count: 3, nickname: ''}], userdata_save_path: 'sample'}),
  get_extraction_progress: id => id ? {job_id:id, status:'completed', imported:3, processed:3, total:3, errors:[]} : {status:'idle'},
  start_extraction: (...args) => {calls.push(args);return {ok:true, job_id:'test'}},
};
win.pywebview = {api: bridge};
const script = doc.createElement('script');
script.textContent = read('legacy.js');
doc.body.appendChild(script);

async function check() {
  await win.openExtractionWizard();
  field('source').value = 'qqnt.favorites';
  await win.extractionSourceChanged();
  assert.equal(field('mode').value, 'import');
  assert.equal(field('start').disabled, false);
  await win.startExtractionFromWizard();
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'qqnt.favorites');
  assert.equal(calls[0][1].account, '10001');
  assert.equal(calls[0][2].mode, 'import');
  const warnings = Array.from({length: 100}, (_, i) => `w${i + 50}`);
  win.extractionRenderSnapshot({status:'completed', warnings, warning_count:150});
  assert.equal(field('errors-wrap').style.display, 'none');
  assert.match(field('progress-msg').textContent, /150 条警告/);
  assert.match(field('warning-count').textContent, /150 条，仅显示最近 100 条/);
  assert.equal(field('warnings').lastChild.textContent, 'w149');
  win.extractionRenderSnapshot({status:'completed', warnings:['notice'], errors:['error']});
  assert.equal(field('errors').textContent, 'error');
  assert.equal(field('warnings').textContent, 'notice');
  win.extractionRenderSnapshot({status:'running'});
  assert.equal(field('warnings-wrap').style.display, 'none');
  console.log('OK: extraction settings → QQNT → uncategorized library');
}
check().catch(err => { console.error(err); process.exitCode = 1; }).finally(() => win.close());
