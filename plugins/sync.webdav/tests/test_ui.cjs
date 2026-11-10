'use strict';
const { test } = require('node:test'), assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
test('保存、Enter、校验、并发与密钥', async () => {
  const ui = path.join(__dirname, '../src/ohmymeme_plugin_sync_webdav/ui'), html = fs.readFileSync(path.join(ui, 'index.html'), 'utf8');
  assert.match(html, /<button id="save" type="button">/);
  const el = (tagName, type = '') => ({ tagName, type, _value: '', get value() { return this._value; }, set value(v) { this._value = String(v); }, checked: false, disabled: false, dataset: {}, textContent: '', handlers: {}, addEventListener(n, f) { this.handlers[n] = f; } });
  const controls = [], secrets = [], ids = { form: el('FORM'), fields: el('FIELDSET'), save: el('BUTTON'), test: el('BUTTON'), status: el('P') };
  for (const m of html.matchAll(/<(input|select)\b([^>]*data-setting="([^"]+)"[^>]*)>/g)) {
    const a = m[2], x = el(m[1].toUpperCase(), /\stype="([^"]+)"/.exec(a)?.[1] || (m[1] === 'input' ? 'text' : 'select-one'));
    x.dataset = { setting: m[3], type: /data-type="([^"]+)"/.exec(a)[1], default: /data-default=(?:'([^']*)'|"([^"]*)")/.exec(a)?.slice(1).find(v => v !== undefined) }; controls.push(x);
    if (x.dataset.type === 'secret') { const op = el('SELECT', 'select-one'); op.dataset.secretOp = m[3]; secrets.push(op); ids['secret-state-' + m[3]] = el('SPAN'); }
  }
  let valid = true, checks = 0; ids.form.reportValidity = () => { checks++; return valid; };
  const messages = [], parent = { postMessage: m => messages.push(m) }, window = { addEventListener(n, f) { this[n] = f; } };
  const document = { getElementById: id => ids[id], querySelectorAll: s => s === '[data-setting]' ? controls : secrets, querySelector: s => secrets.find(x => s === `[data-secret-op="${x.dataset.secretOp}"]`), documentElement: { style: {} } };
  vm.runInNewContext(fs.readFileSync(path.join(ui, 'settings.js'), 'utf8'), { document, window, parent, setTimeout: () => 1, clearTimeout() {} });
  const fire = (x, n, extra = {}) => { const e = { target: x, prevented: false, preventDefault() { this.prevented = true; }, ...extra }; x.handlers[n](e); return e; }, key = (target, extra = {}) => fire(ids.form, 'keydown', { key: 'Enter', target, ...extra });
  const reply = async (type, result = {}) => { window.message({ source: parent, data: { type, request_id: messages.at(-1).request_id, result } }); await new Promise(r => setImmediate(r)); };
  fire(ids.save, 'click'); fire(ids.test, 'click'); assert.equal(messages.length, 1); assert.equal(checks, 0);
  window.message({ source: parent, data: { type: 'init', sdk: 3, settings: {} } }); valid = false; fire(ids.save, 'click'); fire(ids.test, 'click'); assert.equal(messages.length, 1); assert.equal(checks, 2); valid = true;
  const text = controls.find(x => x.tagName === 'INPUT' && x.type === 'text'), number = controls.find(x => x.type === 'number'), secret = controls.find(x => x.dataset.type === 'secret'), op = secrets[0];
  for (const x of [ids.save, op, el('INPUT', 'checkbox')]) assert.equal(key(x).prevented, false);
  for (const x of [{ isComposing: true }, { repeat: true }, { ctrlKey: true }, { altKey: true }, { shiftKey: true }, { metaKey: true }]) assert.equal(key(text, x).prevented, false);
  assert.equal(fire(ids.form, 'submit').prevented, true); assert.equal(messages.length, 1);
  fire(ids.save, 'click'); assert.equal(messages.at(-1).name, 'save-settings'); assert.equal(messages.at(-1).arguments[secret.dataset.setting].operation, 'keep'); fire(ids.test, 'click'); key(text); assert.equal(messages.length, 2); await reply('result');
  for (const x of [text, number]) { assert.equal(key(x).prevented, true); assert.equal(messages.at(-1).name, 'save-settings'); await reply('result'); }
  op.value = 'set'; fire(op, 'change'); secret.value = 'fixture'; assert.equal(key(secret).prevented, true); assert.deepEqual(JSON.parse(JSON.stringify(messages.at(-1).arguments[secret.dataset.setting])), { operation: 'set', value: 'fixture' }); await reply('result');
  op.value = 'clear'; fire(op, 'change'); fire(ids.test, 'click'); assert.deepEqual(JSON.parse(JSON.stringify(messages.at(-1).arguments[secret.dataset.setting])), { operation: 'clear' }); const count = messages.length; await reply('result'); assert.equal(messages.length, count + 1); assert.equal(messages.at(-1).name, 'test'); await reply('result', { ok: true });
  fire(ids.test, 'click'); const failed = messages.length; await reply('error'); assert.equal(messages.length, failed);
});
